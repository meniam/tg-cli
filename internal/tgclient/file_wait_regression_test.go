package tgclient

import (
	"context"
	"github.com/gotd/td/bin"
	"github.com/gotd/td/telegram"
	"github.com/gotd/td/tg"
	"github.com/gotd/td/tgerr"
	"testing"
	"testing/synctest"
	"tg-cli/internal/throttle"
	"time"
)

func TestFileFloodWaitIsReported(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		l, e := throttle.New(throttle.DefaultConfig(), nil)
		if e != nil {
			t.Fatal(e)
		}
		calls := 0
		next := throttleMiddleware(l).Handle(telegram.InvokeFunc(func(context.Context, bin.Encoder, bin.Decoder) error {
			calls++
			if calls == 1 {
				return tgerr.New(420, "FLOOD_WAIT_2")
			}
			return nil
		}))
		f := fileInvoker{next: next, autoWait: 10 * time.Second}
		w := new(throttle.Wait)
		ctx := throttle.WithWait(context.Background(), w)
		start := time.Now()
		if e := f.Invoke(ctx, &tg.UploadGetFileRequest{Limit: 4096}, nil); e != nil {
			t.Fatal(e)
		}
		if elapsed := time.Since(start); w.Duration() < 2*time.Second {
			t.Errorf("elapsed=%s, throttle wait=%s: FLOOD_WAIT sleep is not accounted", elapsed, w.Duration())
		}
	})
}
