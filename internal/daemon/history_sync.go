package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"sort"
	"sync"
	"time"

	"tg-cli/internal/chatref"
	"tg-cli/internal/rpc"
	"tg-cli/internal/store"
)

const historySyncPause = 2 * time.Second

// defaultHistorySyncPause is the page pause of a manual load.
func defaultHistorySyncPause() time.Duration { return historySyncPause }

type historySyncTimer interface {
	C() <-chan time.Time
	Stop() bool
}

type historySyncClock interface {
	Now() time.Time
	NewTimer(time.Duration) historySyncTimer
}

type realHistorySyncClock struct{}
type realHistorySyncTimer struct{ *time.Timer }

type historySyncLane int

const (
	laneManual historySyncLane = iota
	laneCatchup
	laneBackground
)

func (realHistorySyncClock) Now() time.Time { return time.Now() }
func (realHistorySyncClock) NewTimer(d time.Duration) historySyncTimer {
	return realHistorySyncTimer{time.NewTimer(d)}
}
func (t realHistorySyncTimer) C() <-chan time.Time { return t.Timer.C }

type historySyncTask struct {
	rpc.HistorySyncJob
	ref    chatref.Ref
	offset int
	ctx    context.Context
	cancel context.CancelFunc
	// pause returns the wait before the next page; it is called once per page.
	pause func() time.Duration
	// depth is the limit of a depth-limited load; the zero value is no limit.
	depth    historyDepth
	lane     historySyncLane
	since    time.Time
	aliveAt  int64
	gapStart int
	hadGap   bool
	// final is closed, under the manager mutex, when the job reaches done,
	// failed or cancelled.
	final chan struct{}
}

func (t *historySyncTask) active() bool {
	return t.State == rpc.HistorySyncQueued || t.State == rpc.HistorySyncRunning
}

// historySyncManager owns one worker for all chats and joins it on shutdown.
type historySyncManager struct {
	d      *daemon
	clock  historySyncClock
	ctx    context.Context
	cancel context.CancelFunc
	done   chan struct{}
	wake   chan struct{}

	mu       sync.Mutex
	jobs     map[int64]*historySyncTask
	catchups map[int64]*historySyncTask
	queue    []*historySyncTask
	current  *historySyncTask
}

func newHistorySyncManager(ctx context.Context, d *daemon, clock historySyncClock) *historySyncManager {
	if clock == nil {
		clock = realHistorySyncClock{}
	}
	ctx, cancel := context.WithCancel(ctx)
	m := &historySyncManager{
		d: d, clock: clock, ctx: ctx, cancel: cancel,
		done: make(chan struct{}), wake: make(chan struct{}, 1),
		jobs: make(map[int64]*historySyncTask), catchups: make(map[int64]*historySyncTask),
	}
	go m.run()
	return m
}

func (m *historySyncManager) close() {
	m.cancel()
	m.mu.Lock()
	for _, task := range append([]*historySyncTask(nil), m.queue...) {
		m.cancelTaskLocked(task)
	}
	m.queue = nil
	m.mu.Unlock()
	<-m.done
}

func (m *historySyncManager) hasActive() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.current != nil || len(m.queue) > 0
}

func (m *historySyncManager) signal() {
	select {
	case m.wake <- struct{}{}:
	default:
	}
}

func (m *historySyncManager) now() string {
	return m.clock.Now().UTC().Format(time.RFC3339)
}

// start queues a manual load. A manual load has priority over a background
// one: it cancels the background job, queued or running, and waits only for
// the manual jobs ahead of it.
func (m *historySyncManager) start(chatID int64, ref chatref.Ref, state store.SyncProgress) (rpc.HistorySyncJob, error) {
	return m.startDepth(chatID, ref, state, historyDepth{}, false)
}

