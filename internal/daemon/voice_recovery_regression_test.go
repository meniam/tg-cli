package daemon

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"tg-cli/internal/store"
	"time"
)

func TestDisabledVoiceRecoversRunningOnStart(t *testing.T) {
	d, _, db, _ := accessTestDaemon(t)
	ctx := context.Background()
	d.opts.Paths.DatabaseDir = t.TempDir()
	dir := filepath.Join(d.opts.Paths.DatabaseDir, voiceTempDirName)
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "stale"), []byte("stale"), 0600); err != nil {
		t.Fatal(err)
	}
	_, err := db.EnqueueVoice(ctx, store.VoiceJob{ChatID: 42, MessageID: 1, Kind: store.VoiceKindVoice, Source: store.VoiceSourceIncoming, Priority: 10}, false)
	if err != nil {
		t.Fatal(err)
	}
	if _, ok, err := db.ClaimNextVoice(ctx, time.Now()); err != nil || !ok {
		t.Fatalf("claim: %v %v", ok, err)
	}
	d.opts.VoiceTranscription.Enabled = false
	d.startVoice(ctx)
	job, err := db.GetVoiceJob(ctx, 42, 1)
	if err != nil {
		t.Fatal(err)
	}
	if job.State != store.VoiceStateQueued {
		t.Errorf("startup leaves crashed job %s", job.State)
	}
	entries, err := os.ReadDir(dir)
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	if len(entries) != 0 {
		t.Errorf("temporary directory has %d entries", len(entries))
	}
	if d.voice.started {
		t.Error("worker started while disabled")
	}
}
