package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"reflect"
	"sort"
	"sync"
	"time"

	"tg-cli/internal/access"
	"tg-cli/internal/embed"
	"tg-cli/internal/redact"
	"tg-cli/internal/rpc"
	"tg-cli/internal/store"
	"tg-cli/internal/vectors"
)

const (
	// semanticIndexPause is the wait between two embedding batches, so the
	// indexer does not hold the processor or the GPU for the whole run.
	semanticIndexPause = 100 * time.Millisecond
	// semanticOpenAge is the age of the last message after which a fragment is
	// closed: the conversation is over and an edit is worth an embedding.
	semanticOpenAge = 30 * time.Minute
	// semanticOpenGrowth is the growth in characters at which an open fragment is
	// embedded again, however young it is.
	semanticOpenGrowth = 300
	// semanticDefaultInterval is the wait between runs when the setting is zero.
	semanticDefaultInterval = 10 * time.Minute
	// semanticReasonLimit bounds the reason shown in the status.
	semanticReasonLimit = 200
	// fragmentPageSize bounds each database read; the next page repeats the unfinished span.
	fragmentPageSize = 5000

	semanticCancelled = "cancelled"
)

// semanticIndexer is the background worker of the semantic index. One goroutine
// wakes every Interval after the end of the previous run, and also on a start
// command or a trigger, reads the local messages, cuts them into fragments and
// keeps vectors.db in step with them. It reads the message database, writes only
// vectors.db, never calls Telegram, and sends fragment text only to the
// embedder. It does not exist when the feature is off.
type semanticIndexer struct {
	d     *daemon
	cfg   SemanticSearchConfig
	clock historySyncClock
	// pause is the wait between two batches; tests shorten it.
	pause time.Duration
	// root is the context of the daemon run; the goroutine ends with it.
	root context.Context
	done chan struct{}
	wake chan struct{}

	mu sync.Mutex
	// running is true from the moment a run is reserved until it ends.
	running   bool
	runCtx    context.Context
	cancelRun context.CancelFunc
	// pending records a trigger that arrived during a run: the run has already
	// read the messages, so one more run follows it.
	pending    bool
	st         rpc.SemanticIndexStatus
	dirty      map[int64]int64 // earliest affected date, zero forces a full chat scan
	allDirty   bool
	completed  bool
	lastFilter store.ChatFilter
	lastModel  embed.ModelInfo
	chatCounts map[int64]semanticChatCount
}

type semanticChatCount struct {
	total, indexed int
	tail           indexTail
}

// A later append can only extend or close the final span. Keep its input
// cursor (including any overlap), never its text.
type indexTail struct {
	before            store.FragmentCursor
	lastDate, firstID int64
	prefix, carried   int
	lastID            int64
}

// newSemanticIndexer builds the worker; start launches it. A nil clock means
// the real one.
func newSemanticIndexer(d *daemon, cfg SemanticSearchConfig, clock historySyncClock) *semanticIndexer {
	if clock == nil {
		clock = realHistorySyncClock{}
	}
	if cfg.Interval <= 0 {
		cfg.Interval = semanticDefaultInterval
	}
	return &semanticIndexer{
		d: d, cfg: cfg, clock: clock, pause: semanticIndexPause,
		done: make(chan struct{}), wake: make(chan struct{}, 1),
		allDirty: true, dirty: make(map[int64]int64), chatCounts: make(map[int64]semanticChatCount),
		st: rpc.SemanticIndexStatus{Enabled: true, State: rpc.SemanticIndexIdle},
	}
}

// startSemanticIndex launches the worker when the setting is on and the vector
// file and the embedder are open. Without them there is no goroutine: the
// daemon makes no request to Ollama and the status says why.
func (d *daemon) startSemanticIndex(ctx context.Context, clock historySyncClock) {
	if !d.opts.SemanticSearch.Enabled || d.vectors == nil || d.embedder == nil {
		return
	}
	d.semanticIndex = newSemanticIndexer(d, d.opts.SemanticSearch, clock)
	d.semanticIndex.start(ctx)
}

// triggerSemanticIndex asks for a run after new messages arrived. It is a no-op
// when the indexer does not exist.
func (d *daemon) triggerSemanticIndex(chats ...int64) {
	if d.semanticIndex != nil {
		d.semanticIndex.trigger(chats...)
	}
}

func (x *semanticIndexer) start(ctx context.Context) {
	x.root = ctx
	go x.loop(ctx)
}