// startDepth is start with a depth limit. depthMet tells that the chat already
// holds enough saved messages for the limit: the job is done at once, without a
// request, and it leaves a running background load alone.
func (m *historySyncManager) startDepth(chatID int64, ref chatref.Ref, state store.SyncProgress, depth historyDepth, depthMet bool) (rpc.HistorySyncJob, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.ctx.Err(); err != nil {
		return rpc.HistorySyncJob{}, rpc.NewError(rpc.CodeBusy, "history sync is stopping")
	}
	if existing := m.jobs[chatID]; existing != nil && existing.active() && existing.Source == rpc.HistorySyncManual {
		return existing.HistorySyncJob, nil
	}
	if state.GapFrom != nil && state.GapTo != nil || !state.Complete && !depthMet {
		m.cancelBackgroundLocked()
	}
	return m.enqueueLocked(chatID, ref, state, rpc.HistorySyncManual, nil, depth, depthMet, laneManual), nil
}

// startBackground queues a background load only when the manager is idle.
// The check and the queueing happen under one lock, so a manual load that
// arrives meanwhile either goes first or makes this call return busy.
func (m *historySyncManager) startBackground(chatID int64, ref chatref.Ref, state store.SyncProgress, pause func() time.Duration) (rpc.HistorySyncJob, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.ctx.Err(); err != nil {
		return rpc.HistorySyncJob{}, rpc.NewError(rpc.CodeBusy, "history sync is stopping")
	}
	if m.current != nil || len(m.queue) > 0 {
		return rpc.HistorySyncJob{}, rpc.NewError(rpc.CodeBusy, "history sync is busy")
	}
	return m.enqueueLocked(chatID, ref, state, rpc.HistorySyncBackground, pause, historyDepth{}, false, laneBackground), nil
}

func (m *historySyncManager) enqueueLocked(chatID int64, ref chatref.Ref, state store.SyncProgress, source string, pause func() time.Duration, depth historyDepth, depthMet bool, lane historySyncLane) rpc.HistorySyncJob {
	if pause == nil {
		pause = defaultHistorySyncPause
	}
	when := m.now()
	jobCtx, cancel := context.WithCancel(m.ctx)
	task := &historySyncTask{
		HistorySyncJob: rpc.HistorySyncJob{
			ChatID: chatID, State: rpc.HistorySyncQueued, Source: source,
			OldestID: state.OldestID, NewestID: state.NewestID, Complete: state.Complete,
			FirstMessageDate: state.FirstMessageDate,
			GapFrom:          state.GapFrom, GapTo: state.GapTo,
			StartedAt: when, UpdatedAt: when,
		},
		ref: ref, ctx: jobCtx, cancel: cancel, pause: pause, depth: depth, final: make(chan struct{}),
	}
	task.Messages, task.Since = depth.Messages, depth.sinceText()
	task.lane = lane
	if state.OldestID != nil {
		task.offset = *state.OldestID
	}
	if source == rpc.HistorySyncManual && state.GapFrom != nil && state.GapTo != nil {
		task.hadGap = true
		task.gapStart = *state.GapTo
		task.offset = task.gapStart
	}
	if source != rpc.HistorySyncCatchup && !task.hadGap && (state.Complete || depthMet) {
		task.DepthReached = depthMet && !state.Complete
		m.setStateLocked(task, rpc.HistorySyncDone, 0, "")
		cancel()
	} else {
		i := 0
		for i < len(m.queue) && m.queue[i].lane <= task.lane {
			i++
		}
		m.queue = append(m.queue, nil)
		copy(m.queue[i+1:], m.queue[i:])
		m.queue[i] = task
		m.signal()
	}
	if source == rpc.HistorySyncCatchup {
		m.catchups[chatID] = task
	} else {
		m.jobs[chatID] = task
	}
	return task.HistorySyncJob
}

