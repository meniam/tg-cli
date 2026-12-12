package daemon

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"tg-cli/internal/access"
	"tg-cli/internal/rpc"
	"tg-cli/internal/store"
)

const (
	eventSaveAttempts = 3
	eventRetryPause   = 25 * time.Millisecond
	eventSaveTimeout  = 2 * time.Second
	eventPruneEvery   = time.Hour
	eventRetention    = 7 * 24 * time.Hour
	eventKeep         = 100000
	eventReplayPage   = 500
)

// The journal ID alone controls replay. Its informational suffix comes from
// the local account snapshot, never a network request on the update path.
type cursorState struct{ Pts, Qts, Date int }

func (s cursorState) cursor(id int64) string {
	return fmt.Sprintf("%d.%d.%d.%d", id, s.Pts, s.Qts, s.Date)
}

func (d *daemon) cursorState(ctx context.Context) cursorState {
	d.account.mu.RLock()
	var id int64
	if d.account.user != nil {
		id = d.account.user.ID
	}
	d.account.mu.RUnlock()
	if id == 0 || d.store == nil {
		return cursorState{}
	}
	raw, found, err := d.store.GetAccountState(ctx, fmt.Sprintf("updates.state.%d", id))
	var state cursorState
	if err != nil || !found || json.Unmarshal(raw, &state) != nil {
		return cursorState{}
	}
	return state
}

func (d *daemon) handleEvent(event rpc.Event) {
	switch event.Type {
	case rpc.EventRead, rpc.EventTyping, rpc.EventStatus:
		// These events are live-only. With no listeners there is no work to do.
		if d.hub == nil || d.hub.Subscribers() == 0 {
			return
		}
	}
	d.eventMu.Lock()
	defer d.eventMu.Unlock()
	d.handleEventLocked(event)
}

