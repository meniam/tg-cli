package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func TestEventsDedupReplayFiltersAndPrune(t *testing.T) {
	db := openTestDB(t)
	ctx := context.Background()
	base := time.Unix(1_700_000_000, 0).UTC()
	chat1, chat2 := int64(1), int64(2)
	events := []Event{
		{Type: "message.new", ChatID: &chat1, CreatedAt: base, Payload: json.RawMessage(`{"text":"one"}`), Raw: json.RawMessage(`{"_":"updateNewMessage","pts":1}`), DedupKey: "one"},
		{Type: "reaction", ChatID: &chat2, CreatedAt: base.Add(time.Hour), Payload: json.RawMessage(`{"emoji":"+"}`), DedupKey: "two"},
		{Type: "message.edit", ChatID: &chat1, CreatedAt: base.Add(2 * time.Hour), Payload: json.RawMessage(`{"text":"edited"}`), DedupKey: "three"},
	}
	var ids []int64
	for _, event := range events {
		id, inserted, err := db.AddEvent(ctx, event)
		if err != nil || !inserted {
			t.Fatalf("add: id=%d inserted=%v err=%v", id, inserted, err)
		}
		ids = append(ids, id)
	}
	if !(ids[0] < ids[1] && ids[1] < ids[2]) {
		t.Fatalf("IDs not increasing: %v", ids)
	}
	duplicate := events[0]
	duplicate.Raw = json.RawMessage(`{"_":"updateNewMessage","pts":2}`)
	id, inserted, err := db.AddEvent(ctx, duplicate)
	if err != nil || inserted || id != ids[0] {
		t.Errorf("duplicate: id=%d inserted=%v err=%v", id, inserted, err)
	}
	var raw, payload string
	if err := db.read.QueryRowContext(ctx, `SELECT raw,payload FROM events WHERE id=?`, ids[0]).Scan(&raw, &payload); err != nil || raw != string(events[0].Raw) || payload != string(events[0].Payload) {
		t.Fatalf("raw=%s payload=%s err=%v", raw, payload, err)
	}
	var rawNull sql.NullString
	if err := db.read.QueryRowContext(ctx, `SELECT raw FROM events WHERE id=?`, ids[1]).Scan(&rawNull); err != nil || rawNull.Valid {
		t.Fatalf("missing raw=%+v err=%v", rawNull, err)
	}
	last, err := db.LastEventID(ctx)
	if err != nil || last != ids[2] {
		t.Errorf("last=%d err=%v", last, err)
	}
	page, err := db.EventsAfter(ctx, ids[0], EventFilter{}, 10)
	if err != nil || len(page) != 2 || page[0].ID != ids[1] || page[1].ID != ids[2] {
		t.Errorf("after first: %+v err=%v", page, err)
	}
	filtered, err := db.EventsAfter(ctx, 0, EventFilter{Types: []string{"message.new", "message.edit"}, ChatIDs: []int64{chat1}}, 10)
	if err != nil || len(filtered) != 2 || filtered[0].ID != ids[0] || filtered[1].ID != ids[2] {
		t.Errorf("filtered: %+v err=%v", filtered, err)
	}
	remaining := func() []int64 {
		t.Helper()
		kept, err := db.EventsAfter(ctx, 0, EventFilter{}, 10)
		if err != nil {
			t.Fatal(err)
		}
		var out []int64
		for _, event := range kept {
			out = append(out, event.ID)
		}
		return out
	}
	deleted, err := db.PruneEvents(ctx, base.Add(30*time.Minute), 2)
	if err != nil || deleted != 1 {
		t.Errorf("age prune: deleted=%d err=%v", deleted, err)
	}
	if got := remaining(); !slices.Equal(got, []int64{ids[1], ids[2]}) {
		t.Errorf("after the age prune the journal holds %v, want the two newest %v", got, ids[1:])
	}
	deleted, err = db.PruneEvents(ctx, base, 1)
	if err != nil || deleted != 1 {
		t.Errorf("count prune: deleted=%d err=%v", deleted, err)
	}
	if got := remaining(); !slices.Equal(got, []int64{ids[2]}) {
		t.Errorf("after the count prune the journal holds %v, want only the newest %d", got, ids[2])
	}
	if first, err := db.FirstEventID(ctx); err != nil || first != ids[2] {
		t.Errorf("first event after the prunes = %d err=%v, want %d", first, err, ids[2])
	}
	id, inserted, err = db.AddEvent(ctx, Event{Type: "message.new", CreatedAt: base.Add(3 * time.Hour), Payload: json.RawMessage(`{}`)})
	if err != nil || !inserted || id <= ids[2] {
		t.Errorf("ID reused after prune: id=%d err=%v", id, err)
	}
}