// setStateLocked moves a job to state and releases its waiters when the state
// is final. The caller holds m.mu.
func (m *historySyncManager) setStateLocked(task *historySyncTask, state string, code int, message string) {
	task.State = state
	task.ErrorCode = code
	task.Error = message
	task.UpdatedAt = m.now()
	if !task.active() {
		select {
		case <-task.final:
		default:
			close(task.final)
		}
	}
	if !task.active() {
		// A stopped load may have saved pages, including on failure or cancellation.
		m.d.triggerSemanticIndex(task.ChatID)
	}
}

// cancelTaskLocked cancels a queued or running job and drops it from the
// queue. Saved pages stay: the next load continues from oldest_id.
func (m *historySyncManager) cancelTaskLocked(task *historySyncTask) {
	if !task.active() {
		return
	}
	for i, queued := range m.queue {
		if queued == task {
			m.queue = append(m.queue[:i], m.queue[i+1:]...)
			break
		}
	}
	m.setStateLocked(task, rpc.HistorySyncCancelled, 0, "")
	task.cancel()
}

func (m *historySyncManager) cancelBackgroundLocked() {
	for _, task := range append([]*historySyncTask(nil), m.queue...) {
		if task.Source == rpc.HistorySyncBackground {
			m.cancelTaskLocked(task)
		}
	}
	if m.current != nil && m.current.Source == rpc.HistorySyncBackground {
		m.cancelTaskLocked(m.current)
	}
}

// cancelBackground cancels the current and queued background jobs and leaves
// manual ones alone. It is safe when there are none.
func (m *historySyncManager) cancelBackground() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.cancelBackgroundLocked()
}

// cancelAll cancels every queued job and the running one, whatever their source,
// and returns how many it cancelled. Saved pages stay.
func (m *historySyncManager) cancelAll() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	cancelled := 0
	for _, task := range append([]*historySyncTask(nil), m.queue...) {
		m.cancelTaskLocked(task)
		cancelled++
	}
	if m.current != nil && m.current.active() {
		m.cancelTaskLocked(m.current)
		cancelled++
	}
	return cancelled
}

// activeJob reports whether the chat has a queued or running job.
func (m *historySyncManager) activeJob(chatID int64) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	task, catchup := m.jobs[chatID], m.catchups[chatID]
	return task != nil && task.active() || catchup != nil && catchup.active()
}

