// Package vectors keeps message-fragment embeddings in their own SQLite file
// (vectors.db) and searches them by exhaustive scan.
//
// The file is derived data: it holds no message text, only the fragment key,
// its interval, a hash of the embedded text and the vector. Deleting the file
// loses nothing that cannot be rebuilt from the message store.
//
// The package is self-contained. It does not import the message store, the
// daemon or the configuration; callers pass what it needs as parameters.
package vectors

import (
	"context"
	"database/sql"
	"encoding/binary"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	_ "modernc.org/sqlite"
)

// SchemaVersion is the newest vectors.db schema this package knows.
const SchemaVersion = 1

// schema holds one script per version: schema[i] upgrades version i to i+1.
// The primary key (chat_id, first_id) also serves lookups by chat_id, so no
// separate chat_id index exists.
var schema = []string{
	`CREATE TABLE fragments (
	chat_id      INTEGER NOT NULL,
	topic_id     INTEGER NOT NULL DEFAULT 0,
	first_id     INTEGER NOT NULL,
	last_id      INTEGER NOT NULL,
	starts_at    INTEGER NOT NULL,
	ends_at      INTEGER NOT NULL,
	chars        INTEGER NOT NULL,
	text_hash    TEXT    NOT NULL,
	model        TEXT    NOT NULL,
	model_digest TEXT    NOT NULL,
	dim          INTEGER NOT NULL,
	vec          BLOB    NOT NULL,
	embedded_at  INTEGER NOT NULL,
	PRIMARY KEY (chat_id, first_id)
);
CREATE INDEX fragments_model ON fragments (model, model_digest);`,
}

var (
	// ErrDimension reports a vector whose length disagrees with the vectors
	// already stored for the same model and digest, or with the query.
	ErrDimension = errors.New("vector dimension mismatch")
	// ErrBadVector reports an empty, zero-norm, NaN or infinite vector.
	ErrBadVector = errors.New("vector cannot be normalized")
)

// Key identifies a fragment: the chat and the id of its first message.
type Key struct {
	ChatID  int64
	FirstID int64
}

// FragmentMeta describes a stored fragment without its vector or text.
type FragmentMeta struct {
	ChatID      int64
	TopicID     int64
	FirstID     int64
	LastID      int64
	StartsAt    int64
	EndsAt      int64
	Chars       int64
	TextHash    string
	Model       string
	ModelDigest string
	Dim         int
	EmbeddedAt  int64
}

// Key returns the fragment key.
func (m FragmentMeta) Key() Key { return Key{ChatID: m.ChatID, FirstID: m.FirstID} }

// Fragment is a fragment to store. Vec is normalized by Put; Dim is taken from
// len(Vec). A zero EmbeddedAt means "now".
type Fragment struct {
	FragmentMeta
	Vec []float32
}

// Stats summarizes the file.
type Stats struct {
	// Rows is the number of stored fragments.
	Rows int64
	// Bytes is the logical database size (page count times page size),
	// which includes pages still held in the write-ahead log.
	Bytes int64
}

// Store is the vectors.db handle. It is safe for concurrent use.
type Store struct {
	path  string
	write *sql.DB
	read  *sql.DB
	now   func() time.Time

	closeOnce sync.Once
	closeErr  error

	// mu guards cached groups, in-flight loads and their generation. Published
	// groups are immutable; database reads and new generations are built outside it.
	mu         sync.RWMutex
	groups     map[modelKey]*group
	lastRead   map[modelKey]time.Time
	mutationMu sync.Mutex
	loading    map[modelKey]*groupLoad
	generation uint64
}

type modelKey struct {
	model  string
	digest string
}

