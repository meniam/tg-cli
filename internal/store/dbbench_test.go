//go:build dbbench

package store

// TestDBBench applies the proposed index migrations to a disposable database.
// TG_CLI_DB_COPY must name a writable copy, never the source database.
import (
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const benchOverviewColumns = `s.chat_id,s.type,s.title,s.username,s.created_at,s.muted,s.mute_until,s.archived,s.pinned,s.unread,s.unread_mentions,s.unread_mark,s.state_synced_at,
(SELECT count(*) FROM messages m INDEXED BY messages_chat_out_idx WHERE m.chat_id=s.chat_id AND m.deleted_at IS NULL),
(SELECT coalesce(sum(m.out),0) FROM messages m INDEXED BY messages_chat_out_idx WHERE m.chat_id=s.chat_id AND m.deleted_at IS NULL),
s.first_message_id,s.first_message_date,s.first_message_text,s.last_message_id,s.last_message_date,s.last_message_text,s.history_complete,s.history_first_message_date,s.history_gap_from,s.history_gap_to`

func TestDBBench(t *testing.T) {
	path := os.Getenv("TG_CLI_DB_COPY")
	if path == "" {
		t.Skip("TG_CLI_DB_COPY is not set")
	}
	db, err := sql.Open("sqlite", dsn(path, "rw"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	db.SetMaxOpenConns(1)
	var version, pages int
	if err := db.QueryRow(`PRAGMA user_version`).Scan(&version); err != nil {
		t.Fatal(err)
	}
	if version != 17 {
		t.Fatalf("expected a disposable version 17 copy, got %d", version)
	}
	if _, err := db.Exec(`PRAGMA wal_autocheckpoint=0`); err != nil {
		t.Fatal(err)
	}
	if err := db.QueryRow(`PRAGMA page_count`).Scan(&pages); err != nil {
		t.Fatal(err)
	}
	t.Logf("page_count before: %d", pages)
	targets := selectBenchTargets(t, db)
	benchQueryPlans(t, db, "before", targets)
	benchVectors(t, filepath.Join(filepath.Dir(path), "vectors-fresh.db"))
	var batches [][]string
	for _, name := range []string{"0018_messages_indexes.sql", "0019_lookup_indexes_and_stem_triggers.sql"} {
		body, err := migrationFiles.ReadFile("migrations/" + name)
		if err != nil {
			t.Fatal(err)
		}
		batches = append(batches, benchStatements(t, string(body)))
	}
	started := time.Now()
	for i, batch := range batches {
		tx, err := db.Begin()
		if err != nil {
			t.Fatal(err)
		}
		for n, stmt := range batch {
			start := time.Now()
			if _, err := tx.Exec(stmt); err != nil {
				tx.Rollback()
				t.Fatalf("migration %d statement %d: %v", 18+i, n+1, err)
			}
			t.Logf("migration %d statement %d: %s", 18+i, n+1, time.Since(start))
		}
		if _, err := tx.Exec(fmt.Sprintf("PRAGMA user_version=%d", 18+i)); err != nil {
			tx.Rollback()
			t.Fatal(err)
		}
		if err := tx.Commit(); err != nil {
			t.Fatal(err)
		}
	}
	t.Logf("migrations total: %s", time.Since(started))
	if info, err := os.Stat(path + "-wal"); err == nil {
		t.Logf("WAL bytes before checkpoint: %d", info.Size())
	} else {
		t.Fatal(err)
	}
	if err := db.QueryRow(`PRAGMA page_count`).Scan(&pages); err != nil {
		t.Fatal(err)
	}
	t.Logf("page_count after: %d", pages)
	for _, name := range []string{"messages_sender_unmarked_idx", "messages_chat_date_id_idx", "messages_voice_candidates_idx", "chats_username_lower_idx", "people_username_lower_idx", "voice_queue_enqueued_idx"} {
		var size int64
		if err := db.QueryRow(`SELECT coalesce(sum(pgsize), 0) FROM dbstat WHERE name=?`, name).Scan(&size); err != nil {
			t.Fatalf("index size %s: %v", name, err)
		}
		t.Logf("index %s bytes: %d", name, size)
	}
	start := time.Now()
	if _, err := db.Exec(`ANALYZE`); err != nil {
		t.Fatal(err)
	}
	t.Logf("ANALYZE: %s; total: %s", time.Since(start), time.Since(started))
	benchQueryPlans(t, db, "after", targets)
	benchEquivalence(t, db, targets)
	var integrity string
	if err := db.QueryRow(`PRAGMA integrity_check`).Scan(&integrity); err != nil {
		t.Fatal(err)
	}
	if integrity != "ok" {
		t.Fatalf("integrity_check: %s", integrity)
	}
	if err := db.QueryRow(`PRAGMA user_version`).Scan(&version); err != nil || version != 19 {
		t.Fatalf("user_version=%d: %v", version, err)
	}
	t.Logf("integrity_check=%s user_version=%d", integrity, version)
}

type benchTargets struct {
	chatID, forumID int64
	count, keep     int
}

func selectBenchTargets(t *testing.T, db *sql.DB) benchTargets {
	t.Helper()
	var targets benchTargets
	err := db.QueryRow(`SELECT chat_id,count(*) FROM messages GROUP BY chat_id ORDER BY count(*) DESC,chat_id LIMIT 1`).Scan(&targets.chatID, &targets.count)
	if err != nil && err != sql.ErrNoRows {
		t.Fatal(err)
	}
	err = db.QueryRow(`SELECT chat_id FROM messages WHERE topic_id>0 GROUP BY chat_id ORDER BY count(DISTINCT topic_id) DESC,chat_id LIMIT 1`).Scan(&targets.forumID)
	if err != nil && err != sql.ErrNoRows {
		t.Fatal(err)
	}
	if targets.count > 0 {
		targets.keep = max(1, targets.count*95/100)
	}
	return targets
}

func (targets benchTargets) expand(query string) string {
	return strings.NewReplacer(
		"{{chat}}", fmt.Sprint(targets.chatID),
		"{{forum}}", fmt.Sprint(targets.forumID),
		"{{keep}}", fmt.Sprint(targets.keep),
		"{{old_offset}}", fmt.Sprint(max(0, targets.keep-1)),
		"{{new_offset}}", fmt.Sprint(targets.count-targets.keep),
	).Replace(query)
}

func benchStatements(t *testing.T, body string) []string {
	t.Helper()
	var statements []string
	var current strings.Builder
	trigger := false
	for _, line := range strings.Split(body, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, "--") || trimmed == "" {
			continue
		}
		if strings.HasPrefix(trimmed, "CREATE TRIGGER ") {
			trigger = true
		}
		current.WriteString(line)
		current.WriteByte('\n')
		if (!trigger && strings.HasSuffix(trimmed, ";")) || (trigger && trimmed == "END;") {
			statements = append(statements, current.String())
			current.Reset()
			trigger = false
		}
	}
	if strings.TrimSpace(current.String()) != "" {
		t.Fatal("incomplete benchmark migration statement")
	}
	return statements
}

func benchQueryPlans(t *testing.T, db *sql.DB, phase string, targets benchTargets) {
	t.Helper()
	queries := []struct{ name, sql string }{
		{"bounds", `SELECT count(*),min(date) FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL`},
		{"bounds-count", `SELECT count(*) FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL`},
		{"bounds-oldest", `SELECT date FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL ORDER BY date,id LIMIT 1`},
		{"sender", `UPDATE messages SET sender_deleted=1 WHERE sender_id IN (1) AND sender_deleted=0`},
		{"overview-50", `SELECT * FROM chats_state ORDER BY last_message_date DESC,chat_id LIMIT 50`},
		{"overview-500", `SELECT * FROM chats_state ORDER BY last_message_date DESC,chat_id LIMIT 500`},
		{"trim", `SELECT date,id FROM messages WHERE chat_id={{chat}} ORDER BY date DESC,id DESC LIMIT 1 OFFSET {{old_offset}}`},
		{"topics", `SELECT m.topic_id,COALESCE((SELECT json_extract(n.raw,'$.action.title') FROM messages n WHERE n.chat_id=m.chat_id AND n.deleted_at IS NULL AND (n.topic_id=m.topic_id OR n.id=m.topic_id) AND json_extract(n.raw,'$.action._') IN ('messageActionTopicEdit','messageActionTopicCreate') AND json_type(n.raw,'$.action.title')='text' ORDER BY n.id DESC LIMIT 1),'') FROM messages m WHERE m.chat_id={{forum}} AND m.deleted_at IS NULL AND m.topic_id>0 GROUP BY m.topic_id ORDER BY max(m.id) DESC LIMIT 100`},
		{"voice-candidates", `SELECT m.chat_id,m.id,m.media_type FROM messages m LEFT JOIN transcriptions t ON t.chat_id=m.chat_id AND t.message_id=m.id LEFT JOIN voice_queue v ON v.chat_id=m.chat_id AND v.message_id=m.id WHERE m.media_type IN ('voice','video_note') AND m.deleted_at IS NULL AND m.out=0 AND (t.chat_id IS NULL OR t.pending=1) AND v.chat_id IS NULL ORDER BY m.chat_id,m.id LIMIT 500`},
		{"voice-candidates-after", `SELECT m.chat_id,m.id,m.media_type FROM messages m LEFT JOIN transcriptions t ON t.chat_id=m.chat_id AND t.message_id=m.id LEFT JOIN voice_queue v ON v.chat_id=m.chat_id AND v.message_id=m.id WHERE m.media_type IN ('voice','video_note') AND m.deleted_at IS NULL AND m.out=0 AND (t.chat_id IS NULL OR t.pending=1) AND v.chat_id IS NULL AND (m.chat_id>0 OR (m.chat_id=0 AND m.id>0)) ORDER BY m.chat_id,m.id LIMIT 500`},
		{"voice-private", `SELECT m.chat_id,m.id,m.media_type FROM messages m JOIN chats c ON c.id=m.chat_id AND c.type='user' LEFT JOIN transcriptions t ON t.chat_id=m.chat_id AND t.message_id=m.id LEFT JOIN voice_queue v ON v.chat_id=m.chat_id AND v.message_id=m.id WHERE m.media_type IN ('voice','video_note') AND m.deleted_at IS NULL AND m.out=0 AND (t.chat_id IS NULL OR t.pending=1) AND v.chat_id IS NULL ORDER BY m.chat_id,m.id LIMIT 500`},
		{"voice-list", `SELECT q.rowid FROM voice_queue q LEFT JOIN chats c ON c.id=q.chat_id WHERE 1=1 ORDER BY q.enqueued_at DESC,q.rowid DESC LIMIT 51`},
		{"voice-list-state", `SELECT q.rowid FROM voice_queue q LEFT JOIN chats c ON c.id=q.chat_id WHERE q.state='done' ORDER BY q.enqueued_at DESC,q.rowid DESC LIMIT 51`},
		{"chat-username", `SELECT id FROM chats WHERE lower(username)=lower('sample') ORDER BY id LIMIT 1`},
		{"person-username", `SELECT id FROM people WHERE lower(username)=lower('sample') ORDER BY id LIMIT 1`},
		{"fragments", `SELECT id,date FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL AND search_text<>'' ORDER BY date,id LIMIT 500`},
	}
	if phase == "after" {
		for i := range queries {
			q := &queries[i]
			switch q.name {
			case "voice-candidates", "voice-candidates-after", "voice-private":
				q.sql = strings.Replace(q.sql, `m.media_type IN ('voice','video_note')`, `m.media_type IN ('voice','video_note','video') AND m.media_type IN ('voice','video_note')`, 1)
				q.sql = strings.Replace(q.sql, `(m.chat_id>0 OR (m.chat_id=0 AND m.id>0))`, `(m.chat_id,m.id)>(0,0)`, 1)
			case "overview-50", "overview-500":
				limit := 50
				if q.name == "overview-500" {
					limit = 500
				}
				q.sql = fmt.Sprintf(`WITH page AS MATERIALIZED (SELECT c.id chat_id,(SELECT m.date FROM messages m WHERE m.chat_id=c.id AND m.deleted_at IS NULL ORDER BY m.date DESC,m.id DESC LIMIT 1) last_date FROM chats c ORDER BY last_date DESC,c.id LIMIT %d) SELECT `+benchOverviewColumns+` FROM page JOIN chats_state s ON s.chat_id=page.chat_id ORDER BY page.last_date DESC,page.chat_id`, limit)
			case "bounds-count":
				q.sql = `SELECT count(*) FROM messages INDEXED BY messages_chat_out_idx WHERE chat_id={{chat}} AND deleted_at IS NULL`
			case "trim":
				q.sql = `SELECT date,id FROM messages WHERE chat_id={{chat}} ORDER BY date,id LIMIT 1 OFFSET (SELECT count(*)-{{keep}} FROM messages WHERE chat_id={{chat}})`
			case "topics":
				q.sql = `WITH topics AS MATERIALIZED (SELECT topic_id,max(id) last_id FROM messages WHERE chat_id={{forum}} AND deleted_at IS NULL AND topic_id>0 GROUP BY topic_id), actions AS MATERIALIZED (SELECT topic_id,id,json_extract(raw,'$.action.title') title FROM messages WHERE chat_id={{forum}} AND deleted_at IS NULL AND json_extract(raw,'$.action._') IN ('messageActionTopicEdit','messageActionTopicCreate') AND json_type(raw,'$.action.title')='text'), targets AS (SELECT topic_id target,id,title FROM actions WHERE topic_id>0 UNION ALL SELECT id target,id,title FROM actions), ranked AS (SELECT target,title,row_number() OVER (PARTITION BY target ORDER BY id DESC) rn FROM targets) SELECT t.topic_id,coalesce(r.title,'') FROM topics t LEFT JOIN ranked r ON r.target=t.topic_id AND r.rn=1 ORDER BY t.last_id DESC LIMIT 100`
			case "voice-list", "voice-list-state":
				q.sql = strings.Replace(q.sql, ` ORDER BY`, ` AND (q.enqueued_at,q.rowid)<(2000000000,1000000) ORDER BY`, 1)
			case "fragments":
				q.sql = `SELECT m.id,m.date,m.text,coalesce(t.text,'') FROM messages m` + transcriptJoin + ` WHERE m.chat_id={{chat}} AND m.deleted_at IS NULL AND m.service IS NULL AND (m.text<>'' OR t.text IS NOT NULL) ORDER BY m.date,m.id LIMIT 500`
			}
		}
	}
	for _, query := range queries {
		query.sql = targets.expand(query.sql)
		rows, err := db.Query(`EXPLAIN QUERY PLAN ` + query.sql)
		if err != nil {
			t.Fatalf("%s %s: %v", phase, query.name, err)
		}
		for rows.Next() {
			var id, parent, unused int
			var detail string
			if err := rows.Scan(&id, &parent, &unused, &detail); err != nil {
				rows.Close()
				t.Fatal(err)
			}
			t.Logf("%s %s: %s", phase, query.name, detail)
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			t.Fatal(err)
		}
		if err := rows.Close(); err != nil {
			t.Fatal(err)
		}
		if strings.HasPrefix(query.sql, "UPDATE ") {
			continue
		}
		start := time.Now()
		rows, err = db.Query(query.sql)
		if err != nil {
			t.Fatalf("%s %s: %v", phase, query.name, err)
		}
		count := 0
		for rows.Next() {
			count++
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			t.Fatal(err)
		}
		if err := rows.Close(); err != nil {
			t.Fatal(err)
		}
		t.Logf("%s %s: %d rows in %s", phase, query.name, count, time.Since(start))
	}
}

func benchVectors(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Stat(path); err != nil {
		t.Fatalf("vectors copy: %v", err)
	}
	db, err := sql.Open("sqlite", dsn(path, "rw"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	const query = `SELECT chat_id,topic_id,first_id,last_id,starts_at,ends_at,chars,text_hash,model,model_digest,dim,embedded_at,vec FROM fragments WHERE model=? AND model_digest=? ORDER BY chat_id,first_id`
	var model, digest string
	if err := db.QueryRow(`SELECT model,model_digest FROM fragments LIMIT 1`).Scan(&model, &digest); err == sql.ErrNoRows {
		t.Log("vectors group is empty")
		return
	} else if err != nil {
		t.Fatal(err)
	}
	for _, phase := range []string{"before", "after"} {
		if phase == "after" {
			start := time.Now()
			if _, err := db.Exec(`ANALYZE`); err != nil {
				t.Fatal(err)
			}
			t.Logf("vectors ANALYZE: %s", time.Since(start))
		}
		rows, err := db.Query(`EXPLAIN QUERY PLAN `+query, model, digest)
		if err != nil {
			t.Fatal(err)
		}
		for rows.Next() {
			var id, parent, unused int
			var detail string
			if err := rows.Scan(&id, &parent, &unused, &detail); err != nil {
				rows.Close()
				t.Fatal(err)
			}
			t.Logf("%s vectors: %s", phase, detail)
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			t.Fatal(err)
		}
		if err := rows.Close(); err != nil {
			t.Fatal(err)
		}
		start := time.Now()
		rows, err = db.Query(query, model, digest)
		if err != nil {
			t.Fatal(err)
		}
		count := 0
		for rows.Next() {
			count++
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			t.Fatal(err)
		}
		if err := rows.Close(); err != nil {
			t.Fatal(err)
		}
		t.Logf("%s vectors: %d rows in %s", phase, count, time.Since(start))
	}
}

// TestStemTriggerBench compares trigger variants on identical synthetic inserts.
func TestStemTriggerBench(t *testing.T) {
	db, err := Open(filepath.Join(t.TempDir(), "stem.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	measure := func() time.Duration {
		t.Helper()
		tx, err := db.write.Begin()
		if err != nil {
			t.Fatal(err)
		}
		start := time.Now()
		_, err = tx.Exec(`WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<10000) INSERT INTO messages(chat_id,id,date,raw,search_text,first_seen_at,last_seen_at) SELECT 42,i,i,'{}','hello world processing messages',1,1 FROM n`)
		elapsed := time.Since(start)
		if err != nil {
			tx.Rollback()
			t.Fatal(err)
		}
		if err := tx.Rollback(); err != nil {
			t.Fatal(err)
		}
		return elapsed
	}
	install := func(expression string) {
		t.Helper()
		query := `DROP TRIGGER messages_stem_ai; DROP TRIGGER messages_stem_au;
CREATE TRIGGER messages_stem_ai AFTER INSERT ON messages BEGIN
 UPDATE messages SET stem_text = tg_stem(new.search_text) WHERE rowid = new.rowid;
 INSERT INTO messages_stem_fts(rowid, stem_text) VALUES (new.rowid, ` + expression + `);
END;
CREATE TRIGGER messages_stem_au AFTER UPDATE OF search_text ON messages BEGIN
 INSERT INTO messages_stem_fts(messages_stem_fts, rowid, stem_text) VALUES ('delete', old.rowid, old.stem_text);
 UPDATE messages SET stem_text = tg_stem(new.search_text) WHERE rowid = new.rowid;
 INSERT INTO messages_stem_fts(rowid, stem_text) VALUES (new.rowid, ` + expression + `);
END;`
		if _, err := db.write.Exec(query); err != nil {
			t.Fatal(err)
		}
	}
	variants := []string{"tg_stem(new.search_text)", "(SELECT stem_text FROM messages WHERE rowid=new.rowid)"}
	totals := [2]time.Duration{}
	for i := 0; i < 7; i++ {
		for j := 0; j < 2; j++ {
			index := (i + j) % 2
			install(variants[index])
			elapsed := measure()
			if i > 0 {
				totals[index] += elapsed
			}
		}
	}
	t.Logf("six 10000-row inserts per variant: old=%s candidate=%s improvement=%.2f%%", totals[0], totals[1], 100*(1-float64(totals[1])/float64(totals[0])))
}

func benchEquivalence(t *testing.T, db *sql.DB, targets benchTargets) {
	t.Helper()
	const topicOld = `SELECT m.topic_id,COALESCE((SELECT json_extract(n.raw,'$.action.title') FROM messages n WHERE n.chat_id=m.chat_id AND n.deleted_at IS NULL AND (n.topic_id=m.topic_id OR n.id=m.topic_id) AND json_extract(n.raw,'$.action._') IN ('messageActionTopicEdit','messageActionTopicCreate') AND json_type(n.raw,'$.action.title')='text' ORDER BY n.id DESC LIMIT 1),'') FROM messages m WHERE m.chat_id={{forum}} AND m.deleted_at IS NULL AND m.topic_id>0 GROUP BY m.topic_id ORDER BY max(m.id) DESC LIMIT 100`
	const topicNew = `WITH topics AS MATERIALIZED (SELECT topic_id,max(id) last_id FROM messages WHERE chat_id={{forum}} AND deleted_at IS NULL AND topic_id>0 GROUP BY topic_id), actions AS MATERIALIZED (SELECT topic_id,id,json_extract(raw,'$.action.title') title FROM messages WHERE chat_id={{forum}} AND deleted_at IS NULL AND json_extract(raw,'$.action._') IN ('messageActionTopicEdit','messageActionTopicCreate') AND json_type(raw,'$.action.title')='text'), targets AS (SELECT topic_id target,id,title FROM actions WHERE topic_id>0 UNION ALL SELECT id target,id,title FROM actions), ranked AS (SELECT target,title,row_number() OVER (PARTITION BY target ORDER BY id DESC) rn FROM targets) SELECT t.topic_id,coalesce(r.title,'') FROM topics t LEFT JOIN ranked r ON r.target=t.topic_id AND r.rn=1 ORDER BY t.last_id DESC LIMIT 100`
	const voicePrefix = `SELECT m.chat_id,m.id,m.media_type FROM messages m LEFT JOIN transcriptions t ON t.chat_id=m.chat_id AND t.message_id=m.id LEFT JOIN voice_queue v ON v.chat_id=m.chat_id AND v.message_id=m.id WHERE `
	const voiceSuffix = ` AND m.deleted_at IS NULL AND m.out=0 AND (t.chat_id IS NULL OR t.pending=1) AND v.chat_id IS NULL`
	const order = ` ORDER BY m.chat_id,m.id LIMIT 500`
	const cursorOld = ` AND (m.chat_id>0 OR (m.chat_id=0 AND m.id>0))`
	const cursorNew = ` AND (m.chat_id,m.id)>(0,0)`
	oldMedia := `m.media_type IN ('voice','video_note')`
	newMedia := `m.media_type IN ('voice','video_note','video') AND m.media_type IN ('voice','video_note')`
	overviewOld := func(n int) string {
		return fmt.Sprintf(`SELECT * FROM chats_state ORDER BY last_message_date DESC,chat_id LIMIT %d`, n)
	}
	overviewNew := func(n int) string {
		return fmt.Sprintf(`WITH page AS MATERIALIZED (SELECT c.id chat_id,(SELECT m.date FROM messages m WHERE m.chat_id=c.id AND m.deleted_at IS NULL ORDER BY m.date DESC,m.id DESC LIMIT 1) last_date FROM chats c ORDER BY last_date DESC,c.id LIMIT %d) SELECT `+benchOverviewColumns+` FROM page JOIN chats_state s ON s.chat_id=page.chat_id ORDER BY page.last_date DESC,page.chat_id`, n)
	}
	pairs := []struct{ name, old, updated string }{
		{"sender-update", `SELECT rowid FROM messages WHERE sender_deleted=0 AND (sender_id=(SELECT id FROM people ORDER BY id LIMIT 1) OR sender_id=(SELECT id FROM people ORDER BY id LIMIT 1 OFFSET 1))`, `SELECT rowid FROM messages WHERE sender_deleted=0 AND sender_id IN (SELECT id FROM people ORDER BY id LIMIT 2)`},
		{"bounds", `SELECT count(*),min(date) FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL`, `SELECT (SELECT count(*) FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL),(SELECT date FROM messages WHERE chat_id={{chat}} AND deleted_at IS NULL ORDER BY date,id LIMIT 1)`},
		{"topics", topicOld, topicNew},
		{"overview-50", overviewOld(50), overviewNew(50)},
		{"overview-500", overviewOld(500), overviewNew(500)},
		{"trim-boundary", `SELECT date,id FROM messages WHERE chat_id={{chat}} ORDER BY date DESC,id DESC LIMIT 1 OFFSET {{old_offset}}`, `SELECT date,id FROM messages WHERE chat_id={{chat}} ORDER BY date,id LIMIT 1 OFFSET {{new_offset}}`},
		{"voice-first", voicePrefix + oldMedia + voiceSuffix + order, voicePrefix + newMedia + voiceSuffix + order},
		{"voice-after", voicePrefix + oldMedia + voiceSuffix + cursorOld + order, voicePrefix + newMedia + voiceSuffix + cursorNew + order},
		{"voice-private", strings.Replace(voicePrefix, " LEFT JOIN transcriptions", " JOIN chats c ON c.id=m.chat_id AND c.type='user' LEFT JOIN transcriptions", 1) + oldMedia + voiceSuffix + order, strings.Replace(voicePrefix, " LEFT JOIN transcriptions", " JOIN chats c ON c.id=m.chat_id AND c.type='user' LEFT JOIN transcriptions", 1) + newMedia + voiceSuffix + order},
		{"voice-list", `SELECT rowid FROM voice_queue q WHERE q.enqueued_at<2000000000 OR (q.enqueued_at=2000000000 AND q.rowid<1000000) ORDER BY q.enqueued_at DESC,q.rowid DESC LIMIT 51`, `SELECT rowid FROM voice_queue q WHERE (q.enqueued_at,q.rowid)<(2000000000,1000000) ORDER BY q.enqueued_at DESC,q.rowid DESC LIMIT 51`},
		{"voice-list-state", `SELECT rowid FROM voice_queue q WHERE q.state='done' AND (q.enqueued_at<2000000000 OR (q.enqueued_at=2000000000 AND q.rowid<1000000)) ORDER BY q.enqueued_at DESC,q.rowid DESC LIMIT 51`, `SELECT rowid FROM voice_queue q WHERE q.state='done' AND (q.enqueued_at,q.rowid)<(2000000000,1000000) ORDER BY q.enqueued_at DESC,q.rowid DESC LIMIT 51`},
		{"fragment-page", `SELECT m.id,m.date,m.text,coalesce(t.text,'') FROM messages m` + transcriptJoin + ` WHERE m.chat_id={{chat}} AND m.deleted_at IS NULL AND m.service IS NULL AND (m.text<>'' OR t.text IS NOT NULL) AND (m.date>1700000000 OR (m.date=1700000000 AND m.id>1)) ORDER BY m.date,m.id LIMIT 500`, `SELECT m.id,m.date,m.text,coalesce(t.text,'') FROM messages m` + transcriptJoin + ` WHERE m.chat_id={{chat}} AND m.deleted_at IS NULL AND m.service IS NULL AND (m.text<>'' OR t.text IS NOT NULL) AND (m.date,m.id)>(1700000000,1) ORDER BY m.date,m.id LIMIT 500`},
		{"event-prune", `SELECT id FROM events WHERE created_at<1700000000 OR id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 1000)`, `SELECT id FROM events WHERE created_at<1700000000 UNION SELECT id FROM events WHERE id<(SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET 999)`},
	}
	for _, pair := range pairs {
		for _, direction := range []struct{ first, second string }{{pair.old, pair.updated}, {pair.updated, pair.old}} {
			query := `SELECT count(*) FROM (SELECT * FROM (` + targets.expand(direction.first) + `) EXCEPT SELECT * FROM (` + targets.expand(direction.second) + `))`
			start := time.Now()
			var difference int
			if err := db.QueryRow(query).Scan(&difference); err != nil {
				t.Fatalf("%s equivalence: %v", pair.name, err)
			}
			t.Logf("EXCEPT %s: %d rows in %s", pair.name, difference, time.Since(start))
			if difference != 0 {
				t.Errorf("%s queries differ in %d rows", pair.name, difference)
			}
		}
	}
}
