package daemon

import (
	"context"
	"testing"
	"tg-cli/internal/chatref"
	"tg-cli/internal/rpc"
	"tg-cli/internal/store"
	"time"
)

func TestCancelledCatchupLeavesGap(t *testing.T) {
	d, tg, db, clock, _ := syncFixture(t)
	ctx := context.Background()
	progress, err := db.SaveHistoryPage(ctx, 42, []store.Message{{ChatID: 42, ID: 1, Date: 1001, Raw: []byte(`{}`)}}, nil, true, store.GapPass{})
	if err != nil {
		t.Fatal(err)
	}
	tg.page = func(context.Context, chatref.Ref, int) (rpc.HistoryPage, error) { return syncPage(42, 200, 199), nil }
	if !d.sync.startCatchup(42, progress, time.Unix(1100, 0), 1100, func() time.Duration { return time.Second }) {
		t.Fatal("not queued")
	}
	clock.awaitPause(t)
	clock.Advance(time.Second)
	clock.awaitPause(t)
	d.sync.cancelJob(42)
	d.sync.waitJob(ctx, 42)
	saved, _, err := db.SyncState(ctx, 42)
	if err != nil {
		t.Fatal(err)
	}
	if saved.Complete && saved.GapFrom == nil {
		t.Fatalf("cancelled catchup leaves complete=true and no gap after saving ids 200,199 above old id 1: %+v", saved)
	}
}