func (x *semanticIndexer) wait() { <-x.done }

func (x *semanticIndexer) loop(ctx context.Context) {
	defer close(x.done)
	for {
		x.scheduleNext()
		timer := x.clock.NewTimer(x.cfg.Interval)
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-timer.C():
		case <-x.wake:
			timer.Stop()
		}
		runCtx := x.reserve()
		// A start command that reserved this run also sent a wake signal; the
		// timer may have won the race, and a stale signal would run twice.
		select {
		case <-x.wake:
		default:
		}
		x.finish(x.pass(runCtx), ctx)
	}
}

func (x *semanticIndexer) scheduleNext() {
	next := x.clock.Now().Add(x.cfg.Interval).Unix()
	x.mu.Lock()
	x.st.NextRunAt = &next
	x.mu.Unlock()
}

// reserve marks a run as started and returns its context. A start command
// reserves the run before the goroutine wakes, so its answer already says
// "indexing"; the goroutine then finds the reservation and uses it.
func (x *semanticIndexer) reserve() context.Context {
	x.mu.Lock()
	defer x.mu.Unlock()
	return x.reserveLocked()
}

func (x *semanticIndexer) reserveLocked() context.Context {
	if x.running {
		return x.runCtx
	}
	x.runCtx, x.cancelRun = context.WithCancel(x.root)
	x.running = true
	started := x.clock.Now().Unix()
	x.st.State = rpc.SemanticIndexIndexing
	x.st.Reason = ""
	x.st.Embedded, x.st.Removed = 0, 0
	x.st.CoverageMeasured = false
	x.st.StartedAt = &started
	x.st.FinishedAt = nil
	x.st.NextRunAt = nil
	return x.runCtx
}

// trigger asks for a run. During a run it only remembers the request.
func (x *semanticIndexer) trigger(chats ...int64) { x.triggerSince(0, chats...) }

func (x *semanticIndexer) triggerSince(date int64, chats ...int64) {
	x.mu.Lock()
	defer x.mu.Unlock()
	if len(chats) == 0 {
		x.allDirty = true
	} else {
		if x.dirty == nil {
			x.dirty = make(map[int64]int64)
		}
		for _, chat := range chats {
			if prev, ok := x.dirty[chat]; !ok || date < prev {
				x.dirty[chat] = date
			}
		}
	}
	if x.running {
		x.pending = true
		return
	}
	select {
	case x.wake <- struct{}{}:
	default:
	}
}

// startNow is the start command: it reserves a run and wakes the goroutine. A
// run in progress is reported unchanged.
func (x *semanticIndexer) startNow() rpc.SemanticIndexStatus {
	x.mu.Lock()
	defer x.mu.Unlock()
	if !x.running {
		x.reserveLocked()
		select {
		case x.wake <- struct{}{}:
		default:
		}
	}
	return x.statusLocked()
}

// cancelRunNow is the cancel command: the run stops, what it stored stays.
func (x *semanticIndexer) cancelRunNow() rpc.SemanticIndexStatus {
	x.mu.Lock()
	defer x.mu.Unlock()
	if x.running {
		x.cancelRun()
	}
	return x.statusLocked()
}

func (x *semanticIndexer) status() rpc.SemanticIndexStatus {
	x.mu.Lock()
	defer x.mu.Unlock()
	return x.statusLocked()
}

func (x *semanticIndexer) statusLocked() rpc.SemanticIndexStatus { return x.st }

func (x *semanticIndexer) update(f func(*rpc.SemanticIndexStatus)) {
	x.mu.Lock()
	f(&x.st)
	x.mu.Unlock()
}

// outcome is how a run ended.
type outcome struct {
	state  string
	reason string
}

var idleOutcome = outcome{state: rpc.SemanticIndexIdle}

// finish records the end of a run. A cancelled run is idle again with the reason
// "cancelled": it is not a failure.
func (x *semanticIndexer) finish(out outcome, parent context.Context) {
	now := x.clock.Now().Unix()
	x.mu.Lock()
	x.running = false
	x.cancelRun()
	x.st.State, x.st.Reason = out.state, out.reason
	x.st.FinishedAt = &now
	if x.pending {
		x.pending = false
		select {
		case x.wake <- struct{}{}:
		default:
		}
	}
	st := x.st
	x.mu.Unlock()
	if parent.Err() == nil {
		x.d.log.Info("semantic index run ended", "state", st.State, "reason", st.Reason,
			"total", st.Total, "indexed", st.Indexed, "embedded", st.Embedded, "removed", st.Removed)
	}
}

