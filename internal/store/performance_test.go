package store

import (
	"fmt"
	"testing"
	"time"
)

func BenchmarkPerfStore(b *testing.B) {
	db, err := Open(b.TempDir() + "/store.db")
	if err != nil {
		b.Fatal(err)
	}
	defer db.Close()
	ctx := b.Context()
	msgs := make([]Message, 5000)
	for i := range msgs {
		msgs[i] = Message{ChatID: 1, ID: i + 1, Date: int64(i + 1), Text: fmt.Sprintf("Bulk Ёлка %d", i), Raw: raw(`{"kind":"synthetic"}`)}
	}
	if err := db.UpsertMessages(ctx, msgs); err != nil {
		b.Fatal(err)
	}
	b.Run("repeat5000", func(b *testing.B) {
		now := time.Now()
		db.now = func() time.Time { return now }
		for b.Loop() {
			now = now.Add(time.Second)
			if err := db.UpsertMessages(ctx, msgs); err != nil {
				b.Fatal(err)
			}
		}
	})
	for _, n := range []int{20, 100} {
		b.Run(fmt.Sprintf("fragments%d", n), func(b *testing.B) {
			ranges := make([]FragmentRange, n)
			for i := range ranges {
				ranges[i] = FragmentRange{1, 0, int64(i*5 + 1), int64(i*5 + 5)}
			}
			for b.Loop() {
				if _, err := db.FragmentTexts(ctx, ranges, 500); err != nil {
					b.Fatal(err)
				}
			}
		})
	}
	if _, err := db.write.ExecContext(ctx, `WITH RECURSIVE seq(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM seq WHERE i<100000) INSERT INTO events(type,created_at,payload) SELECT 'message',i,'{}' FROM seq`); err != nil {
		b.Fatal(err)
	}
	b.Run("dashboard100k", func(b *testing.B) {
		for b.Loop() {
			if _, err := db.DashboardStats(ctx, ChatFilter{}, time.Unix(99000, 0)); err != nil {
				b.Fatal(err)
			}
		}
	})
}