// waitJob blocks while the job of the chat is queued or running and returns
// its final snapshot. A chat without a job returns at once as idle.
func (m *historySyncManager) waitJob(ctx context.Context, chatID int64) (rpc.HistorySyncJob, error) {
	m.mu.Lock()
	task := m.jobs[chatID]
	if task == nil || !task.active() && m.catchups[chatID] != nil && m.catchups[chatID].active() {
		task = m.catchups[chatID]
	}
	if task == nil {
		m.mu.Unlock()
		return rpc.HistorySyncJob{ChatID: chatID, State: rpc.HistorySyncIdle}, nil
	}
	final := task.final
	m.mu.Unlock()
	select {
	case <-final:
	case <-m.done:
	case <-ctx.Done():
		return rpc.HistorySyncJob{}, ctx.Err()
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	return task.HistorySyncJob, nil
}

func (m *historySyncManager) cancelJob(chatID int64) *rpc.HistorySyncJob {
	m.mu.Lock()
	defer m.mu.Unlock()
	task := m.jobs[chatID]
	if task == nil || !task.active() && m.catchups[chatID] != nil && m.catchups[chatID].active() {
		task = m.catchups[chatID]
	}
	if task == nil {
		return nil
	}
	m.cancelTaskLocked(task)
	if other := m.catchups[chatID]; other != nil && other != task {
		m.cancelTaskLocked(other)
	}
	result := task.HistorySyncJob
	return &result
}

func (m *historySyncManager) snapshot(chatID int64) *rpc.HistorySyncJob {
	m.mu.Lock()
	task := m.jobs[chatID]
	if task == nil || !task.active() && m.catchups[chatID] != nil && m.catchups[chatID].active() {
		task = m.catchups[chatID]
	}
	if task == nil {
		m.mu.Unlock()
		return nil
	}
	m.mu.Unlock()
	return m.snapshotTask(task)
}

func (m *historySyncManager) snapshotTask(task *historySyncTask) *rpc.HistorySyncJob {
	m.mu.Lock()
	result := task.HistorySyncJob
	running := task == m.current && task.State == rpc.HistorySyncRunning
	m.mu.Unlock()
	if running {
		client := m.d.opts.Telegram
		release := func() {}
		if m.d.opts.NewTelegram != nil {
			var err error
			_, client, release, err = m.d.acquireTelegram(context.Background())
			if err != nil {
				return &result
			}
		}
		defer release()
		if remaining := client.FloodWaitRemaining(); remaining > 0 {
			result.State = rpc.HistorySyncWaitingFlood
			result.WaitSeconds = int(remaining / time.Second)
			if remaining%time.Second != 0 {
				result.WaitSeconds++
			}
		}
	}
	return &result
}

func (m *historySyncManager) chatIDForRef(ref chatref.Ref) (int64, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for id, task := range m.jobs {
		if task.ref == ref {
			return id, true
		}
	}
	for id, task := range m.catchups {
		if task.ref == ref {
			return id, true
		}
	}
	return 0, false
}

func (m *historySyncManager) snapshots() []rpc.HistorySyncJob {
	m.mu.Lock()
	tasks := make([]*historySyncTask, 0, len(m.jobs)+len(m.catchups))
	for _, task := range m.jobs {
		tasks = append(tasks, task)
	}
	for _, task := range m.catchups {
		tasks = append(tasks, task)
	}
	m.mu.Unlock()
	sort.Slice(tasks, func(i, j int) bool {
		if tasks[i].ChatID == tasks[j].ChatID {
			return tasks[i].Source != rpc.HistorySyncCatchup
		}
		return tasks[i].ChatID < tasks[j].ChatID
	})
	policy := m.d.policy()
	jobs := make([]rpc.HistorySyncJob, 0, len(tasks))
	for _, task := range tasks {
		if !policy.Allowed(task.ChatID) {
			continue
		}
		jobs = append(jobs, *m.snapshotTask(task))
	}
	return jobs
}

func (m *historySyncManager) run() {
	defer close(m.done)
	for {
		m.mu.Lock()
		if m.ctx.Err() != nil {
			m.mu.Unlock()
			return
		}
		if len(m.queue) == 0 {
			m.mu.Unlock()
			select {
			case <-m.ctx.Done():
				return
			case <-m.wake:
				continue
			}
		}
		task := m.queue[0]
		m.queue = m.queue[1:]
		m.current = task
		task.State = rpc.HistorySyncRunning
		task.UpdatedAt = m.now()
		m.mu.Unlock()

		if task.Source == rpc.HistorySyncCatchup {
			m.runCatchupTask(task)
		} else {
			m.runTask(task)
		}
		m.mu.Lock()
		optimize := task.State == rpc.HistorySyncDone && task.Loaded > 10000
		m.mu.Unlock()
		if optimize {
			m.d.optimizeDatabases(m.ctx)
		}
		task.cancel()
		m.mu.Lock()
		m.current = nil
		m.mu.Unlock()
	}
}

func (m *historySyncManager) finish(task *historySyncTask, state string, code int, message string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if task.State == rpc.HistorySyncCancelled {
		return
	}
	m.setStateLocked(task, state, code, message)
}

// finishDepth ends a job that reached its depth limit: it is done, but not
// complete, so the next load goes on from the oldest saved message.
func (m *historySyncManager) finishDepth(task *historySyncTask) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if task.State == rpc.HistorySyncCancelled {
		return
	}
	task.DepthReached = true
	m.setStateLocked(task, rpc.HistorySyncDone, 0, "")
}

