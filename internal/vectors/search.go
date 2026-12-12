package vectors

import (
	"context"
	"errors"
	"fmt"
	"sort"
)

// Index finds the fragments nearest to a query vector. Store implements it by
// exhaustive scan; a later implementation may replace the scan if the corpus
// outgrows it.
type Index interface {
	Search(ctx context.Context, query []float32, k int, opts SearchOptions) ([]Hit, error)
}

var _ Index = (*Store)(nil)

// SearchOptions narrows a search.
type SearchOptions struct {
	// Model and ModelDigest select the rows to compare. Vectors of another
	// model or digest are never mixed in. Model is required.
	Model       string
	ModelDigest string
	// Allow, when set, is asked about each chat before any score is computed;
	// fragments of a chat it rejects are skipped.
	Allow func(chatID int64) bool
	// ChatID, when set, restricts the search to one chat.
	ChatID *int64
}

// Hit is one search result. Score is the cosine similarity of the query and
// the fragment; Meta carries the stored metadata.
type Hit struct {
	Key   Key
	Score float32
	Meta  FragmentMeta
}

// A generation shares immutable chat blocks and vector rows with its predecessor.
// Chats and their rows are sorted by key to preserve the tie order.
type group struct {
	dim, count int
	chats      []chatBlock
}

const blockRows = 256

type chatBlock struct {
	// maxLast bounds this block. prefixLast includes all earlier blocks of
	// the same chat so overlapping intervals cannot hide an earlier match.
	maxLast, prefixLast int64
	id                  int64
	rows                []vectorRow
}

type vectorRow struct {
	meta FragmentMeta
	vec  []float32
}

func (g *group) position(id int64) int {
	return sort.Search(len(g.chats), func(i int) bool { return g.chats[i].id >= id })
}

func (g *group) appendRow(m FragmentMeta, v []float32) {
	if len(g.chats) == 0 || g.chats[len(g.chats)-1].id != m.ChatID || len(g.chats[len(g.chats)-1].rows) == blockRows {
		block := chatBlock{id: m.ChatID}
		if n := len(g.chats); n > 0 && g.chats[n-1].id == m.ChatID {
			block.prefixLast = g.chats[n-1].prefixLast
		}
		g.chats = append(g.chats, block)
	}
	c := &g.chats[len(g.chats)-1]
	c.rows = append(c.rows, vectorRow{m, v})
	c.maxLast = max(c.maxLast, m.LastID)
	c.prefixLast = max(c.prefixLast, m.LastID)
	g.count++
}

// Snapshot pins one immutable generation for scoring and word-hit lookup.
// Its zero value represents an empty index.
type Snapshot struct{ g *group }

func (s *Store) Snapshot(ctx context.Context, model, digest string) (Snapshot, error) {
	if model == "" {
		return Snapshot{}, errors.New("search: model is empty")
	}
	g, err := s.loadGroup(ctx, modelKey{model, digest})
	return Snapshot{g: g}, err
}

func (v Snapshot) Empty() bool { return v.g == nil || v.g.count == 0 }

// Locate returns the first fragment in key order covering this message and topic.
func (v Snapshot) Locate(chat, topic, id int64) (FragmentMeta, bool) {
	if !v.Empty() {
		blocks := v.g.chats
		i := sort.Search(len(blocks), func(i int) bool {
			b := blocks[i]
			return b.id > chat || b.id == chat && b.prefixLast >= id
		})
		for ; i < len(blocks) && blocks[i].id == chat; i++ {
			b := blocks[i]
			if b.rows[0].meta.FirstID > id {
				break
			}
			if b.maxLast < id {
				continue
			}
			for j := range b.rows {
				m := &b.rows[j].meta
				if m.FirstID > id {
					break
				}
				if m.LastID >= id && m.TopicID == topic {
					return *m, true
				}
			}
		}
	}
	return FragmentMeta{}, false
}

// Search returns up to k fragments in score order, breaking ties by key.
func (s *Store) Search(ctx context.Context, query []float32, k int, opts SearchOptions) ([]Hit, error) {
	if opts.Model == "" {
		return nil, errors.New("search: model is empty")
	}
	q, err := normalized(query)
	if err != nil {
		return nil, fmt.Errorf("search: query: %w", err)
	}
	if k <= 0 {
		return nil, nil
	}
	snapshot, err := s.Snapshot(ctx, opts.Model, opts.ModelDigest)
	if err != nil {
		return nil, err
	}
	return snapshot.search(ctx, q, k, opts)
}

// Search scores rows from this generation, restricted to the permitted chats.
func (v Snapshot) Search(ctx context.Context, query []float32, k int, chatID *int64, allow func(int64) bool) ([]Hit, error) {
	q, err := normalized(query)
	if err != nil {
		return nil, fmt.Errorf("search: query: %w", err)
	}
	return v.search(ctx, q, k, SearchOptions{ChatID: chatID, Allow: allow})
}

func (v Snapshot) search(ctx context.Context, q []float32, k int, opts SearchOptions) ([]Hit, error) {
	if k <= 0 || v.Empty() {
		return nil, nil
	}
	if v.g.dim != len(q) {
		return nil, fmt.Errorf("search: %w: query has %d, stored %d", ErrDimension, len(q), v.g.dim)
	}
	return v.g.top(ctx, q, k, opts)
}

type candidate struct {
	score float32
	meta  *FragmentMeta
}