// fragment is a span that goes into the vector index and the hash of its text.
type fragment struct {
	span vectors.Span
	hash string
	text string
}

func (f fragment) key() vectors.Key {
	return vectors.Key{ChatID: f.span.ChatID, FirstID: f.span.FirstID}
}

// cutPage leaves the last span for the next page unless this is the end.
// A span always covers consecutive input rows, including any repeated tail.
func cutPage(msgs []store.FragmentMessage, final bool, carried int) (frags []fragment, tail int) {
	input := make([]vectors.Msg, len(msgs))
	for i, m := range msgs {
		input[i] = vectors.Msg{ID: m.ID, ChatID: m.ChatID, TopicID: m.TopicID, Date: m.Date, Chars: m.Chars, ReplyTo: m.ReplyTo}
	}
	spans := vectors.ResumeChunk(input, carried)
	if len(spans) == 0 {
		return nil, 0
	}
	tail = len(msgs) - spans[len(spans)-1].MsgCount
	if !final {
		spans = spans[:len(spans)-1]
	}
	start := 0
	var texts []string
	for _, span := range spans {
		if !span.Indexable() {
			continue
		}
		for msgs[start].ChatID != span.ChatID || msgs[start].ID != span.FirstID {
			start++
		}
		texts = texts[:0]
		for _, m := range msgs[start : start+span.MsgCount] {
			texts = append(texts, m.Text)
		}
		text := vectors.FragmentText(texts)
		span.IDs = nil
		frags = append(frags, fragment{span: span, hash: vectors.TextHash(text), text: text})
	}
	return frags, tail
}

// pass is one run. It reads, reconciles and embeds; it returns how it ended.
func (x *semanticIndexer) pass(ctx context.Context) (out outcome) {
	d := x.d
	policy := d.policy()
	if policy.Closed() {
		return outcome{state: rpc.SemanticIndexError, reason: "the access policy could not be read"}
	}
	info, err := d.embedder.Identity(ctx)
	if err != nil {
		return x.failure(ctx, "model info", err)
	}
	policy = d.policy()
	filter := chatFilter(policy)
	x.mu.Lock()
	full := !x.completed || x.allDirty || !reflect.DeepEqual(filter, x.lastFilter) || info.Name != x.lastModel.Name || info.Digest != x.lastModel.Digest
	dirty := x.dirty
	x.dirty = make(map[int64]int64)
	x.allDirty = false
	x.mu.Unlock()
	defer func() {
		x.mu.Lock()
		defer x.mu.Unlock()
		if out.state != rpc.SemanticIndexIdle || out.reason != "" {
			if full {
				x.allDirty = true
			} else {
				for id := range dirty {
					x.dirty[id] = 0
				}
			}
		} else {
			x.completed = true
			if !reflect.DeepEqual(chatFilter(d.policy()), filter) {
				x.allDirty = true
			}
			x.lastFilter = filter
			x.lastModel = info
		}
	}()
	x.update(func(s *rpc.SemanticIndexStatus) {
		s.Model, s.ModelDigest = info.Name, info.Digest
		s.CoverageMeasured = true
	})
	if full {
		chats, err := d.store.FragmentChats(ctx, filter)
		if err != nil {
			return x.failure(ctx, "list message chats", err)
		}
		storedChats, e := d.vectors.ChatIDs(ctx)
		if e != nil {
			return x.failure(ctx, "list vector chats", e)
		}
		dirty = make(map[int64]int64)
		for _, chat := range chats {
			dirty[chat] = 0
		}
		for _, chat := range storedChats {
			dirty[chat] = 0
		}
		x.chatCounts = make(map[int64]semanticChatCount)
		x.update(func(s *rpc.SemanticIndexStatus) { s.Total, s.Indexed = 0, 0 })
	}
	ids := make([]int64, 0, len(dirty))
	for id := range dirty {
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { return ids[i] < ids[j] })
	for _, id := range ids {
		if result := x.indexChat(ctx, id, dirty[id], d.policy().Allowed(id), info); result != idleOutcome {
			return result
		}
	}
	return idleOutcome
}

