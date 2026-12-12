package tgclient

import (
	"context"
	"github.com/gotd/td/telegram"
	"github.com/gotd/td/telegram/updates"
	"github.com/gotd/td/tg"
	"testing"
	"time"
)

func TestCommonStatePreservesChannelCheckpoint(t *testing.T) {
	ctx := context.Background()
	kv := &fakeStateKV{}
	s := &updateStateStorage{kv: kv}
	if e := s.SetState(ctx, 1, updates.State{Pts: 10, Date: 10, Seq: 10}); e != nil {
		t.Fatal(e)
	}
	if e := s.SetChannelPts(ctx, 1, 42, 100); e != nil {
		t.Fatal(e)
	}
	// updates.Manager.applyDifference invokes SetState for a common difference.
	if e := s.SetState(ctx, 1, updates.State{Pts: 11, Date: 11, Seq: 11}); e != nil {
		t.Fatal(e)
	}
	pts, found, e := s.GetChannelPts(ctx, 1, 42)
	if e != nil || !found || pts != 100 {
		t.Errorf("channel checkpoint lost after common difference: pts=%d found=%v err=%v", pts, found, e)
	}
	n := 0
	s.ForEachChannels(ctx, 1, func(context.Context, int64, int) error { n++; return nil })
	if n != 1 {
		t.Errorf("restart will restore %d channels, want 1", n)
	}
}

type limitsChannelHasher struct{ fakeHasher }

func (limitsChannelHasher) GetChannelAccessHash(context.Context, int64, int64) (int64, bool, error) {
	return 9, true, nil
}

type limitsCommonDifferenceAPI struct{}

func (limitsCommonDifferenceAPI) UpdatesGetState(context.Context) (*tg.UpdatesState, error) {
	return &tg.UpdatesState{Pts: 11, Date: 11, Seq: 11}, nil
}
func (limitsCommonDifferenceAPI) UpdatesGetDifference(context.Context, *tg.UpdatesGetDifferenceRequest) (tg.UpdatesDifferenceClass, error) {
	return &tg.UpdatesDifference{State: tg.UpdatesState{Pts: 11, Date: 11, Seq: 11}}, nil
}
func (limitsCommonDifferenceAPI) UpdatesGetChannelDifference(ctx context.Context, _ *tg.UpdatesGetChannelDifferenceRequest) (tg.UpdatesChannelDifferenceClass, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}
func TestManagerDifferenceKeepsChannelCheckpoint(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	kv := &fakeStateKV{}
	s := &updateStateStorage{kv: kv}
	if e := s.SetState(ctx, 1, updates.State{Pts: 10, Date: 10, Seq: 10}); e != nil {
		t.Fatal(e)
	}
	if e := s.SetChannelPts(ctx, 1, 42, 100); e != nil {
		t.Fatal(e)
	}
	dispatched := make(chan struct{}, 1)
	m := updates.New(updates.Config{Storage: s, AccessHasher: limitsChannelHasher{}, StopOnApplyError: true, BeforeRun: updates.BeforeRunBuffer, Handler: telegram.UpdateHandlerFunc(func(context.Context, tg.UpdatesClass) error {
		select {
		case dispatched <- struct{}{}:
		default:
		}
		return nil
	})})
	started := make(chan struct{})
	done := make(chan error, 1)
	go func() {
		done <- m.Run(ctx, limitsCommonDifferenceAPI{}, 1, updates.AuthOptions{OnStart: func(context.Context) { close(started) }})
	}()
	<-started
	// Queued behind the actual common startup difference.
	if e := m.Handle(ctx, &tg.UpdateShort{Update: &tg.UpdateUserStatus{UserID: 99, Status: &tg.UserStatusEmpty{}}}); e != nil {
		cancel()
		<-done
		t.Fatal(e)
	}
	select {
	case <-dispatched:
	case <-time.After(time.Second):
		cancel()
		<-done
		t.Fatal("manager did not dispatch marker")
	}
	pts, found, e := s.GetChannelPts(ctx, 1, 42)
	if e != nil || !found || pts != 100 {
		t.Errorf("real updates.Manager startup difference erased channel 42: pts=%d found=%v err=%v", pts, found, e)
	}
	cancel()
	<-done
}
