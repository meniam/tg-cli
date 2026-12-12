package daemon

import (
	"context"
	"errors"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

type limitsReadyThenFail struct{ *fakeTelegram }

func (f *limitsReadyThenFail) Run(ctx context.Context) error {
	close(f.ready)
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(10 * time.Millisecond):
		return errors.New("state storage failure")
	}
}
func TestRecoveryCounterCountsOnlyReadyClients(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		first := &failedTCPClient{fakeTelegram: newFake()}
		s := newClientSupervisor(ctx, &telegramAdmission{client: first}, first, func(context.Context) (Telegram, error) { return &failedTCPClient{fakeTelegram: newFake()}, nil }, func(Telegram) {}, nil, nil, nil, time.Second, supervisorOptions{baseDelay: time.Second, maxDelay: 4 * time.Second})
		synctest.Wait()
		time.Sleep(time.Second)
		synctest.Wait()
		if n := s.recoveryCount(); n != 0 {
			t.Errorf("client_restarts=%d although replacement exited without ever closing Ready", n)
		}
		cancel()
		synctest.Wait()
	})
}
func TestRecoveryBackoffGrowsWhenClientsDieAfterReady(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		first := &failedTCPClient{fakeTelegram: newFake()}
		var calls atomic.Int32
		_ = newClientSupervisor(ctx, &telegramAdmission{client: first}, first, func(context.Context) (Telegram, error) { calls.Add(1); return &limitsReadyThenFail{newFake()}, nil }, func(Telegram) {}, nil, nil, nil, time.Second, supervisorOptions{baseDelay: time.Second, maxDelay: 4 * time.Second})
		synctest.Wait()
		time.Sleep(time.Second)
		synctest.Wait()
		time.Sleep(10 * time.Millisecond)
		synctest.Wait()
		time.Sleep(time.Second)
		synctest.Wait()
		if n := calls.Load(); n != 1 {
			t.Errorf("replacement attempts=%d after 2.01s: Ready before failing initialization resets exponential backoff", n)
		}
		cancel()
		synctest.Wait()
	})
}