func (m *historySyncManager) fail(task *historySyncTask, err error) {
	if task.ctx.Err() != nil {
		m.finish(task, rpc.HistorySyncCancelled, 0, "")
		return
	}
	var rpcErr *rpc.Error
	if errors.As(err, &rpcErr) {
		m.finish(task, rpc.HistorySyncFailed, rpcErr.Code, "history sync failed")
		return
	}
	m.finish(task, rpc.HistorySyncFailed, rpc.CodeInternal, "history sync failed")
}

func (m *historySyncManager) recordPage(task *historySyncTask, progress *store.SyncProgress, loaded int) {
	m.mu.Lock()
	defer m.mu.Unlock()
	task.Pages++
	task.Loaded += loaded
	if progress != nil {
		task.OldestID = progress.OldestID
		task.NewestID = progress.NewestID
		task.Complete = progress.Complete
		task.FirstMessageDate = progress.FirstMessageDate
		task.GapFrom, task.GapTo = progress.GapFrom, progress.GapTo
	}
	task.UpdatedAt = m.now()
}

func (m *historySyncManager) runTask(task *historySyncTask) {
	ctx := task.ctx
	client := m.d.opts.Telegram
	release := func() {}
	if m.d.opts.NewTelegram != nil {
		var err error
		ctx, client, release, err = m.d.acquireTelegram(ctx)
		if err != nil {
			m.fail(task, err)
			return
		}
	}
	defer release()
	fail := func(err error) {
		if ctx.Err() != nil {
			m.finish(task, rpc.HistorySyncCancelled, 0, "")
			return
		}
		m.fail(task, err)
	}
	offset := task.offset
	gap := task.hadGap
	loaded := 0
	for {
		if ctx.Err() != nil {
			m.finish(task, rpc.HistorySyncCancelled, 0, "")
			return
		}
		if !m.d.policy().Allowed(task.ChatID) {
			m.finish(task, rpc.HistorySyncFailed, rpc.CodeNotFound, rpc.ErrChatNotFound().Message)
			return
		}
		requestedAt := time.Now().Unix()
		page, err := client.HistoryPage(ctx, task.ref, offset)
		if err != nil {
			fail(err)
			return
		}
		if ctx.Err() != nil {
			m.finish(task, rpc.HistorySyncCancelled, 0, "")
			return
		}
		if !m.d.policy().Allowed(task.ChatID) {
			m.finish(task, rpc.HistorySyncFailed, rpc.CodeNotFound, rpc.ErrChatNotFound().Message)
			return
		}
		if gap {
			state := gapPageState{gap: gap, offset: offset, loaded: loaded, requestedAt: requestedAt}
			done := m.passGapPage(ctx, task, page, &state)
			gap, offset, loaded = state.gap, state.offset, state.loaded
			if done {
				return
			}
			continue
		}
		if page.Empty {
			progress, err := m.d.store.SaveHistoryPage(ctx, task.ChatID, nil, nil, true, store.GapPass{})
			if err != nil {
				fail(err)
				return
			}
			m.recordPage(task, &progress, 0)
			m.finish(task, rpc.HistorySyncDone, 0, "")
			return
		}
		if page.RawNextOffsetID <= 0 || offset > 0 && page.RawNextOffsetID >= offset {
			m.finish(task, rpc.HistorySyncFailed, rpc.CodeTelegram, "history page offset did not advance")
			return
		}
		if len(page.Messages) > 0 {
			messages, people, _, err := convertStoredMessages(page.Messages, true)
			if err != nil {
				fail(err)
				return
			}
			progress, err := m.d.store.SaveHistoryPage(ctx, task.ChatID, messages, people, false, store.GapPass{RequestedAt: requestedAt})
			if err != nil {
				fail(err)
				return
			}
			m.recordPage(task, &progress, len(messages))
			loaded += len(messages)
			// The page is saved: queue its recent voice messages (no Telegram call).
			m.d.voiceSyncPage(ctx, task.ChatID, messages, m.clock.Now())
		} else {
			m.recordPage(task, nil, 0)
		}
		if task.hadGap && task.depth.Messages > 0 {
			if loaded >= task.depth.Messages {
				m.finishDepth(task)
				return
			}
		} else if task.depth.active() {
			count, oldest, err := m.d.store.MessageBounds(ctx, task.ChatID, task.depth.Messages)
			if err != nil {
				fail(err)
				return
			}
			if task.depth.satisfied(count, oldest) {
				m.finishDepth(task)
				return
			}
		} else if limit := m.d.historyLimitFor(ctx, task.ChatID); limit.Messages > 0 || limit.Since > 0 {
			// A full load: a limit of the settings ends it like the first message does.
			count, oldest, err := m.d.store.MessageBounds(ctx, task.ChatID, limit.Messages)
			if err != nil {
				fail(err)
				return
			}
			if limit.reached(count, oldest) {
				progress, err := m.d.store.MarkHistoryLimitReached(ctx, task.ChatID)
				if err != nil {
					fail(err)
					return
				}
				m.recordProgress(task, progress)
				m.finish(task, rpc.HistorySyncDone, 0, "")
				return
			}
		}
		offset = page.RawNextOffsetID
		timer := m.clock.NewTimer(task.pause())
		select {
		case <-ctx.Done():
			timer.Stop()
			m.finish(task, rpc.HistorySyncCancelled, 0, "")
			return
		case <-timer.C():
			timer.Stop()
		}
	}
}

