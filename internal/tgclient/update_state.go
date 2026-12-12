package tgclient

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"sync"
	"time"

	"github.com/gotd/td/telegram/updates"
)

// StateKV is the small persistence boundary used by the updates manager.
// store.DB is adapted to this interface at the composition root.
type StateKV interface {
	Get(context.Context, string) (json.RawMessage, bool, error)
	Set(context.Context, string, json.RawMessage) error
}

// The profile store commits both keys atomically. Other StateKV implementations
// keep the portable two-write path.
type channelCheckpointWriter interface {
	SetChannelCheckpoint(context.Context, string, string, int64, int) error
}

type updateStateStorage struct {
	kv StateKV
	mu sync.Mutex
	// One updates manager owns writes for a profile. Retain at most one
	// account's index and discard it after any failed commit.
	cachedUser     int64
	cachedChannels map[int64]int
}

var _ updates.StateStorage = (*updateStateStorage)(nil)

func userStateKey(userID int64) string { return fmt.Sprintf("updates.state.%d", userID) }
func channelStateKey(userID, channelID int64) string {
	return fmt.Sprintf("updates.channel.%d.%d", userID, channelID)
}
func channelIndexKey(userID int64) string { return fmt.Sprintf("updates.channels.%d", userID) }

func (s *updateStateStorage) GetState(ctx context.Context, userID int64) (updates.State, bool, error) {
	raw, found, err := s.kv.Get(ctx, userStateKey(userID))
	if err != nil || !found {
		return updates.State{}, found, err
	}
	var state updates.State
	if err := json.Unmarshal(raw, &state); err != nil {
		return updates.State{}, false, fmt.Errorf("decode update state: %w", err)
	}
	return state, true, nil
}

func (s *updateStateStorage) SetState(ctx context.Context, userID int64, state updates.State) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	raw, err := json.Marshal(state)
	if err != nil {
		return err
	}
	if err := s.set(ctx, userStateKey(userID), raw); err != nil {
		return err
	}
	_, found, err := s.kv.Get(ctx, channelIndexKey(userID))
	if err != nil || found {
		return err
	}
	return s.set(ctx, channelIndexKey(userID), json.RawMessage(`{}`))
}

func (s *updateStateStorage) changeState(ctx context.Context, userID int64, change func(*updates.State)) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	state, found, err := s.GetState(ctx, userID)
	if err != nil {
		return err
	}
	if !found {
		return errors.New("update state does not exist")
	}
	previous := state
	change(&state)
	if state == previous {
		return nil
	}
	raw, err := json.Marshal(state)
	if err != nil {
		return err
	}
	return s.set(ctx, userStateKey(userID), raw)
}

func (s *updateStateStorage) SetPts(ctx context.Context, userID int64, pts int) error {
	return s.changeState(ctx, userID, func(v *updates.State) { v.Pts = pts })
}
func (s *updateStateStorage) SetQts(ctx context.Context, userID int64, qts int) error {
	return s.changeState(ctx, userID, func(v *updates.State) { v.Qts = qts })
}
func (s *updateStateStorage) SetDate(ctx context.Context, userID int64, date int) error {
	return s.changeState(ctx, userID, func(v *updates.State) { v.Date = date })
}
func (s *updateStateStorage) SetSeq(ctx context.Context, userID int64, seq int) error {
	return s.changeState(ctx, userID, func(v *updates.State) { v.Seq = seq })
}
func (s *updateStateStorage) SetDateSeq(ctx context.Context, userID int64, date, seq int) error {
	return s.changeState(ctx, userID, func(v *updates.State) { v.Date = date; v.Seq = seq })
}

func (s *updateStateStorage) channels(ctx context.Context, userID int64) (map[int64]int, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if s.cachedUser == userID && s.cachedChannels != nil {
		return s.cachedChannels, nil
	}
	values, err := s.loadChannels(ctx, userID)
	if err != nil {
		return nil, err
	}
	s.cachedUser, s.cachedChannels = userID, values
	return values, nil
}

func (s *updateStateStorage) loadChannels(ctx context.Context, userID int64) (map[int64]int, error) {
	raw, found, err := s.kv.Get(ctx, channelIndexKey(userID))
	if err != nil {
		return nil, err
	}
	if !found {
		return map[int64]int{}, nil
	}
	var values map[int64]int
	if err := json.Unmarshal(raw, &values); err != nil {
		return nil, fmt.Errorf("decode channel index: %w", err)
	}
	if values == nil {
		values = map[int64]int{}
	}
	return values, nil
}

func (s *updateStateStorage) GetChannelPts(ctx context.Context, userID, channelID int64) (int, bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	channels, err := s.channels(ctx, userID)
	if err != nil {
		return 0, false, err
	}
	pts, found := channels[channelID]
	return pts, found, nil
}

func (s *updateStateStorage) SetChannelPts(ctx context.Context, userID, channelID int64, pts int) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, found, err := s.GetState(ctx, userID); err != nil {
		return err
	} else if !found {
		return errors.New("update state does not exist")
	}
	channels, err := s.channels(ctx, userID)
	if err != nil {
		return err
	}
	key, index := channelStateKey(userID, channelID), channelIndexKey(userID)
	if writer, ok := s.kv.(channelCheckpointWriter); ok {
		err = retryStateWrite(ctx, func() error { return writer.SetChannelCheckpoint(ctx, key, index, channelID, pts) })
		if err == nil {
			channels[channelID] = pts
		}
	} else if err = s.set(ctx, key, json.RawMessage(strconv.Itoa(pts))); err == nil {
		channels[channelID] = pts
		var raw []byte
		raw, err = json.Marshal(channels)
		if err == nil {
			err = s.set(ctx, index, raw)
		}
	}
	if err != nil {
		s.cachedChannels = nil
	}
	return err
}

func (s *updateStateStorage) ForEachChannels(ctx context.Context, userID int64, f func(context.Context, int64, int) error) error {
	s.mu.Lock()
	channels, err := s.channels(ctx, userID)
	if err != nil {
		s.mu.Unlock()
		return fmt.Errorf("invalid channel index: %w", err)
	}
	// Copy under the lock: callbacks may call GetChannelPts or advance the
	// checkpoint, but enumeration must observe one consistent snapshot.
	type checkpoint struct {
		id  int64
		pts int
	}
	entries := make([]checkpoint, 0, len(channels))
	for id, pts := range channels {
		entries = append(entries, checkpoint{id, pts})
	}
	s.mu.Unlock()
	slices.SortFunc(entries, func(a, b checkpoint) int { return cmp.Compare(a.id, b.id) })
	for _, v := range entries {
		if err := f(ctx, v.id, v.pts); err != nil {
			return err
		}
	}
	return nil
}

// set retries SQLite BUSY errors only; the database already has a busy timeout.
func (s *updateStateStorage) set(ctx context.Context, key string, value json.RawMessage) error {
	return retryStateWrite(ctx, func() error { return s.kv.Set(ctx, key, value) })
}

func retryStateWrite(ctx context.Context, write func() error) error {
	for attempt := 0; ; attempt++ {
		err := write()
		var coded interface{ Code() int }
		if err == nil || attempt == 2 || !errors.As(err, &coded) || coded.Code()&0xff != 5 {
			return err
		}
		timer := time.NewTimer(100 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		case <-timer.C:
		}
	}
}
