package tgclient

import (
	"context"
	"errors"
	"testing"
	"testing/synctest"
	"time"

	"github.com/gotd/td/bin"
	"github.com/gotd/td/telegram"
	"github.com/gotd/td/tg"
	"github.com/gotd/td/tgerr"
	"tg-cli/internal/throttle"
)

// Reproduce gotd's nested export through middleware while both migrating
// requests hold their ordinary permits. Import uses the pool without middleware.
func TestTwoStatsMigrateDoNotDeadlock(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		l, err := throttle.New(throttle.DefaultConfig(), nil)
		if err != nil {
			t.Fatal(err)
		}
		transfer := authorizationTransfer(l)
		started := make(chan struct{}, 2)
		migrate := make(chan struct{})
		var invoke telegram.InvokeFunc
		invoke = throttleMiddleware(l).Handle(telegram.InvokeFunc(func(ctx context.Context, in bin.Encoder, _ bin.Decoder) error {
			if _, ok := in.(*tg.StatsGetBroadcastStatsRequest); !ok {
				return nil
			}
			started <- struct{}{}
			<-migrate
			return transfer(ctx, nil, func(ctx context.Context) error {
				return invoke(ctx, &tg.AuthExportAuthorizationRequest{DCID: 2}, nil)
			})
		}))
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		start := time.Now()
		a := invokeAsync(invoke, ctx, &tg.StatsGetBroadcastStatsRequest{})
		b := invokeAsync(invoke, ctx, &tg.StatsGetBroadcastStatsRequest{})
		<-started
		<-started
		close(migrate)
		for _, result := range []<-chan error{a, b} {
			if err := <-result; err != nil {
				t.Fatalf("migration blocked: %v", err)
			}
		}
		// Two stats, two exports and two import reservations share burst 5.
		if elapsed := time.Since(start); elapsed < time.Second/18 {
			t.Fatalf("six requests bypassed general bucket: %s", elapsed)
		}
	})
}

func TestImportFloodWaitPausesAccount(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		l := limiterWithClock(t, newThrottleClock(), nil)
		flood := tgerr.New(420, "FLOOD_WAIT_120")
		if err := authorizationTransfer(l)(context.Background(), nil, func(context.Context) error { return flood }); err != flood {
			t.Fatalf("import error = %v", err)
		}
		if got := l.PausedFor(); got != 120*time.Second {
			t.Fatalf("account pause = %v, want 2m", got)
		}
		ctx, cancel := context.WithCancel(context.Background())
		called := false
		invoke := throttleMiddleware(l).Handle(telegram.InvokeFunc(func(context.Context, bin.Encoder, bin.Decoder) error {
			called = true
			return nil
		}))
		result := invokeAsync(invoke, ctx, &tg.HelpGetConfigRequest{})
		synctest.Wait()
		if called {
			t.Fatal("ordinary request bypassed import flood pause")
		}
		cancel()
		if err := <-result; !errors.Is(err, context.Canceled) {
			t.Fatal(err)
		}
	})
}
