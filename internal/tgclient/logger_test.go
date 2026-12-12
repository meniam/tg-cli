package tgclient

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"strings"
	"testing"

	"github.com/gotd/log"
)

func TestGotdLoggerFiltersLevelsAndData(t *testing.T) {
	var b bytes.Buffer
	l := &gotdLogger{logger: slog.New(slog.NewTextHandler(&b, &slog.HandlerOptions{Level: slog.LevelDebug}))}
	ctx := context.Background()
	l.Log(ctx, log.LevelInfo, "hidden")
	l.Log(ctx, log.LevelError, "SetPts error", log.Error(errors.New("database is locked")), log.String("message", "private text"))
	if s := b.String(); strings.Contains(s, "hidden") || strings.Contains(s, "private text") || !strings.Contains(s, "SetPts error") || !strings.Contains(s, "database is locked") {
		t.Fatalf("log: %s", s)
	}
}
