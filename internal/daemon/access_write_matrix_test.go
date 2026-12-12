package daemon

import (
	"context"
	"encoding/json"
	"testing"
	"tg-cli/internal/chatref"
	"tg-cli/internal/rpc"
	"time"
)

type matrixTelegram struct {
	*fakeTelegram
	entered, proceed chan struct{}
}

func (f *matrixTelegram) wait()                                                 { close(f.entered); <-f.proceed }
func (f *matrixTelegram) SetAutoDelete(context.Context, chatref.Ref, int) error { f.wait(); return nil }
func (f *matrixTelegram) DraftSet(context.Context, chatref.Ref, rpc.DraftParams) (rpc.DraftWriteResult, error) {
	f.wait()
	return rpc.DraftWriteResult{}, nil
}
func (f *matrixTelegram) Typing(context.Context, chatref.Ref, rpc.TypingParams) (rpc.TypingResult, error) {
	f.wait()
	return rpc.TypingResult{}, nil
}
func (f *matrixTelegram) MarkRead(context.Context, chatref.Ref) (rpc.MarkReadResult, error) {
	f.wait()
	return rpc.MarkReadResult{}, nil
}
func (f *matrixTelegram) React(context.Context, chatref.Ref, rpc.ReactParams) (rpc.ReactResult, error) {
	f.wait()
	return rpc.ReactResult{}, nil
}
func (f *matrixTelegram) Pin(context.Context, chatref.Ref, rpc.PinParams) (rpc.PinResult, error) {
	f.wait()
	return rpc.PinResult{}, nil
}
func (f *matrixTelegram) Unpin(context.Context, chatref.Ref, rpc.UnpinParams) (rpc.PinResult, error) {
	f.wait()
	return rpc.PinResult{}, nil
}
func (f *matrixTelegram) ArchiveDialogs(context.Context, []chatref.Ref, bool) error {
	f.wait()
	return nil
}
func (f *matrixTelegram) PinDialog(context.Context, chatref.Ref, bool) error { f.wait(); return nil }
func (f *matrixTelegram) ChangeNotify(context.Context, chatref.Ref, rpc.NotifyParams) (rpc.NotifyResult, error) {
	f.wait()
	return rpc.NotifyResult{}, nil
}
func (f *matrixTelegram) OrderFolders(context.Context, []int, bool) error { f.wait(); return nil }
func (f *matrixTelegram) WriteFolder(context.Context, rpc.FolderWriteParams, string) (rpc.FolderWriteResult, error) {
	f.wait()
	return rpc.FolderWriteResult{ID: 2}, nil
}
func (f *matrixTelegram) Sessions(context.Context) (rpc.SessionsResult, error) {
	return rpc.SessionsResult{Sessions: []rpc.Session{{Hash: 123}}}, nil
}
func (f *matrixTelegram) TerminateSession(context.Context, int64) error { f.wait(); return nil }
func (f *matrixTelegram) CreateChat(context.Context, rpc.ChatCreateParams) (rpc.ChatCreateResult, error) {
	f.wait()
	return rpc.ChatCreateResult{ID: 77}, nil
}
func (f *matrixTelegram) SetAccountField(context.Context, string, string, string, *chatref.Ref) (bool, error) {
	f.wait()
	return true, nil
}
func (f *matrixTelegram) AccountPrivacySet(_ context.Context, p rpc.PrivacySetParams, _, _, _, _ []chatref.Ref) (rpc.PrivacyRules, error) {
	f.wait()
	return rpc.PrivacyRules{Key: p.Key, Default: p.Default}, nil
}
func (f *matrixTelegram) InlineQuery(context.Context, chatref.Ref, chatref.Ref, rpc.InlineQueryParams) (rpc.InlineQueryResult, error) {
	f.wait()
	return rpc.InlineQueryResult{QueryID: "1"}, nil
}
func (f *matrixTelegram) Resolve(ctx context.Context, ref chatref.Ref) (rpc.Chat, error) {
	if ref.Kind == chatref.Username && ref.Username == "testbot" {
		return rpc.Chat{ID: 88, Type: "bot", Username: "testbot"}, nil
	}
	return f.fakeTelegram.Resolve(ctx, ref)
}
func TestWriteRevocationMatrix(t *testing.T) {
	silent := true
	title := "Folder"
	rules := "groups"
	none := "none"
	cases := []struct {
		name, key string
		run       func(*daemon) (any, error)
	}{
		{"auto-delete", "write", func(d *daemon) (any, error) {
			return d.chatAutoDelete(t.Context(), params(t, rpc.AutoDeleteParams{Chat: "77", Period: "1d"}))
		}},
		{"draft-set", "write", func(d *daemon) (any, error) {
			return d.draftSet(t.Context(), params(t, rpc.DraftParams{Chat: "77", Text: "hello"}))
		}},
		{"draft-clear", "write", func(d *daemon) (any, error) { return d.draftClear(t.Context(), params(t, rpc.DraftParams{Chat: "77"})) }},
		{"typing", "write", func(d *daemon) (any, error) {
			return d.chatTyping(t.Context(), params(t, rpc.TypingParams{Chat: "77", Action: "typing"}))
		}},
		{"mark-read", "write", func(d *daemon) (any, error) {
			return d.chatMarkRead(t.Context(), params(t, rpc.MarkReadParams{Chat: "77"}))
		}},
		{"react", "write", func(d *daemon) (any, error) {
			return d.messageReact(t.Context(), params(t, rpc.ReactParams{Chat: "77", ID: 1, Emoji: "👍"}))
		}},
		{"pin", "write", func(d *daemon) (any, error) {
			return d.messagePin(t.Context(), params(t, rpc.PinParams{Chat: "77", ID: 1}))
		}},
		{"unpin", "write", func(d *daemon) (any, error) {
			return d.messageUnpin(t.Context(), params(t, rpc.UnpinParams{Chat: "77", ID: 1}))
		}},
		{"dialog", "dialogs", func(d *daemon) (any, error) {
			return d.changeDialog(t.Context(), params(t, rpc.DialogParams{Chats: []string{"77"}}), "archive")
		}},
		{"dialog-pin", "dialogs", func(d *daemon) (any, error) {
			return d.changeDialog(t.Context(), params(t, rpc.DialogParams{Chats: []string{"77"}}), "pin")
		}},
		{"notify", "dialogs", func(d *daemon) (any, error) {
			return d.changeNotify(t.Context(), params(t, rpc.NotifyParams{Chat: "77", Silent: &silent}))
		}},
		{"folder-order", "dialogs", func(d *daemon) (any, error) {
			return d.folderOrder(t.Context(), params(t, rpc.FolderOrderParams{IDs: []int{2}}))
		}},
		{"folder-write", "dialogs", func(d *daemon) (any, error) {
			return d.folderWrite(t.Context(), params(t, rpc.FolderWriteParams{Title: &title, Rules: &rules}), "create")
		}},
		{"session", "sessions", func(d *daemon) (any, error) {
			return d.terminateSession(t.Context(), params(t, rpc.TerminateParams{ID: sessionID(123), Yes: true}))
		}},
		{"create", "create", func(d *daemon) (any, error) {
			return d.chatAdmin(t.Context(), "create", params(t, adminParams{Title: &title, Type: "channel"}))
		}},
		{"profile", "profile", func(d *daemon) (any, error) {
			return d.accountSet(t.Context(), params(t, rpc.AccountSetParams{Birthday: &none}))
		}},
		{"privacy", "profile", func(d *daemon) (any, error) {
			return d.accountPrivacySet(t.Context(), params(t, rpc.PrivacySetParams{Key: "last-seen", Default: "nobody", Yes: true}))
		}},
		{"inline", "write", func(d *daemon) (any, error) {
			return d.messageInlineQuery(t.Context(), params(t, rpc.InlineQueryParams{Chat: "77", Bot: "@testbot"}))
		}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			d, base, db, _ := accessTestDaemon(t)
			d.opts.Access = nil
			values := map[string]json.RawMessage{"access.write": []byte(`[77]`), "access.dialogs": []byte(`true`), "access.sessions": []byte(`true`), "access.create": []byte(`true`), "access.profile": []byte(`true`)}
			if err := db.SetSettings(t.Context(), values); err != nil {
				t.Fatal(err)
			}
			d.refreshAccess(t.Context())
			d.ownerSecrets = NewOwnerSecrets(db)
			const phrase = "audit owner phrase"
			if err := d.ownerSecrets.Init(t.Context(), phrase); err != nil {
				t.Fatal(err)
			}
			f := &matrixTelegram{fakeTelegram: base, entered: make(chan struct{}), proceed: make(chan struct{})}
			d.opts.Telegram = f
			done := make(chan error, 1)
			go func() { _, err := tc.run(d); done <- err }()
			select {
			case <-f.entered:
			case err := <-done:
				t.Fatalf("call before Telegram: %v", err)
			case <-time.After(5 * time.Second):
				t.Fatal("call did not start")
			}
			value := []byte(`false`)
			if tc.key == "write" {
				value = []byte(`[]`)
			}
			revoke := make(chan error, 1)
			go func() {
				_, err := d.settingsWrite(context.Background(), "access."+tc.key, phrase, "set", value, nil)
				revoke <- err
			}()
			select {
			case err := <-revoke:
				close(f.proceed)
				<-done
				t.Fatalf("revocation completed during call: %v", err)
			case <-time.After(500 * time.Millisecond):
			}
			close(f.proceed)
			if err := <-done; err != nil {
				t.Fatalf("call: %v", err)
			}
			if err := <-revoke; err != nil {
				t.Fatal(err)
			}
			if _, err := tc.run(d); err == nil {
				t.Fatal("call allowed after revocation")
			} else {
				settingsCode(t, err, rpc.CodeWriteDisabled)
			}
		})
	}
}