// Open creates or opens the vectors file with permissions 0600 and applies the
// schema. It refuses a file written by a newer version of the program.
func Open(path string) (*Store, error) {
	if path == "" {
		return nil, errors.New("vectors database path is empty")
	}
	file, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|os.O_EXCL, 0600)
	created := err == nil
	if created {
		if err = file.Chmod(0600); err != nil {
			file.Close()
			return nil, fmt.Errorf("set vectors database permissions: %w", err)
		}
		if err = file.Close(); err != nil {
			return nil, fmt.Errorf("close new vectors database: %w", err)
		}
	} else if !errors.Is(err, fs.ErrExist) {
		return nil, fmt.Errorf("create vectors database: %w", err)
	}
	if !created {
		version, err := versionAt(path)
		if err != nil {
			return nil, fmt.Errorf("inspect vectors database version: %w", err)
		}
		if version > SchemaVersion {
			return nil, fmt.Errorf("vectors database is newer than this program: version %d", version)
		}
		if err := os.Chmod(path, 0600); err != nil {
			return nil, fmt.Errorf("set vectors database permissions: %w", err)
		}
	}

	write, err := sql.Open("sqlite", dsn(path, "rw"))
	if err != nil {
		return nil, fmt.Errorf("open vectors write pool: %w", err)
	}
	write.SetMaxOpenConns(1)
	if err := write.Ping(); err != nil {
		write.Close()
		return nil, fmt.Errorf("connect vectors write pool: %w", err)
	}
	var mode string
	if err := write.QueryRow(`PRAGMA journal_mode=WAL`).Scan(&mode); err != nil {
		write.Close()
		return nil, fmt.Errorf("enable WAL: %w", err)
	}
	if mode != "wal" {
		write.Close()
		return nil, fmt.Errorf("enable WAL: got %q", mode)
	}
	if err := applySchema(write); err != nil {
		write.Close()
		return nil, err
	}
	if _, err := write.Exec(`PRAGMA optimize=0x10002`); err != nil {
		write.Close()
		return nil, fmt.Errorf("optimize vectors: %w", err)
	}

	read, err := sql.Open("sqlite", dsn(path, "ro"))
	if err != nil {
		write.Close()
		return nil, fmt.Errorf("open vectors read pool: %w", err)
	}
	read.SetMaxOpenConns(4)
	if err := read.Ping(); err != nil {
		read.Close()
		write.Close()
		return nil, fmt.Errorf("connect vectors read pool: %w", err)
	}
	return &Store{path: path, write: write, read: read, now: time.Now, groups: map[modelKey]*group{}, lastRead: make(map[modelKey]time.Time)}, nil
}

// Optimize refreshes SQLite planner statistics when needed.
func (s *Store) Optimize(ctx context.Context) error {
	if _, err := s.write.ExecContext(ctx, `PRAGMA optimize`); err != nil {
		return fmt.Errorf("optimize vectors: %w", err)
	}
	return nil
}

// CheckpointWAL checkpoints available frames and returns the WAL file size.
func (s *Store) CheckpointWAL(ctx context.Context) (int64, error) {
	var busy, frames, checkpointed int
	if err := s.write.QueryRowContext(ctx, `PRAGMA wal_checkpoint(PASSIVE)`).Scan(&busy, &frames, &checkpointed); err != nil {
		return 0, fmt.Errorf("checkpoint vectors WAL: %w", err)
	}
	info, err := os.Stat(s.path + "-wal")
	if errors.Is(err, os.ErrNotExist) {
		return 0, nil
	}
	if err != nil {
		return 0, fmt.Errorf("inspect vectors WAL: %w", err)
	}
	return info.Size(), nil
}

func dsn(path, mode string) string {
	query := url.Values{"mode": {mode}}
	query.Add("_pragma", "busy_timeout(5000)")
	query.Add("_pragma", "synchronous(NORMAL)")
	return (&url.URL{Scheme: "file", Path: filepath.ToSlash(path), RawQuery: query.Encode()}).String()
}

func versionAt(path string) (int, error) {
	db, err := sql.Open("sqlite", dsn(path, "ro"))
	if err != nil {
		return 0, err
	}
	defer db.Close()
	var version int
	err = db.QueryRow(`PRAGMA user_version`).Scan(&version)
	return version, err
}

