package cli

import (
	"testing"
	"tg-cli/internal/rpc"
	"time"
)

func TestCLITimeoutCoversDaemonTimeout(t *testing.T) {
	a := &app{deps: Deps{CallTimeout: 120 * time.Second}}
	methods := map[string]time.Duration{
		rpc.MethodMessageSendMedia:        600 * time.Second,
		rpc.MethodMessageEditMedia:        600 * time.Second,
		rpc.MethodMessageForward:          600 * time.Second,
		rpc.MethodMessageScheduledSendNow: 600 * time.Second,
		rpc.MethodMessageDownload:         600 * time.Second,
		rpc.MethodMessageExportMonth:      600 * time.Second,
		rpc.MethodMessageExportVerify:     600 * time.Second,
		rpc.MethodMessageTranscribe:       630 * time.Second,
	}
	for method, timeout := range methods {
		if got := a.callTimeout(method); got != timeout+30*time.Second {
			t.Errorf("%s: timeout %s, want %s", method, got, timeout+30*time.Second)
		}
	}
}
