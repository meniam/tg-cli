package daemon

import (
	"context"
	"testing"

	"tg-cli/internal/chatref"
	"tg-cli/internal/rpc"
)

type closingReadTelegram struct {
	*fakeTelegram
	closeChat func()
}

func (f *closingReadTelegram) DraftGet(context.Context, chatref.Ref) (rpc.Draft, error) {
	f.closeChat()
	return rpc.Draft{Text: "private draft"}, nil
}
func (f *closingReadTelegram) MessageButtons(context.Context, chatref.Ref, int) (rpc.ButtonsResult, error) {
	f.closeChat()
	return rpc.ButtonsResult{}, nil
}
func TestReadAnswerAfterCloseIsHidden(t *testing.T) {
	for _, name := range []string{"draft", "buttons"} {
		t.Run(name, func(t *testing.T) {
			d, base, db, _ := accessTestDaemon(t)
			d.opts.Access = nil
			d.refreshAccess(t.Context())
			d.ownerSecrets = NewOwnerSecrets(db)
			const phrase = "audit owner phrase"
			if err := d.ownerSecrets.Init(t.Context(), phrase); err != nil {
				t.Fatal(err)
			}
			f := &closingReadTelegram{fakeTelegram: base}
			d.opts.Telegram = f
			f.closeChat = func() {
				if _, err := d.settingsWrite(t.Context(), "access.block", phrase, "set", []byte(`[77]`), nil); err != nil {
					t.Fatal(err)
				}
			}
			var result any
			var err error
			if name == "draft" {
				result, err = d.draftGet(t.Context(), params(t, rpc.DraftParams{Chat: "77"}))
			} else {
				result, err = d.messageButtons(t.Context(), params(t, rpc.ButtonsParams{Chat: "77", ID: 1}))
			}
			if err == nil {
				t.Fatalf("closed chat answer exposed: %+v", result)
			}
			settingsCode(t, err, rpc.CodeNotFound)
		})
	}
}