func applySchema(db *sql.DB) error {
	var current int
	if err := db.QueryRow(`PRAGMA user_version`).Scan(&current); err != nil {
		return fmt.Errorf("read vectors database version: %w", err)
	}
	for version := current + 1; version <= len(schema); version++ {
		tx, err := db.Begin()
		if err != nil {
			return fmt.Errorf("begin vectors schema %d: %w", version, err)
		}
		if _, err := tx.Exec(schema[version-1]); err != nil {
			tx.Rollback()
			return fmt.Errorf("apply vectors schema %d: %w", version, err)
		}
		if _, err := tx.Exec(fmt.Sprintf("PRAGMA user_version=%d", version)); err != nil {
			tx.Rollback()
			return fmt.Errorf("set vectors schema version %d: %w", version, err)
		}
		if err := tx.Commit(); err != nil {
			return fmt.Errorf("commit vectors schema %d: %w", version, err)
		}
	}
	return nil
}

// Path returns the file path supplied to Open.
func (s *Store) Path() string { return s.path }

// Version returns the applied schema version.
func (s *Store) Version() (int, error) {
	var version int
	err := s.read.QueryRow(`PRAGMA user_version`).Scan(&version)
	return version, err
}

// Close releases both connection pools. Repeated calls return the same result.
func (s *Store) Close() error {
	s.closeOnce.Do(func() {
		s.mu.Lock()
		s.groups = map[modelKey]*group{}
		clear(s.lastRead)
		s.mu.Unlock()
		s.closeErr = errors.Join(s.read.Close(), s.write.Close())
	})
	return s.closeErr
}

// ReleaseIdle drops the store's references only. In-flight searches retain
// their immutable snapshot, and a subsequent query reloads it from SQLite.
// Index writes do not count as reads.
func (s *Store) ReleaseIdle(idle time.Duration) {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.now()
	for k, at := range s.lastRead {
		if now.Sub(at) >= idle {
			delete(s.groups, k)
			delete(s.lastRead, k)
		}
	}
}

// invalidate drops every loaded group; the next search reloads what it needs.
func (s *Store) invalidate() {
	s.mu.Lock()
	s.groups = map[modelKey]*group{}
	clear(s.lastRead)
	s.generation++
	s.mu.Unlock()
}

type prepared struct {
	meta FragmentMeta
	blob []byte
}

