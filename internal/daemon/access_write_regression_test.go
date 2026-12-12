package daemon

import (
	"context"
	"encoding/json"
	"testing"
	"time"

	"tg-cli/internal/chatref"
	"tg-cli/internal/rpc"
)

type blockingPressTelegram struct {
	*fakeTelegram
	entered chan struct{}
	proceed chan struct{}
}

func (f *blockingPressTelegram) PressButton(context.Context, chatref.Ref, rpc.PressParams) (rpc.PressResult, error) {
	close(f.entered)
	<-f.proceed
	return rpc.PressResult{Answered: true}, nil
}
func TestWriteAfterRevocationIsRefused(t *testing.T) {
	d, base, db, _ := accessTestDaemon(t)
	d.opts.Access = nil
	if err := db.SetSettings(t.Context(), map[string]json.RawMessage{"access.write": []byte(`[77]`)}); err != nil {
		t.Fatal(err)
	}
	d.refreshAccess(t.Context())
	d.ownerSecrets = NewOwnerSecrets(db)
	const phrase = "audit owner phrase"
	if err := d.ownerSecrets.Init(t.Context(), phrase); err != nil {
		t.Fatal(err)
	}
	f := &blockingPressTelegram{fakeTelegram: base, entered: make(chan struct{}), proceed: make(chan struct{})}
	d.opts.Telegram = f
	button := 0
	raw := params(t, rpc.PressParams{Chat: "77", ID: 1, Button: &button})
	writeDone := make(chan error, 1)
	go func() { _, err := d.messagePress(context.Background(), raw); writeDone <- err }()
	<-f.entered
	revokeDone := make(chan error, 1)
	go func() {
		_, err := d.settingsWrite(context.Background(), "access.write", phrase, "set", []byte(`[]`), nil)
		revokeDone <- err
	}()
	select {
	case err := <-revokeDone:
		close(f.proceed)
		<-writeDone
		t.Fatalf("revocation completed during write: %v", err)
	case <-time.After(150 * time.Millisecond):
	}
	close(f.proceed)
	if err := <-writeDone; err != nil {
		t.Fatal(err)
	}
	if err := <-revokeDone; err != nil {
		t.Fatal(err)
	}
	if _, err := d.messagePress(context.Background(), raw); err == nil {
		t.Fatal("write allowed after revocation")
	} else {
		settingsCode(t, err, rpc.CodeWriteDisabled)
	}
}