func (x *semanticIndexer) indexChat(ctx context.Context, id, changed int64, allowed bool, info embed.ModelInfo) outcome {
	old := x.chatCounts[id]
	var cursor store.FragmentCursor
	var resume indexTail
	var count semanticChatCount
	var stored []vectors.FragmentMeta
	var err error
	if allowed && old.tail.firstID != 0 && changed > old.tail.lastDate {
		resume = old.tail
		cursor = resume.before
		count.total = old.tail.prefix
		count.indexed = count.total
		stored, err = x.d.vectors.ListKey(ctx, vectors.Key{ChatID: id, FirstID: old.tail.firstID})
	} else {
		stored, err = x.d.vectors.ListChat(ctx, id)
	}
	if err != nil {
		return x.failure(ctx, "list vectors", err)
	}
	remaining := make(map[vectors.Key]vectors.FragmentMeta, len(stored))
	for _, m := range stored {
		remaining[m.Key()] = m
	}
	x.update(func(s *rpc.SemanticIndexStatus) {
		s.Total += count.total - old.total
		s.Indexed += count.indexed - old.indexed
	})
	defer func() { x.chatCounts[id] = count }()
	var pending int64
	embedded := false
	result := idleOutcome
	for allowed {
		var current access.Policy
		release, lockErr := x.d.lockAccess(func(p access.Policy) error { current = p; return readCheck(id)(p) })
		if lockErr != nil {
			// A partial scan cannot establish which keys are stale.
			x.mu.Lock()
			x.allDirty = true
			x.mu.Unlock()
			return idleOutcome
		}
		page, _, err := x.d.store.MessagesForFragmentsChat(ctx, chatFilter(current), id, cursor, fragmentPageSize)
		release()
		if err != nil {
			return x.failure(ctx, "read messages", err)
		}
		// A concurrent edit can invalidate a cursor between page reads.
		if resume.carried > 0 && (len(page) < resume.carried || page[0].ID != resume.firstID || page[resume.carried-1].ID != resume.lastID || page[resume.carried-1].Date != resume.lastDate) {
			return x.failure(ctx, "resume index", errors.New("chat changed during indexing"))
		}
		if len(page) == 0 {
			break
		}
		final := len(page) < fragmentPageSize
		frags, tail := cutPage(page, final, resume.carried)
		if tail > 0 {
			prev := page[tail-1]
			cursor = store.FragmentCursor{Date: prev.Date, ID: prev.ID}
		}
		last := page[len(page)-1]
		resume = indexTail{before: cursor, firstID: page[tail].ID, lastDate: last.Date, lastID: last.ID, carried: len(page) - tail}
		jobs, indexed, wait, updates := x.plan(frags, remaining, info)
		if len(updates) > 0 {
			release, lockErr := x.d.lockAccess(readCheck(id))
			if lockErr != nil {
				return idleOutcome
			}
			err := x.d.vectors.UpdateMetadata(ctx, updates)
			release()
			if err != nil {
				return x.failure(ctx, "update fragment metadata", err)
			}
		}
		if pending == 0 {
			pending = wait
		}
		for _, f := range frags {
			delete(remaining, f.key())
		}
		count.total += len(frags)
		count.indexed += indexed
		x.update(func(s *rpc.SemanticIndexStatus) { s.Total += len(frags); s.Indexed += indexed })
		// On model failure finish discovering live keys, without another model
		// call. Prune only after the whole range has been read successfully.
		if len(jobs) > 0 && result == idleOutcome {
			if embedded && !x.sleep(ctx, x.pause) {
				return outcome{state: rpc.SemanticIndexIdle, reason: semanticCancelled}
			}
			before := x.status().Indexed
			result = x.embedAll(ctx, jobs, info)
			count.indexed += x.status().Indexed - before
			if ctx.Err() != nil {
				return outcome{state: rpc.SemanticIndexIdle, reason: semanticCancelled}
			}
			embedded = true
		}
		if final {
			if (pending == 0 || pending == page[tail].ID) && count.total == count.indexed {
				prefix := count.total
				if len(frags) > 0 && frags[len(frags)-1].span.FirstID == page[tail].ID {
					prefix--
				}
				resume.prefix = prefix
				count.tail = resume
			}
			break
		}
	}
	stale := make([]vectors.Key, 0, len(remaining))
	for k := range remaining {
		stale = append(stale, k)
	}
	if err := x.d.vectors.DeleteKeys(ctx, stale); err != nil {
		return x.failure(ctx, "remove vectors", err)
	}
	x.update(func(s *rpc.SemanticIndexStatus) { s.Removed += len(stale) })
	if pending != 0 {
		x.mu.Lock()
		// A deferred last span can be revisited without rescanning the prefix.
		// Never override a concurrent edit that requires a deeper pass.
		if count.tail.firstID == 0 {
			x.dirty[id] = 0
		} else if _, ok := x.dirty[id]; !ok {
			x.dirty[id] = count.tail.lastDate + 1
		}
		x.mu.Unlock()
	}
	return result
}

