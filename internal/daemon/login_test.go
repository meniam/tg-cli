package daemon

import (
	"context"
	"errors"
	"testing"
	"testing/synctest"
	"time"

	"tg-cli/internal/rpc"
)

func TestCanceledInputRequestKeepsLoginReady(t *testing.T) {
	for _, step := range []struct {
		name  string
		state string
		call  func(*loginManager, context.Context) error
	}{
		{"code", rpc.AuthCodeRequired, func(m *loginManager, ctx context.Context) error {
			_, err := m.code(ctx, "12345")
			return err
		}},
		{"resend", rpc.AuthCodeRequired, func(m *loginManager, ctx context.Context) error {
			_, err := m.resend(ctx)
			return err
		}},
		{"password", rpc.AuthPasswordRequired, func(m *loginManager, ctx context.Context) error {
			_, err := m.password(ctx, "secret")
			return err
		}},
	} {
		t.Run(step.name, func(t *testing.T) {
			flowCtx, flowCancel := context.WithCancel(context.Background())
			defer flowCancel()
			f := &loginFlow{
				ctx: flowCtx, state: step.state,
				events: make(chan loginEvent, 1),
				codeCh: make(chan string), passwordCh: make(chan string), resendCh: make(chan struct{}),
			}
			m := &loginManager{flow: f}
			ctx, cancel := context.WithCancel(context.Background())
			cancel()
			if err := step.call(m, ctx); !errors.Is(err, context.Canceled) {
				t.Fatalf("got %v, want cancellation", err)
			}
			if got := m.state(); got != step.state {
				t.Fatalf("login state is %q, want %q for a retry", got, step.state)
			}
		})
	}
}

func TestLoginReleasesClientBeforeAuthorizationCallback(t *testing.T) {
	client := newFake()
	close(client.ready)
	gate := &telegramAdmission{client: client}
	m := newLoginManager(context.Background(), client)
	m.acquire = gate.acquire
	callback := make(chan error, 1)
	m.onAuthorized = func() error {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		callback <- gate.drain(ctx, 0)
		return nil
	}
	res, err := m.start(context.Background(), "+123")
	if err != nil || res.State != rpc.AuthCodeRequired {
		t.Fatalf("start: %+v %v", res, err)
	}
	res, err = m.code(context.Background(), client.wantCode)
	if err != nil || res.State != rpc.AuthAuthorized {
		t.Fatalf("code: %+v %v", res, err)
	}
	if err := audit05Recv(t, callback, "drain result"); err != nil {
		t.Fatal(err)
	}
}

func TestLoginStartOfflineAfterConnectionWait(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		m := newLoginManager(context.Background(), newFake())
		ctx, cancel := context.WithTimeout(context.Background(), 16*time.Second)
		defer cancel()
		start := time.Now()
		_, err := m.start(ctx, "+123")
		var rpcErr *rpc.Error
		if !errors.As(err, &rpcErr) || rpcErr.Code != rpc.CodeOffline {
			t.Fatalf("error = %v, elapsed = %v", err, time.Since(start))
		}
		if time.Since(start) != connectionWait {
			t.Fatalf("elapsed = %v", time.Since(start))
		}
	})
}
