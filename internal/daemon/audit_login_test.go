package daemon

import (
	"context"
	"strings"
	"sync"
	"testing"

	"tg-cli/internal/rpc"
)

func TestInvalidStepReportsStateUnderLock(t *testing.T) {
	m := newLoginManager(context.Background(), nil)
	f := &loginFlow{state: rpc.AuthPasswordRequired, cancel: func() {}}
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		for i := 0; i < 1000; i++ {
			m.mu.Lock()
			m.flow = f
			m.mu.Unlock()
			m.cancel()
		}
	}()
	for i := 0; i < 1000; i++ {
		_, err := m.resend(context.Background())
		if err == nil || (!strings.Contains(err.Error(), "none") && !strings.Contains(err.Error(), rpc.AuthPasswordRequired)) {
			t.Errorf("unexpected state: %v", err)
			break
		}
	}
	wg.Wait()
}