// Put stores fragments in one transaction, replacing rows with the same key.
// Vectors are normalized to unit L2 length on a copy; the caller's slices are
// not modified. A vector whose length differs from the vectors already stored
// for its model and digest is rejected and nothing is written.
func (s *Store) Put(ctx context.Context, frags []Fragment) error {
	if len(frags) == 0 {
		return nil
	}
	nowUnix := s.now().Unix()
	rows := make([]prepared, len(frags))
	batchDim := map[modelKey]int{}
	for i, f := range frags {
		if f.Model == "" {
			return fmt.Errorf("fragment %d/%d: model is empty", f.ChatID, f.FirstID)
		}
		unit, err := normalized(f.Vec)
		if err != nil {
			return fmt.Errorf("fragment %d/%d: %w", f.ChatID, f.FirstID, err)
		}
		key := modelKey{f.Model, f.ModelDigest}
		if dim, ok := batchDim[key]; ok && dim != len(unit) {
			return fmt.Errorf("fragment %d/%d: %w: %d, batch has %d", f.ChatID, f.FirstID, ErrDimension, len(unit), dim)
		}
		batchDim[key] = len(unit)
		meta := f.FragmentMeta
		meta.Dim = len(unit)
		if meta.EmbeddedAt == 0 {
			meta.EmbeddedAt = nowUnix
		}
		rows[i] = prepared{meta: meta, blob: encodeVec(unit)}
	}

	s.mutationMu.Lock()
	defer s.mutationMu.Unlock()
	tx, err := s.write.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin put: %w", err)
	}
	defer tx.Rollback()
	for key, dim := range batchDim {
		var stored int
		err := tx.QueryRowContext(ctx,
			`SELECT dim FROM fragments WHERE model = ? AND model_digest = ? LIMIT 1`, key.model, key.digest).Scan(&stored)
		switch {
		case errors.Is(err, sql.ErrNoRows):
		case err != nil:
			return fmt.Errorf("check stored dimension: %w", err)
		case stored != dim:
			return fmt.Errorf("model %q: %w: %d, stored %d", key.model, ErrDimension, dim, stored)
		}
	}
	stmt, err := tx.PrepareContext(ctx, `INSERT INTO fragments
(chat_id, topic_id, first_id, last_id, starts_at, ends_at, chars, text_hash, model, model_digest, dim, vec, embedded_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (chat_id, first_id) DO UPDATE SET
	topic_id = excluded.topic_id, last_id = excluded.last_id, starts_at = excluded.starts_at,
	ends_at = excluded.ends_at, chars = excluded.chars, text_hash = excluded.text_hash,
	model = excluded.model, model_digest = excluded.model_digest, dim = excluded.dim,
	vec = excluded.vec, embedded_at = excluded.embedded_at`)
	if err != nil {
		return fmt.Errorf("prepare put: %w", err)
	}
	defer stmt.Close()
	for _, r := range rows {
		m := r.meta
		if _, err := stmt.ExecContext(ctx, m.ChatID, m.TopicID, m.FirstID, m.LastID, m.StartsAt, m.EndsAt,
			m.Chars, m.TextHash, m.Model, m.ModelDigest, m.Dim, r.blob, m.EmbeddedAt); err != nil {
			return fmt.Errorf("put fragment %d/%d: %w", m.ChatID, m.FirstID, err)
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit put: %w", err)
	}
	s.updateGroups(rows, nil, nil)
	return nil
}

// UpdateMetadata keeps the original embedding and timestamp for identical text.
// Match the old hash and model so a concurrent replacement cannot be relabelled.
func (s *Store) UpdateMetadata(ctx context.Context, updates []FragmentMeta) error {
	if len(updates) == 0 {
		return nil
	}
	s.mutationMu.Lock()
	defer s.mutationMu.Unlock()
	tx, err := s.write.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	rows := make([]prepared, len(updates))
	for i, m := range updates {
		rows[i].meta = m
		err := tx.QueryRowContext(ctx, `UPDATE fragments SET topic_id=?,last_id=?,starts_at=?,ends_at=?,chars=?
 WHERE chat_id=? AND first_id=? AND model=? AND model_digest=? AND text_hash=?
 RETURNING vec,dim,embedded_at`, m.TopicID, m.LastID, m.StartsAt, m.EndsAt, m.Chars, m.ChatID, m.FirstID, m.Model, m.ModelDigest, m.TextHash).Scan(&rows[i].blob, &rows[i].meta.Dim, &rows[i].meta.EmbeddedAt)
		if err != nil {
			return fmt.Errorf("update fragment %d/%d: %w", m.ChatID, m.FirstID, err)
		}
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	s.updateGroups(rows, nil, nil)
	return nil
}

// Delete removes one fragment. A missing fragment is not an error.
func (s *Store) Delete(ctx context.Context, chatID, firstID int64) error {
	s.mutationMu.Lock()
	defer s.mutationMu.Unlock()
	res, err := s.write.ExecContext(ctx, `DELETE FROM fragments WHERE chat_id = ? AND first_id = ?`, chatID, firstID)
	if err != nil {
		return fmt.Errorf("delete fragment: %w", err)
	}
	if n, err := res.RowsAffected(); err != nil || n > 0 {
		s.updateGroups(nil, map[Key]struct{}{{ChatID: chatID, FirstID: firstID}: {}}, nil)
	}
	return nil
}

// DeleteKeys removes the given fragment keys in one transaction.
func (s *Store) DeleteKeys(ctx context.Context, keys []Key) error {
	if len(keys) == 0 {
		return nil
	}
	s.mutationMu.Lock()
	defer s.mutationMu.Unlock()
	tx, err := s.write.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin delete keys: %w", err)
	}
	defer tx.Rollback()
	var removed int64
	for start := 0; start < len(keys); start += 500 {
		chunk := keys[start:min(start+500, len(keys))]
		args := make([]any, 0, len(chunk)*2)
		for _, key := range chunk {
			args = append(args, key.ChatID, key.FirstID)
		}
		query := `DELETE FROM fragments WHERE (chat_id, first_id) IN (` + strings.TrimSuffix(strings.Repeat("(?,?),", len(chunk)), ",") + `)`
		result, err := tx.ExecContext(ctx, query, args...)
		if err != nil {
			return fmt.Errorf("delete keys: %w", err)
		}
		n, err := result.RowsAffected()
		if err != nil {
			return fmt.Errorf("count deleted keys: %w", err)
		}
		removed += n
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit delete keys: %w", err)
	}
	if removed != 0 {
		deleted := make(map[Key]struct{}, len(keys))
		for _, key := range keys {
			deleted[key] = struct{}{}
		}
		s.updateGroups(nil, deleted, nil)
	}
	return nil
}