// embedJob is a fragment to embed. fresh is true when the fragment has no vector
// of the current model yet, so storing one adds to the indexed count.
type embedJob struct {
	frag  fragment
	fresh bool
}

// plan picks the fragments to embed. A new key, another model or digest and a
// changed text all mean "again", with one exception: a fragment that is still
// open keeps its vector until it is closed or has grown enough. It also returns
// how many fragments already have a vector and the first deferred span ID.
func (x *semanticIndexer) plan(frags []fragment, stored map[vectors.Key]vectors.FragmentMeta, info embed.ModelInfo) ([]embedJob, int, int64, []vectors.FragmentMeta) {
	var updates []vectors.FragmentMeta
	var pending int64
	now := x.clock.Now().Unix()
	var jobs []embedJob
	indexed := 0
	for _, f := range frags {
		meta, ok := stored[f.key()]
		switch {
		case !ok || meta.Model != info.Name || meta.ModelDigest != info.Digest:
			jobs = append(jobs, embedJob{frag: f, fresh: true})
		case meta.TextHash == f.hash:
			indexed++
			// The embedding remains valid even when Telegram fills in a topic or
			// changes the dates or the boundaries of identical text.
			updated := meta
			updated.TopicID, updated.LastID = f.span.TopicID, f.span.LastID
			updated.StartsAt, updated.EndsAt, updated.Chars = f.span.StartsAt, f.span.EndsAt, int64(f.span.Chars)
			if updated != meta {
				updates = append(updates, updated)
			}
		default:
			indexed++
			closed := now-f.span.EndsAt >= int64(semanticOpenAge/time.Second)
			grown := int64(f.span.Chars)-meta.Chars >= semanticOpenGrowth
			if closed || grown {
				jobs = append(jobs, embedJob{frag: f})
			} else if pending == 0 {
				pending = f.span.FirstID
			}
		}
	}
	return jobs, indexed, pending, updates
}

// embedAll embeds the jobs in batches and stores each batch before the next one,
// so a failure keeps what is done and the next run goes on from there.
func (x *semanticIndexer) embedAll(ctx context.Context, jobs []embedJob, info embed.ModelInfo) outcome {
	d := x.d
	batch := x.cfg.Batch
	if batch < 1 {
		batch = embed.DefaultBatch
	}
	for from := 0; from < len(jobs); from += batch {
		if ctx.Err() != nil {
			return outcome{state: rpc.SemanticIndexIdle, reason: semanticCancelled}
		}
		candidates := jobs[from:min(from+batch, len(jobs))]
		policy := d.policy()
		chunk := make([]embedJob, 0, len(candidates))
		for _, job := range candidates {
			if policy.Allowed(job.frag.span.ChatID) {
				chunk = append(chunk, job)
			}
		}
		if len(chunk) == 0 {
			continue
		}
		texts := make([]string, len(chunk))
		for i, j := range chunk {
			texts[i] = j.frag.text
		}
		vecs, err := d.embedder.Embed(ctx, texts)
		if err != nil {
			return x.failure(ctx, "embed", err)
		}
		if len(vecs) != len(chunk) {
			return outcome{state: rpc.SemanticIndexError, reason: "embed: the embedder returned a wrong number of vectors"}
		}
		// A chat closed while the batch was embedding must not get a vector.
		release, lockErr := d.lockAccess(func(current access.Policy) error { policy = current; return nil })
		if lockErr != nil {
			return x.failure(ctx, "check access", lockErr)
		}
		put := make([]vectors.Fragment, 0, len(chunk))
		fresh := 0
		for i, j := range chunk {
			s := j.frag.span
			if !policy.Allowed(s.ChatID) {
				continue
			}
			put = append(put, vectors.Fragment{
				FragmentMeta: vectors.FragmentMeta{
					ChatID: s.ChatID, TopicID: s.TopicID, FirstID: s.FirstID, LastID: s.LastID,
					StartsAt: s.StartsAt, EndsAt: s.EndsAt, Chars: int64(s.Chars), TextHash: j.frag.hash,
					Model: info.Name, ModelDigest: info.Digest, EmbeddedAt: x.clock.Now().Unix(),
				},
				Vec: vecs[i],
			})
			if j.fresh {
				fresh++
			}
		}
		err = d.vectors.Put(ctx, put)
		release()
		if err != nil {
			return x.failure(ctx, "store vectors", err)
		}
		x.update(func(s *rpc.SemanticIndexStatus) { s.Embedded += len(put); s.Indexed += fresh })
		if from+batch < len(jobs) && !x.sleep(ctx, x.pause) {
			return outcome{state: rpc.SemanticIndexIdle, reason: semanticCancelled}
		}
	}
	return idleOutcome
}