type gapPageState struct {
	gap            bool
	offset, loaded int
	requestedAt    int64
}

func (m *historySyncManager) passGapPage(ctx context.Context, task *historySyncTask, page rpc.HistoryPage, state *gapPageState) bool {
	gap, offset, loaded := state.gap, state.offset, state.loaded
	defer func() { state.gap, state.offset, state.loaded = gap, offset, loaded }()
	fail := func(err error) {
		if ctx.Err() != nil {
			m.finish(task, rpc.HistorySyncCancelled, 0, "")
			return
		}
		m.fail(task, err)
	}
	if !page.Empty && (page.RawNextOffsetID <= 0 || page.RawNextOffsetID >= offset) {
		m.finish(task, rpc.HistorySyncFailed, rpc.CodeTelegram, "history page offset did not advance")
		return true
	}
	messages, people, _, err := convertStoredMessages(page.Messages, true)
	if err != nil {
		fail(err)
		return true
	}
	loaded += len(messages)
	depthMet := task.depth.Messages > 0 && loaded >= task.depth.Messages
	for _, msg := range messages {
		if task.depth.Since > 0 && msg.Date <= task.depth.Since {
			depthMet = true
		}
	}
	progress, err := m.d.store.SaveHistoryPage(ctx, task.ChatID, messages, people, page.Empty, store.GapPass{Active: true, Start: task.gapStart, Top: task.gapStart, Narrow: depthMet, RequestedAt: state.requestedAt})
	if err != nil {
		fail(err)
		return true
	}
	m.recordPage(task, &progress, len(messages))
	m.d.voiceSyncPage(ctx, task.ChatID, messages, m.clock.Now())
	if progress.GapFrom == nil || progress.GapTo == nil {
		gap = false
		if progress.Complete {
			m.finish(task, rpc.HistorySyncDone, 0, "")
			return true
		}
		if depthMet {
			m.finishDepth(task)
			return true
		}
		if task.depth.Since > 0 {
			count, oldest, err := m.d.store.MessageBounds(ctx, task.ChatID, task.depth.Messages)
			if err != nil {
				fail(err)
				return true
			}
			if task.depth.satisfied(count, oldest) {
				m.finishDepth(task)
				return true
			}
		} else if !task.depth.active() {
			limit := m.d.historyLimitFor(ctx, task.ChatID)
			if limit.Messages > 0 || limit.Since > 0 {
				count, oldest, err := m.d.store.MessageBounds(ctx, task.ChatID, limit.Messages)
				if err != nil {
					fail(err)
					return true
				}
				if limit.reached(count, oldest) {
					progress, err := m.d.store.MarkHistoryLimitReached(ctx, task.ChatID)
					if err != nil {
						fail(err)
						return true
					}
					m.recordProgress(task, progress)
					m.finish(task, rpc.HistorySyncDone, 0, "")
					return true
				}
			}
		}
		if progress.OldestID != nil {
			offset = *progress.OldestID
		} else if page.Empty {
			progress, err = m.d.store.SaveHistoryPage(ctx, task.ChatID, nil, nil, true, store.GapPass{})
			if err != nil {
				fail(err)
				return true
			}
			m.recordProgress(task, progress)
			m.finish(task, rpc.HistorySyncDone, 0, "")
			return true
		} else {
			offset = page.RawNextOffsetID
		}
	} else {
		if depthMet {
			m.finishDepth(task)
			return true
		}
		offset = page.RawNextOffsetID
	}
	timer := m.clock.NewTimer(task.pause())
	select {
	case <-ctx.Done():
		timer.Stop()
		m.finish(task, rpc.HistorySyncCancelled, 0, "")
		return true
	case <-timer.C():
		timer.Stop()
	}
	return false
}