// DeleteChats removes every fragment of the given chats in one transaction.
func (s *Store) DeleteChats(ctx context.Context, chatIDs []int64) error {
	if len(chatIDs) == 0 {
		return nil
	}
	s.mutationMu.Lock()
	defer s.mutationMu.Unlock()
	tx, err := s.write.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin delete chats: %w", err)
	}
	defer tx.Rollback()
	stmt, err := tx.PrepareContext(ctx, `DELETE FROM fragments WHERE chat_id = ?`)
	if err != nil {
		return fmt.Errorf("prepare delete chats: %w", err)
	}
	defer stmt.Close()
	var removed int64
	for _, id := range chatIDs {
		res, err := stmt.ExecContext(ctx, id)
		if err != nil {
			return fmt.Errorf("delete chat %d: %w", id, err)
		}
		n, _ := res.RowsAffected()
		removed += n
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit delete chats: %w", err)
	}
	if removed > 0 {
		chats := make(map[int64]struct{}, len(chatIDs))
		for _, id := range chatIDs {
			chats[id] = struct{}{}
		}
		s.updateGroups(nil, nil, chats)
	}
	return nil
}

// updateGroups publishes immutable generations for cached models after a commit.
func (s *Store) updateGroups(rows []prepared, deleted map[Key]struct{}, chats map[int64]struct{}) {
	s.mu.Lock()
	s.generation++
	snapshot := make(map[modelKey]*group, len(s.groups))
	for k, g := range s.groups {
		snapshot[k] = g
	}
	s.mu.Unlock()
	if len(snapshot) == 0 {
		return
	}
	changes := make(map[Key]prepared, len(rows))
	for _, r := range rows {
		changes[r.meta.Key()] = r
	}
	for key, old := range snapshot {
		next := old.apply(key, changes, deleted, chats)
		if next == nil {
			continue
		}
		s.mu.Lock()
		if s.groups[key] == old {
			s.groups[key] = next
		}
		s.mu.Unlock()
	}
}

