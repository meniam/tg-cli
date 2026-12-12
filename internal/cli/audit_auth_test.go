package cli

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"path/filepath"
	"sync/atomic"
	"testing"
	"tg-cli/internal/rpc"
	"time"
)

func TestInterruptDuringQRWaitCancelsLogin(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	s := rpc.NewServer(nil)
	defer s.Close()
	var cancels atomic.Int32
	s.Handle(rpc.MethodAuthStartQR, func(context.Context, json.RawMessage) (any, error) {
		return rpc.AuthResult{State: rpc.AuthQRScan, QRURL: "tg://login?token=synthetic", ExpiresInSeconds: 30}, nil
	})
	s.Handle(rpc.MethodAuthWait, func(ctx context.Context, _ json.RawMessage) (any, error) {
		cancel()
		<-ctx.Done()
		return nil, ctx.Err()
	})
	s.Handle(rpc.MethodAuthCancel, func(context.Context, json.RawMessage) (any, error) {
		cancels.Add(1)
		return rpc.AuthCancelResult{Canceled: true}, nil
	})
	var out, errout safeBuffer
	code := Execute(ctx, []string{"auth", "login", "--qr", "--quiet"}, Deps{ConfigPath: filepath.Join(t.TempDir(), "config.toml"), Stdout: &out, Stderr: &errout, Stdin: &emptyAudit2Reader{}, Getenv: func(string) string { return "" }, CallTimeout: time.Second, DialRPC: func(context.Context, string, string) (*rpc.Client, error) {
		a, b := net.Pipe()
		go s.ServeConn(b)
		return rpc.NewClient(a), nil
	}})
	t.Logf("exit=%d auth.cancel calls=%d", code, cancels.Load())
	if cancels.Load() != 1 {
		t.Fatal("interrupted QR login sent no auth.cancel")
	}
}

type emptyAudit2Reader struct{}

func (*emptyAudit2Reader) Read([]byte) (int, error) { return 0, io.EOF }