func TestAccountStateReadWrite(t *testing.T) {
	db := openTestDB(t)
	ctx := context.Background()
	if value, found, err := db.GetAccountState(ctx, "updates"); err != nil || found || value != nil {
		t.Errorf("missing: %s %v %v", value, found, err)
	}
	for _, value := range []json.RawMessage{json.RawMessage(`{"pts":1}`), json.RawMessage(`{"pts":2}`)} {
		if err := db.SetAccountState(ctx, "updates", value); err != nil {
			t.Fatal(err)
		}
	}
	value, found, err := db.GetAccountState(ctx, "updates")
	if err != nil || !found || string(value) != `{"pts":2}` {
		t.Errorf("updated: %s %v %v", value, found, err)
	}
	if err := db.SetAccountState(ctx, "updates", json.RawMessage(`bad`)); err == nil {
		t.Error("invalid JSON accepted")
	}
}

func TestEventsMigrationUpgradesVersionTwoDatabase(t *testing.T) {
	path := filepath.Join(t.TempDir(), "store.db")
	buildDatabaseAt(t, path, []string{"0001_init.sql", "0002_schema.sql"}, 2)
	db, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if version, err := db.Version(); err != nil || version != newestMigrationVersion(t) {
		t.Errorf("version=%d err=%v", version, err)
	}
	if _, err := db.write.Exec(`INSERT INTO events(type,created_at,payload) VALUES('bad',1,'not JSON')`); err == nil {
		t.Error("events table accepted invalid JSON")
	}
	id, inserted, err := db.AddEvent(context.Background(), Event{Type: "status", Payload: json.RawMessage(`{}`)})
	if err != nil || !inserted || id != 1 {
		t.Errorf("event after upgrade: id=%d inserted=%v err=%v", id, inserted, err)
	}
}

func TestPruneKeepsContiguousJournal(t *testing.T) {
	for _, tc := range []struct {
		name string
		ages []time.Duration
		want []int64
	}{
		{"old middle", []time.Duration{0, -8 * 24 * time.Hour, 0}, []int64{1, 2, 3}},
		{"old prefix", []time.Duration{-8 * 24 * time.Hour, -8 * 24 * time.Hour, 0}, []int64{3}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			db := openTestDB(t)
			ctx := context.Background()
			now := time.Now()
			for _, age := range tc.ages {
				if _, _, err := db.AddEvent(ctx, Event{Type: "message.new", CreatedAt: now.Add(age), Payload: json.RawMessage(`{}`)}); err != nil {
					t.Fatal(err)
				}
			}
			if _, err := db.PruneEvents(ctx, now.Add(-7*24*time.Hour), 100); err != nil {
				t.Fatal(err)
			}
			events, err := db.EventsAfter(ctx, 0, EventFilter{}, 10)
			if err != nil {
				t.Fatal(err)
			}
			var ids []int64
			for _, e := range events {
				ids = append(ids, e.ID)
			}
			if !slices.Equal(ids, tc.want) {
				t.Fatalf("ids=%v want=%v", ids, tc.want)
			}
		})
	}
}