func (d *daemon) handleEventLocked(event rpc.Event) {
	defer func() {
		if recover() != nil {
			d.log.Error("event handler panic")
		}
	}()
	ctx, cancel := context.WithTimeout(context.Background(), eventSaveTimeout)
	defer cancel()
	policy := d.policy()
	var deleteChats []int64
	if event.ChatID == nil {
		switch event.Type {
		case rpc.EventStatus:
			var data rpc.StatusData
			if json.Unmarshal(event.Data, &data) == nil && data.UserID != 0 {
				event.ChatID = &data.UserID
			}
		case rpc.EventTyping, rpc.EventRead:
			var data struct {
				ChatID int64 `json:"chat_id"`
			}
			if json.Unmarshal(event.Data, &data) == nil && data.ChatID != 0 {
				event.ChatID = &data.ChatID
			}
		case rpc.EventMessageDelete:
			var data rpc.MessageDeleteData
			if json.Unmarshal(event.Data, &data) != nil {
				if policy.Enabled() {
					d.log.Error("invalid delete event")
					return
				}
				break
			}
			find := d.findMessageChats
			if find == nil {
				find = d.store.ChatsOfMessages
			}
			if !d.retryEventWrite(ctx, func() error {
				var err error
				deleteChats, err = find(ctx, data.IDs)
				return err
			}) {
				return
			}
			if policy.Enabled() {
				if len(deleteChats) == 0 {
					return
				}
			}
			if len(deleteChats) > 0 {
				grouped := make(map[int64][]int)
				var unknown []int
				for _, messageID := range data.IDs {
					var chats []int64
					if !d.retryEventWrite(ctx, func() error {
						var err error
						chats, err = find(ctx, []int{messageID})
						return err
					}) {
						return
					}
					if len(chats) == 0 {
						unknown = append(unknown, messageID)
					}
					visible := true
					for _, chat := range chats {
						if !policy.Allowed(chat) {
							visible = false
						}
					}
					if visible {
						for _, chat := range chats {
							grouped[chat] = append(grouped[chat], messageID)
						}
					}
				}
				if len(deleteChats) == 1 && len(unknown) == 0 {
					event.ChatID = &deleteChats[0]
				} else {
					for _, chat := range deleteChats {
						if len(grouped[chat]) == 0 {
							continue
						}
						part := event
						part.ChatID = &chat
						if event.DedupKey != "" {
							part.DedupKey = fmt.Sprintf("%s:chat:%d", event.DedupKey, chat)
						}
						part.Data, _ = json.Marshal(rpc.MessageDeleteData{ChatID: &chat, IDs: grouped[chat]})
						d.handleEventLocked(part)
					}
					if len(unknown) > 0 && !policy.Enabled() {
						part := event
						part.Data, _ = json.Marshal(rpc.MessageDeleteData{IDs: unknown})
						if part.DedupKey != "" {
							part.DedupKey += ":unknown"
						}
						d.handleEventLocked(part)
					}
					return
				}
			}
		}
	}
	if event.ChatID != nil && !policy.Allowed(*event.ChatID) {
		return
	}
	if event.ChatID == nil && policy.Enabled() && event.Type != rpc.EventGap && event.Type != rpc.EventMessageDelete {
		return
	}
	durable := event.Type == rpc.EventMessageNew || event.Type == rpc.EventMessageEdit || event.Type == rpc.EventMessageDelete || event.Type == rpc.EventReaction
	if !durable {
		event.ID = ""
		d.hub.Publish(event)
		return
	}
	var message rpc.Message
	isMessage := event.Type == rpc.EventMessageNew || event.Type == rpc.EventMessageEdit
	decoded := isMessage && json.Unmarshal(event.Data, &message) == nil
	if decoded {
		event.Data = d.withSenderName(ctx, event.Data, &message)
	}
	when, err := time.Parse(time.RFC3339, event.Time)
	if err != nil {
		when = time.Now().UTC()
	}
	var id int64
	var inserted bool
	add := d.addEvent
	if add == nil {
		add = d.store.AddEvent
	}
	for attempt := 0; attempt < eventSaveAttempts; attempt++ {
		id, inserted, err = add(ctx, store.Event{Type: event.Type, ChatID: event.ChatID, CreatedAt: when, Payload: event.Data, Raw: event.Raw, DedupKey: event.DedupKey})
		if err == nil {
			break
		}
		if attempt+1 < eventSaveAttempts {
			time.Sleep(eventRetryPause)
		}
	}
	if err != nil {
		d.storageGap(err)
		return
	}
	switch event.Type {
	case rpc.EventMessageNew, rpc.EventMessageEdit:
		if decoded {
			var update struct {
				Message json.RawMessage `json:"message"`
			}
			if json.Unmarshal(event.Raw, &update) == nil {
				message.Raw = update.Message
			}
			// Ask before the save: afterwards the chat always holds a message.
			freshChat := event.Type == rpc.EventMessageNew && message.ChatID != 0 && d.chatIsNew(ctx, message.ChatID)
			if !d.retryEventWrite(ctx, func() error { return d.persistMessages(ctx, event.Type, []rpc.Message{message}) }) {
				return
			}
			if freshChat {
				d.autoSyncNewChat(message.ChatID)
			}
			// A new voice message goes to the transcription queue once it is saved.
			if event.Type == rpc.EventMessageNew {
				d.voiceIncoming(ctx, message)
			}
		}
	case rpc.EventMessageDelete:
		var data rpc.MessageDeleteData
		if json.Unmarshal(event.Data, &data) == nil {
			chats := deleteChats
			if event.ChatID != nil && len(chats) == 0 {
				chats = []int64{*event.ChatID}
			}
			mark := d.markMessagesDeleted
			if mark == nil {
				mark = d.store.MarkMessagesDeleted
			}
			if len(chats) > 0 && !d.retryEventWrite(ctx, func() error {
				for _, chatID := range chats {
					if _, err := mark(ctx, chatID, data.IDs); err != nil {
						return err
					}
				}
				return nil
			}) {
				return
			}
			if len(chats) > 0 {
				d.triggerSemanticIndex(chats...)
			}
		}
	}
	if !inserted || d.hub == nil || d.hub.Subscribers() == 0 {
		return
	}
	event.ID = d.cursorState(ctx).cursor(id)
	d.hub.Publish(event)
}