func (d *daemon) resolveHistorySyncChat(ctx context.Context, name string) (chatref.Ref, int64, error) {
	ref, err := parseChatNoInvite(name)
	if err != nil {
		return chatref.Ref{}, 0, err
	}
	if err := d.requireAccount(ctx); err != nil {
		return chatref.Ref{}, 0, err
	}
	chat, err := d.requireAllowedChat(ctx, ref)
	if err != nil {
		return chatref.Ref{}, 0, err
	}
	if chat == nil {
		resolved, err := d.telegram(ctx).Resolve(ctx, ref)
		if err != nil {
			return chatref.Ref{}, 0, err
		}
		chat = &resolved
	}
	if !d.policy().Allowed(chat.ID) {
		return chatref.Ref{}, 0, rpc.ErrChatNotFound()
	}
	return ref, chat.ID, nil
}

// existingHistorySyncChat resolves a known job locally so a flood gate cannot
// prevent its status check or cancellation.
func (d *daemon) existingHistorySyncChat(ctx context.Context, name string) (int64, error) {
	ref, err := parseChatNoInvite(name)
	if err != nil {
		return 0, err
	}
	if ref.Kind == chatref.ID {
		if !d.policy().Allowed(ref.ID) {
			return 0, rpc.ErrUnknownChatID()
		}
		return ref.ID, nil
	}
	if id, found := d.sync.chatIDForRef(ref); found {
		if !d.policy().Allowed(id) {
			return 0, rpc.ErrChatNotFound()
		}
		return id, nil
	}
	_, id, err := d.resolveHistorySyncChat(ctx, name)
	return id, err
}

func (d *daemon) historySyncStart(ctx context.Context, params json.RawMessage) (any, error) {
	var p rpc.HistorySyncParams
	if err := decodeParams(params, &p); err != nil {
		return nil, err
	}
	ref, chatID, err := d.resolveHistorySyncChat(ctx, p.Chat)
	if err != nil {
		return nil, err
	}
	progress, _, err := d.store.SyncState(ctx, chatID)
	if err != nil {
		return nil, err
	}
	depth, err := parseHistoryDepth(p.Messages, p.Since, d.sync.clock.Now())
	if err != nil {
		return nil, err
	}
	depthMet := false
	if depth.active() && !progress.Complete && progress.GapFrom == nil {
		count, oldest, err := d.store.MessageBounds(ctx, chatID, depth.Messages)
		if err != nil {
			return nil, err
		}
		depthMet = depth.satisfied(count, oldest)
	}
	return d.sync.startDepth(chatID, ref, progress, depth, depthMet)
}

