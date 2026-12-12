package daemon

import (
	"context"
	"testing"
	"time"

	"tg-cli/internal/rpc"
)

func TestLockAccessOrdersRevocation(t *testing.T) {
	d, c, _ := settingsFixture(t)
	phrase := "valid owner passphrase"
	if err := rpcCall(t, c, rpc.MethodSettingsTokenInit, rpc.SettingsTokenInitParams{Passphrase: phrase}, nil); err != nil {
		t.Fatal(err)
	}
	set := func(raw []byte) error {
		_, err := d.settingsSet(context.Background(), raw)
		return err
	}
	initial := params(t, rpc.SettingsSetParams{Key: "access.write", Value: []byte(`[77]`), Passphrase: phrase})
	revoked := params(t, rpc.SettingsSetParams{Key: "access.write", Value: []byte(`[]`), Passphrase: phrase})
	if err := set(initial); err != nil {
		t.Fatal(err)
	}
	release, err := d.lockAccess(writeCheck(77))
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	started := make(chan struct{})
	go func() { close(started); done <- set(revoked) }()
	<-started
	select {
	case err := <-done:
		release()
		t.Fatalf("revocation finished while locked: %v", err)
	case <-time.After(100 * time.Millisecond):
	}
	release()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("revocation did not finish")
	}
	if unlock, err := d.lockAccess(writeCheck(77)); err == nil {
		unlock()
		t.Fatal("revoked write allowed")
	} else {
		settingsCode(t, err, rpc.CodeWriteDisabled)
	}
}