// apply copies only blocks touched by this transaction. Readers may still
// own any prior generation, so even the block containing a single edit is new.
func (g *group) apply(model modelKey, changes map[Key]prepared, deleted map[Key]struct{}, drop map[int64]struct{}) *group {
	byBlock := make(map[int][]Key)
	added := make(map[int64][]vectorRow)
	route := func(k Key) {
		i := sort.Search(len(g.chats), func(i int) bool {
			b := g.chats[i]
			return b.id > k.ChatID || b.id == k.ChatID && b.rows[len(b.rows)-1].meta.FirstID >= k.FirstID
		})
		if i == len(g.chats) || g.chats[i].id != k.ChatID {
			if i == 0 || g.chats[i-1].id != k.ChatID {
				if r, ok := changes[k]; ok && r.meta.Model == model.model && r.meta.ModelDigest == model.digest {
					added[k.ChatID] = append(added[k.ChatID], vectorRow{r.meta, decodeVec(nil, r.blob)})
				}
				return
			}
			i--
		}
		byBlock[i] = append(byBlock[i], k)
	}
	for k := range changes {
		route(k)
	}
	for k := range deleted {
		route(k)
	}
	if len(byBlock) == 0 && len(added) == 0 && len(drop) == 0 {
		return nil
	}
	next := &group{chats: make([]chatBlock, 0, len(g.chats)+len(added))}
	changed := false
	for i, b := range g.chats {
		if _, ok := drop[b.id]; ok {
			changed = true
			continue
		}
		keys := byBlock[i]
		if len(keys) == 0 {
			next.chats = append(next.chats, b)
			continue
		}
		rows := make([]vectorRow, 0, len(b.rows)+len(keys))
		for _, r := range b.rows {
			k := r.meta.Key()
			_, replace := changes[k]
			_, remove := deleted[k]
			if replace || remove {
				changed = true
				continue
			}
			rows = append(rows, r)
		}
		for _, k := range keys {
			if r, ok := changes[k]; ok && r.meta.Model == model.model && r.meta.ModelDigest == model.digest {
				rows = append(rows, vectorRow{r.meta, decodeVec(nil, r.blob)})
				changed = true
			}
		}
		next.addBlocks(b.id, rows)
	}
	if !changed && len(added) == 0 {
		return nil
	}
	for id, rows := range added {
		next.addBlocks(id, rows)
	}
	if len(added) > 0 {
		sort.SliceStable(next.chats, func(i, j int) bool { return next.chats[i].id < next.chats[j].id })
	}
	for i := range next.chats {
		b := &next.chats[i]
		b.prefixLast = b.maxLast
		if i > 0 && next.chats[i-1].id == b.id {
			b.prefixLast = max(b.prefixLast, next.chats[i-1].prefixLast)
		}
		next.count += len(b.rows)
		next.dim = len(b.rows[0].vec)
	}
	return next
}

func (g *group) addBlocks(id int64, rows []vectorRow) {
	sort.Slice(rows, func(i, j int) bool { return rows[i].meta.FirstID < rows[j].meta.FirstID })
	split := cap(rows) > blockRows*2
	for len(rows) > 0 {
		n := min(len(rows), blockRows)
		part := rows[:n:n]
		// A surviving block must not retain an entire large insertion batch.
		if split {
			part = append([]vectorRow(nil), part...)
		}
		b := chatBlock{id: id, rows: part}
		for i := range b.rows {
			b.maxLast = max(b.maxLast, b.rows[i].meta.LastID)
		}
		g.chats = append(g.chats, b)
		rows = rows[n:]
	}
}

// HasFragments avoids counting the entire file before a semantic query.
func (s *Store) HasFragments(ctx context.Context) (bool, error) {
	var present bool
	err := s.read.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM fragments)`).Scan(&present)
	return present, err
}

// List returns the metadata of every fragment, without vectors, ordered by
// (chat_id, first_id). The indexer uses it to reconcile with the message store.
func (s *Store) List(ctx context.Context) ([]FragmentMeta, error) {
	return s.list(ctx, "", nil)
}

// ChatIDs returns the chats with stored fragments, in ascending order.
func (s *Store) ChatIDs(ctx context.Context) ([]int64, error) {
	rows, err := s.read.QueryContext(ctx, `SELECT DISTINCT chat_id FROM fragments ORDER BY chat_id`)
	if err != nil {
		return nil, fmt.Errorf("list fragment chats: %w", err)
	}
	defer rows.Close()
	var ids []int64
	for rows.Next() {
		var id int64
		if err := rows.Scan(&id); err != nil {
			return nil, fmt.Errorf("scan fragment chat: %w", err)
		}
		ids = append(ids, id)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("list fragment chats: %w", err)
	}
	return ids, nil
}

// ListChat returns the metadata of one chat, ordered by fragment key.
func (s *Store) ListChat(ctx context.Context, chatID int64) ([]FragmentMeta, error) {
	return s.list(ctx, " WHERE chat_id = ?", []any{chatID})
}

// ListKey reads at most one fragment for an incremental index pass.
func (s *Store) ListKey(ctx context.Context, key Key) ([]FragmentMeta, error) {
	return s.list(ctx, " WHERE chat_id=? AND first_id=?", []any{key.ChatID, key.FirstID})
}

func (s *Store) list(ctx context.Context, where string, args []any) ([]FragmentMeta, error) {
	rows, err := s.read.QueryContext(ctx, `SELECT chat_id, topic_id, first_id, last_id, starts_at, ends_at,