// sleep waits on the clock between two batches. It reports false when ctx ended.
func (x *semanticIndexer) sleep(ctx context.Context, d time.Duration) bool {
	timer := x.clock.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C():
		return true
	}
}

// failure turns an error into the end state of a run. The reason never carries
// message text: the embed package copies none into its errors, and the other
// errors come from the database and the file system.
func (x *semanticIndexer) failure(ctx context.Context, what string, err error) outcome {
	switch {
	case ctx.Err() != nil:
		return outcome{state: rpc.SemanticIndexIdle, reason: semanticCancelled}
	case errors.Is(err, embed.ErrUnavailable):
		return outcome{state: rpc.SemanticIndexUnavailable, reason: "Ollama is not reachable at " + x.cfg.OllamaURL}
	case errors.Is(err, embed.ErrModelMissing):
		return outcome{state: rpc.SemanticIndexModelMissing, reason: "Ollama does not have the model " + x.cfg.Model}
	}
	reason := what + ": " + redact.Text(err.Error())
	if len(reason) > semanticReasonLimit {
		reason = reason[:semanticReasonLimit]
	}
	return outcome{state: rpc.SemanticIndexError, reason: reason}
}

// semanticIndexStatus is the status of the indexer; it exists also when the
// feature is off, and then it touches neither Ollama nor the file.
func (d *daemon) semanticIndexStatus() rpc.SemanticIndexStatus {
	switch {
	case !d.opts.SemanticSearch.Enabled:
		return rpc.SemanticIndexStatus{State: rpc.SemanticIndexDisabled}
	case d.semanticIndex == nil:
		reason := d.semanticFailure
		if reason == "" {
			reason = "the indexer is not running"
		}
		return rpc.SemanticIndexStatus{Enabled: true, State: rpc.SemanticIndexError, Reason: reason}
	}
	return d.semanticIndex.status()
}

// errSemanticOff is the answer of a command that needs the feature while it is off.
func errSemanticOff() *rpc.Error {
	return rpc.NewError(rpc.CodeInvalidParams, "semantic search is off: set semantic_search.enabled to true and restart the daemon")
}

// requireSemanticIndexer returns the worker or the error that explains why
// there is none.
func (d *daemon) requireSemanticIndexer() (*semanticIndexer, error) {
	if !d.opts.SemanticSearch.Enabled {
		return nil, errSemanticOff()
	}
	if d.semanticIndex == nil {
		return nil, rpc.NewError(rpc.CodeInternal, "semantic index is not running: "+d.semanticFailure)
	}
	return d.semanticIndex, nil
}

func (d *daemon) searchIndexStart(_ context.Context, params json.RawMessage) (any, error) {
	var p rpc.SearchIndexParams
	if err := decodeParams(params, &p); err != nil {
		return nil, err
	}
	x, err := d.requireSemanticIndexer()
	if err != nil {
		return nil, err
	}
	return x.startNow(), nil
}

func (d *daemon) searchIndexStatus(_ context.Context, params json.RawMessage) (any, error) {
	var p rpc.SearchIndexParams
	if err := decodeParams(params, &p); err != nil {
		return nil, err
	}
	return d.semanticIndexStatus(), nil
}

func (d *daemon) searchIndexCancel(_ context.Context, params json.RawMessage) (any, error) {
	var p rpc.SearchIndexParams
	if err := decodeParams(params, &p); err != nil {
		return nil, err
	}
	x, err := d.requireSemanticIndexer()
	if err != nil {
		return nil, err
	}
	return x.cancelRunNow(), nil
}