func (g *group) top(ctx context.Context, q []float32, k int, opts SearchOptions) ([]Hit, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	best := make([]candidate, 0, min(k, g.count))
	chats := g.chats
	if opts.ChatID != nil {
		i := g.position(*opts.ChatID)
		if i == len(chats) || chats[i].id != *opts.ChatID {
			return []Hit{}, nil
		}
		end := sort.Search(len(chats), func(j int) bool { return chats[j].id > *opts.ChatID })
		chats = chats[i:end]
	}
	scanned := 0
	allowed := true
	for i, chat := range chats {
		if i > 0 && i%1024 == 0 {
			if err := ctx.Err(); err != nil {
				return nil, err
			}
		}
		if opts.Allow != nil && (i == 0 || chat.id != chats[i-1].id) {
			allowed = opts.Allow(chat.id)
		}
		if !allowed {
			continue
		}
		for j := range chat.rows {
			scanned++
			if scanned%4096 == 0 {
				if err := ctx.Err(); err != nil {
					return nil, err
				}
			}
			r := &chat.rows[j]
			score := dot(q, r.vec)
			// Rows arrive in key order, so a score equal to the current worst
			// belongs behind it and cannot enter a full list.
			if len(best) == k && score <= best[k-1].score {
				continue
			}
			at := len(best)
			if at == k {
				at--
			} else {
				best = append(best, candidate{})
			}
			for at > 0 && best[at-1].score < score {
				best[at] = best[at-1]
				at--
			}
			best[at] = candidate{score: score, meta: &r.meta}
		}
	}
	hits := make([]Hit, len(best))
	for i, c := range best {
		meta := *c.meta
		hits[i] = Hit{Key: meta.Key(), Score: c.score, Meta: meta}
	}
	return hits, nil
}

// dot returns the scalar product of a and b, which must have equal length.
func dot(a, b []float32) float32 {
	n := len(a)
	b = b[:n]
	var s0, s1, s2, s3 float32
	i := 0
	for ; i+4 <= n; i += 4 {
		s0 += a[i] * b[i]
		s1 += a[i+1] * b[i+1]
		s2 += a[i+2] * b[i+2]
		s3 += a[i+3] * b[i+3]
	}
	for ; i < n; i++ {
		s0 += a[i] * b[i]
	}
	return (s0 + s1) + (s2 + s3)
}

type groupLoad struct {
	ready chan struct{}
	err   error
}

// loadGroup shares a load without holding the group lock during database I/O.
func (s *Store) loadGroup(ctx context.Context, key modelKey) (*group, error) {
	for {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		s.mu.Lock()
		if g, ok := s.groups[key]; ok {
			s.lastRead[key] = s.now()
			s.mu.Unlock()
			return g, nil
		}
		if flight := s.loading[key]; flight != nil {
			s.mu.Unlock()
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-flight.ready:
				if flight.err != nil && !errors.Is(flight.err, context.Canceled) && !errors.Is(flight.err, context.DeadlineExceeded) {
					return nil, flight.err
				}
				continue
			}
		}
		if s.loading == nil {
			s.loading = make(map[modelKey]*groupLoad)
		}
		flight := &groupLoad{ready: make(chan struct{})}
		s.loading[key] = flight
		generation := s.generation
		s.mu.Unlock()
		g, err := s.readGroup(ctx, key)
		s.mu.Lock()
		stale := generation != s.generation
		if err == nil && !stale {
			s.groups[key] = g
			s.lastRead[key] = s.now()
		}
		flight.err = err
		delete(s.loading, key)
		close(flight.ready)
		s.mu.Unlock()
		if err != nil {
			return nil, err
		}
		if !stale {
			return g, nil
		}
	}
}

func (s *Store) readGroup(ctx context.Context, key modelKey) (*group, error) {
	g := &group{}
	rows, err := s.read.QueryContext(ctx, `SELECT chat_id, topic_id, first_id, last_id, starts_at, ends_at,
chars, text_hash, model, model_digest, dim, embedded_at, vec
FROM fragments WHERE model = ? AND model_digest = ? ORDER BY chat_id, first_id`, key.model, key.digest)
	if err != nil {
		return nil, fmt.Errorf("load vectors: %w", err)
	}
	defer rows.Close()
	// Keep sequential reads contiguous, while allowing old slabs to be reclaimed.
	var slab []float32
	for rows.Next() {
		var (
			m    FragmentMeta
			blob []byte
		)
		if err := rows.Scan(&m.ChatID, &m.TopicID, &m.FirstID, &m.LastID, &m.StartsAt, &m.EndsAt,
			&m.Chars, &m.TextHash, &m.Model, &m.ModelDigest, &m.Dim, &m.EmbeddedAt, &blob); err != nil {
			return nil, fmt.Errorf("load vectors: %w", err)
		}
		if g.dim == 0 {
			g.dim = m.Dim
		}
		if m.Dim != g.dim || len(blob) != 4*g.dim {
			return nil, fmt.Errorf("load vectors: fragment %d/%d is corrupt: dim %d, blob %d bytes, expected dim %d",
				m.ChatID, m.FirstID, m.Dim, len(blob), g.dim)
		}
		if cap(slab)-len(slab) < g.dim {
			slab = make([]float32, 0, 64*g.dim)
		}
		start := len(slab)
		slab = decodeVec(slab, blob)
		g.appendRow(m, slab[start:len(slab):len(slab)])
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("load vectors: %w", err)
	}
	return g, nil
}
