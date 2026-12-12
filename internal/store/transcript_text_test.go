package store

import (
	"path/filepath"
	"testing"
)

func TestTranscriptBackfillRunsOnce(t *testing.T) {
	path := filepath.Join(t.TempDir(), "store.db")
	db, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	_, err = db.write.Exec(`INSERT INTO messages(chat_id,id,date,media_type,text,raw,search_text,first_seen_at,last_seen_at) VALUES(42,1,1,'voice','','{}','',1,1)`)
	if err != nil {
		t.Fatal(err)
	}
	_, err = db.write.Exec(`INSERT INTO transcriptions(chat_id,message_id,transcription_id,text,pending,updated_at) VALUES(42,1,1,'hello',0,1)`)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.write.Exec(`DELETE FROM meta WHERE key='transcript_backfill_version'`); err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	db, err = Open(path)
	if err != nil {
		t.Fatal(err)
	}
	var got string
	if err := db.read.QueryRow(`SELECT search_text FROM messages WHERE chat_id=42 AND id=1`).Scan(&got); err != nil || got != "hello" {
		t.Fatalf("first backfill = %q: %v", got, err)
	}
	if _, err := db.write.Exec(`UPDATE messages SET search_text='changed' WHERE chat_id=42 AND id=1`); err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	db, err = Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if err := db.read.QueryRow(`SELECT search_text FROM messages WHERE chat_id=42 AND id=1`).Scan(&got); err != nil || got != "changed" {
		t.Fatalf("second open = %q: %v", got, err)
	}
}