// withSenderName names the author of a message event from the people table.
// Telegram sends a message of a basic group as a short update that carries only
// the author's id, so the event arrives without a name. The name is the one the
// person has now, not the one at the time of the message. The payload stays
// byte for byte the same when there is nothing to fill in.
func (d *daemon) withSenderName(ctx context.Context, data json.RawMessage, message *rpc.Message) json.RawMessage {
	if d.store == nil {
		return data
	}
	sender := message.Sender
	if sender == nil || sender.ID <= 0 || sender.Name != "" {
		return data
	}
	person, err := d.store.GetPerson(ctx, sender.ID)
	if err != nil {
		return data
	}
	first, last, username := "", "", ""
	if person.FirstName != nil {
		first = *person.FirstName
	}
	if person.LastName != nil {
		last = *person.LastName
	}
	if person.Username != nil {
		username = *person.Username
	}
	name := strings.TrimSpace(first + " " + last)
	if name == "" {
		name = username // the same fallback as the name of a user in a history page
	}
	if name == "" {
		return data
	}
	sender.Name = name
	if sender.Username == "" {
		sender.Username = username
	}
	filled, err := json.Marshal(message)
	if err != nil {
		return data
	}
	return filled
}

func (d *daemon) retryEventWrite(ctx context.Context, write func() error) bool {
	var err error
	for attempt := 0; attempt < eventSaveAttempts; attempt++ {
		if err = write(); err == nil {
			return true
		}
		if attempt+1 < eventSaveAttempts {
			time.Sleep(eventRetryPause)
		}
		if ctx.Err() != nil {
			break
		}
	}
	d.storageGap(err)
	return false
}

func (d *daemon) storageGap(err error) {
	d.log.Error("event storage failed", "err", err)
	data, _ := json.Marshal(rpc.GapData{Reason: "store"})
	d.hub.Publish(rpc.Event{Type: rpc.EventGap, Time: time.Now().UTC().Format(time.RFC3339), Data: data})
}