chars, text_hash, model, model_digest, dim, embedded_at FROM fragments`+where+` ORDER BY chat_id, first_id`, args...)
	if err != nil {
		return nil, fmt.Errorf("list fragments: %w", err)
	}
	defer rows.Close()
	var out []FragmentMeta
	for rows.Next() {
		var m FragmentMeta
		if err := rows.Scan(&m.ChatID, &m.TopicID, &m.FirstID, &m.LastID, &m.StartsAt, &m.EndsAt,
			&m.Chars, &m.TextHash, &m.Model, &m.ModelDigest, &m.Dim, &m.EmbeddedAt); err != nil {
			return nil, fmt.Errorf("scan fragment: %w", err)
		}
		out = append(out, m)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("list fragments: %w", err)
	}
	return out, nil
}

// Count returns the number of fragments embedded by the given model and digest.
func (s *Store) Count(ctx context.Context, model, digest string) (int64, error) {
	var n int64
	err := s.read.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM fragments WHERE model = ? AND model_digest = ?`, model, digest).Scan(&n)
	if err != nil {
		return 0, fmt.Errorf("count fragments: %w", err)
	}
	return n, nil
}

// Stats returns the row count and the logical file size.
func (s *Store) Stats(ctx context.Context) (Stats, error) {
	var st Stats
	if err := s.read.QueryRowContext(ctx, `SELECT COUNT(*) FROM fragments`).Scan(&st.Rows); err != nil {
		return Stats{}, fmt.Errorf("count fragments: %w", err)
	}
	var pages, size int64
	if err := s.read.QueryRowContext(ctx, `PRAGMA page_count`).Scan(&pages); err != nil {
		return Stats{}, fmt.Errorf("read page count: %w", err)
	}
	if err := s.read.QueryRowContext(ctx, `PRAGMA page_size`).Scan(&size); err != nil {
		return Stats{}, fmt.Errorf("read page size: %w", err)
	}
	st.Bytes = pages * size
	return st, nil
}

// normalized returns a unit-length copy of v.
func normalized(v []float32) ([]float32, error) {
	if len(v) == 0 {
		return nil, fmt.Errorf("%w: empty", ErrBadVector)
	}
	var sum float64
	for _, x := range v {
		f := float64(x)
		if math.IsNaN(f) || math.IsInf(f, 0) {
			return nil, fmt.Errorf("%w: not finite", ErrBadVector)
		}
		sum += f * f
	}
	norm := math.Sqrt(sum)
	if norm == 0 || math.IsInf(norm, 0) {
		return nil, fmt.Errorf("%w: zero norm", ErrBadVector)
	}
	out := make([]float32, len(v))
	for i, x := range v {
		out[i] = float32(float64(x) / norm)
	}
	return out, nil
}

func encodeVec(v []float32) []byte {
	b := make([]byte, 4*len(v))
	for i, x := range v {
		binary.LittleEndian.PutUint32(b[4*i:], math.Float32bits(x))
	}
	return b
}

// decodeVec appends the floats in b to dst.
func decodeVec(dst []float32, b []byte) []float32 {
	for i := 0; i+4 <= len(b); i += 4 {
		dst = append(dst, math.Float32frombits(binary.LittleEndian.Uint32(b[i:])))
	}
	return dst
}
