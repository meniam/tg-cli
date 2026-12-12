package throttle

import (
	"context"
	"testing"
	"testing/synctest"
	"time"
)

func TestFileLaneRunsDuringPeerWait(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c := newFakeClock()
		l := limiterForTest(t, c, nil)
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		batch := make(chan acquireResult, 1)
		go func() { p, e := l.Acquire(ctx, GroupSend, "channel:1", 100, nil); batch <- acquireResult{p, e} }()
		synctest.Wait()
		file := acquireAsync(l, ctx, File, "", nil)
		synctest.Wait()
		select {
		case r := <-file:
			if r.err != nil {
				t.Error(r.err)
			}
			r.permit.Release()
		default:
			t.Error("file request blocked by 495-second peer debt although ordinary slots and file tokens are free")
			cancel()
			<-file
		}
		cancel()
		<-batch
		_ = time.Second
	})
}