func (d *daemon) replayEvents(ctx context.Context, params rpc.SubscribeParams) (rpc.ReplayPlan, error) {
	if params.Local {
		if d.getAuthLost() != "" || !d.account.authorized() {
			return rpc.ReplayPlan{}, rpc.NewError(rpc.CodeNotAuthorized, "not logged in")
		}
	} else {
		if d.opts.NewTelegram != nil {
			leasedCtx, client, release, err := d.acquireTelegram(ctx)
			if err != nil {
				return rpc.ReplayPlan{}, err
			}
			defer release()
			ctx = context.WithValue(leasedCtx, telegramContextKey{}, client)
		}
		if err := d.requireAccount(ctx); err != nil {
			return rpc.ReplayPlan{}, err
		}
	}
	filter := rpc.EventFilter{Types: params.Types, Topic: params.Topic}
	storeFilter := store.EventFilter{Types: params.Types}
	for _, ref := range params.Chats {
		id, found, err := d.resolveStoredReference(ctx, ref, false, false)
		if err != nil {
			return rpc.ReplayPlan{}, err
		}
		if !found || !d.policy().Allowed(id) {
			return rpc.ReplayPlan{}, rpc.ErrChatNotFound()
		}
		known, err := d.store.ChatKnown(ctx, id)
		if err != nil {
			return rpc.ReplayPlan{}, err
		}
		if !known {
			return rpc.ReplayPlan{}, rpc.ErrChatNotFound()
		}
		filter.ChatIDs = append(filter.ChatIDs, id)
		storeFilter.ChatIDs = append(storeFilter.ChatIDs, id)
	}
	var replayPolicy access.Policy
	release, err := d.lockAccess(func(policy access.Policy) error {
		replayPolicy = policy
		return readCheck(filter.ChatIDs...)(policy)
	})
	if err != nil {
		return rpc.ReplayPlan{}, err
	}
	defer release()
	last, err := d.store.EventHighWater(ctx)
	if err != nil {
		return rpc.ReplayPlan{}, err
	}
	plan := rpc.ReplayPlan{Filter: filter}
	state := d.cursorState(ctx)
	if params.After == "" {
		plan.Cursor = state.cursor(last)
		return plan, nil
	}
	after, err := rpc.CursorID(params.After)
	if err != nil {
		return rpc.ReplayPlan{}, rpc.NewError(rpc.CodeInvalidParams, "invalid event cursor")
	}
	first, err := d.store.FirstEventID(ctx)
	if err != nil {
		return rpc.ReplayPlan{}, err
	}
	if after > last {
		return rpc.ReplayPlan{}, rpc.NewError(rpc.CodeInvalidParams, "event cursor is ahead of the journal")
	}
	if (first > 0 && after < first-1) || (first == 0 && after < last) {
		return rpc.ReplayPlan{}, rpc.NewError(rpc.CodeCursorExpired, "event cursor expired")
	}
	plan.Cursor = params.After
	position := after
	for position < last {
		page, err := d.store.EventsAfter(ctx, position, storeFilter, eventReplayPage)
		if err != nil {
			return rpc.ReplayPlan{}, err
		}
		if len(page) == 0 {
			break
		}
		for _, entry := range page {
			if entry.ID > last {
				break
			}
			position = entry.ID
			policy := replayPolicy
			if entry.ChatID != nil && !policy.Allowed(*entry.ChatID) {
				continue
			}
			if entry.ChatID == nil && entry.Type == rpc.EventMessageDelete && policy.Enabled() {
				var data rpc.MessageDeleteData
				if json.Unmarshal(entry.Payload, &data) != nil {
					continue
				}
				var visible []int
				for _, id := range data.IDs {
					chats, err := d.store.ChatsOfMessages(ctx, []int{id})
					if err != nil {
						return rpc.ReplayPlan{}, err
					}
					allowed := len(chats) > 0
					for _, chat := range chats {
						if !policy.Allowed(chat) {
							allowed = false
						}
					}
					if allowed {
						visible = append(visible, id)
					}
				}
				if len(visible) == 0 {
					continue
				}
				data.IDs = visible
				entry.Payload, err = json.Marshal(data)
				if err != nil {
					return rpc.ReplayPlan{}, err
				}
			}
			event := rpc.Event{ID: state.cursor(entry.ID), Type: entry.Type, ChatID: entry.ChatID, Time: entry.CreatedAt.Format(time.RFC3339), Data: entry.Payload}
			if rpc.MatchesTopic(event, params.Topic) {
				plan.Events = append(plan.Events, event)
				plan.Cursor = event.ID
			}
		}
		if len(page) < eventReplayPage || page[len(page)-1].ID >= last {
			break
		}
	}
	first, err = d.store.FirstEventID(ctx)
	if err != nil {
		return rpc.ReplayPlan{}, err
	}
	if (first > 0 && after < first-1) || (first == 0 && after < last) {
		return rpc.ReplayPlan{}, rpc.NewError(rpc.CodeCursorExpired, "event cursor expired")
	}
	plan.Cursor = state.cursor(last)
	return plan, nil
}

func (d *daemon) pruneEvents(ctx context.Context, every, retention time.Duration, keep int) {
	prune := func() {
		pruneCtx, cancel := context.WithTimeout(ctx, eventSaveTimeout)
		defer cancel()
		if _, err := d.store.PruneEvents(pruneCtx, time.Now().Add(-retention), keep); err != nil {
			d.log.Error("event pruning failed")
		}
	}
	prune()
	ticker := time.NewTicker(every)
	defer ticker.Stop()
	optimizeTicker := time.NewTicker(6 * time.Hour)
	defer optimizeTicker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			prune()
			d.checkpointDatabases(ctx)
		case <-optimizeTicker.C:
			d.optimizeDatabases(ctx)
		}
	}
}

func (d *daemon) checkpointDatabases(ctx context.Context) {
	if size, err := d.store.CheckpointWAL(ctx); err != nil {
		d.log.Error("database checkpoint failed", "error", err)
	} else {
		d.log.Info("database WAL size", "database", "store", "wal_bytes", size)
	}
	if d.vectors != nil {
		if size, err := d.vectors.CheckpointWAL(ctx); err != nil {
			d.log.Error("vector database checkpoint failed", "error", err)
		} else {
			d.log.Info("database WAL size", "database", "vectors", "wal_bytes", size)
		}
	}
}

func (d *daemon) optimizeDatabases(ctx context.Context) {
	if err := d.store.Optimize(ctx); err != nil {
		d.log.Error("database optimization failed", "error", err)
	}
	if d.vectors != nil {
		if err := d.vectors.Optimize(ctx); err != nil {
			d.log.Error("vector database optimization failed", "error", err)
		}
	}
}
