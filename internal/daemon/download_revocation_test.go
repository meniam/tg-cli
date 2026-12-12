package daemon

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"testing"

	"tg-cli/internal/chatref"
	"tg-cli/internal/rpc"
)

type revokedDownloadTelegram struct {
	*fakeTelegram
	revoke func()
}

func (f *revokedDownloadTelegram) Download(_ context.Context, _ chatref.Ref, _ []int, visit func(rpc.DownloadedFile, func(io.Writer) error) error) (int64, []rpc.ItemError, error) {
	err := visit(rpc.DownloadedFile{MessageID: 1, Size: 3, MIME: "text/plain"}, func(w io.Writer) error { f.revoke(); _, err := w.Write([]byte("abc")); return err })
	return 77, nil, err
}
func TestDownloadStopsAfterRevocation(t *testing.T) {
	for _, tc := range []struct {
		name, key, value string
		code             int
	}{{"chat", "access.block", "[77]", rpc.CodeNotFound}, {"directory", "access.downloads", "[]", rpc.CodeWriteDisabled}} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			roots, _ := json.Marshal([]string{dir})
			d, base, db, _ := accessTestDaemon(t)
			d.opts.Access = nil
			if err := db.SetSettings(t.Context(), map[string]json.RawMessage{"access.downloads": roots}); err != nil {
				t.Fatal(err)
			}
			d.refreshAccess(t.Context())
			d.ownerSecrets = NewOwnerSecrets(db)
			const phrase = "audit owner phrase"
			if err := d.ownerSecrets.Init(t.Context(), phrase); err != nil {
				t.Fatal(err)
			}
			f := &revokedDownloadTelegram{fakeTelegram: base}
			d.opts.Telegram = f
			f.revoke = func() {
				if _, err := d.settingsWrite(t.Context(), tc.key, phrase, "set", []byte(tc.value), nil); err != nil {
					t.Fatal(err)
				}
			}
			result, err := d.messageDownload(t.Context(), params(t, rpc.DownloadParams{Chat: "77", IDs: []int{1}, Output: dir}))
			if err == nil {
				t.Fatalf("published after revoke: %+v", result)
			}
			settingsCode(t, err, tc.code)
			for _, name := range []string{"77_1.txt", ".77_1.txt.part"} {
				if _, err := os.Stat(filepath.Join(dir, name)); !os.IsNotExist(err) {
					t.Fatalf("file remains: %s: %v", name, err)
				}
			}
		})
	}
}