// historySyncCancelAll drops the whole queue and the running job. It is local:
// it needs no connection.
func (d *daemon) historySyncCancelAll(_ context.Context, _ json.RawMessage) (any, error) {
	return rpc.HistorySyncCancelAllResult{Cancelled: d.sync.cancelAll()}, nil
}

func (d *daemon) historySyncStatus(ctx context.Context, params json.RawMessage) (any, error) {
	var p rpc.HistorySyncStatusParams
	if err := decodeParams(params, &p); err != nil {
		return nil, err
	}
	if p.Chat == "" {
		return rpc.HistorySyncJobs{Jobs: d.sync.snapshots()}, nil
	}
	chatID, err := d.existingHistorySyncChat(ctx, p.Chat)
	if err != nil {
		return nil, err
	}
	if job := d.sync.snapshot(chatID); job != nil {
		return job, nil
	}
	return d.idleHistorySyncJob(ctx, p.Chat)
}

func (d *daemon) historySyncCancel(ctx context.Context, params json.RawMessage) (any, error) {
	var p rpc.HistorySyncParams
	if err := decodeParams(params, &p); err != nil {
		return nil, err
	}
	if err := d.requireAccount(ctx); err != nil {
		return nil, err
	}
	chatID, err := d.existingHistorySyncChat(ctx, p.Chat)
	if err != nil {
		return nil, err
	}
	if job := d.sync.cancelJob(chatID); job != nil {
		return job, nil
	}
	return d.idleHistorySyncJob(ctx, p.Chat)
}

func (d *daemon) idleHistorySyncJob(ctx context.Context, chat string) (rpc.HistorySyncJob, error) {
	_, chatID, err := d.resolveHistorySyncChat(ctx, chat)
	if err != nil {
		return rpc.HistorySyncJob{}, err
	}
	progress, _, err := d.store.SyncState(ctx, chatID)
	if err != nil {
		return rpc.HistorySyncJob{}, err
	}
	return rpc.HistorySyncJob{
		ChatID: chatID, State: rpc.HistorySyncIdle,
		OldestID: progress.OldestID, NewestID: progress.NewestID, Complete: progress.Complete,
		FirstMessageDate: progress.FirstMessageDate,
		GapFrom:          progress.GapFrom, GapTo: progress.GapTo,
	}, nil
}

// recordProgress copies the saved progress of a chat into the job without
// counting a page: a limit ended the load, no page was read.
func (m *historySyncManager) recordProgress(task *historySyncTask, progress store.SyncProgress) {
	m.mu.Lock()
	defer m.mu.Unlock()
	task.OldestID = progress.OldestID
	task.NewestID = progress.NewestID
	task.Complete = progress.Complete
	task.FirstMessageDate = progress.FirstMessageDate
	task.GapFrom, task.GapTo = progress.GapFrom, progress.GapTo
	task.UpdatedAt = m.now()
}

// startAuto queues a depth-limited load of a chat behind whatever is queued. It
// cancels nothing and never waits for an idle manager: the load of a new chat is
// short, and it must not push out a running load. A chat that has a job already
// is left alone. The job is a background one, so a manual start of the same
// chat replaces it. It reports whether it queued the job.
func (m *historySyncManager) startAuto(chatID int64, ref chatref.Ref, pause func() time.Duration, depth historyDepth) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.ctx.Err() != nil {
		return false
	}
	if existing := m.jobs[chatID]; existing != nil && existing.active() {
		return false
	}
	if existing := m.catchups[chatID]; existing != nil && existing.active() {
		return false
	}
	m.enqueueLocked(chatID, ref, store.SyncProgress{}, rpc.HistorySyncBackground, pause, depth, false, laneCatchup)
	return true
}
