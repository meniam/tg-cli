package tgclient

import (
	"context"
	"log/slog"

	"github.com/gotd/log"
	"tg-cli/internal/redact"
)

// gotdLogger omits arbitrary attributes, which can include Telegram data.
type gotdLogger struct{ logger *slog.Logger }

func (l *gotdLogger) Enabled(ctx context.Context, level log.Level) bool {
	return l != nil && l.logger != nil && level >= log.LevelWarn && l.logger.Enabled(ctx, slog.Level(level))
}
func (l *gotdLogger) Log(ctx context.Context, level log.Level, msg string, attrs ...log.Attr) {
	if !l.Enabled(ctx, level) {
		return
	}
	args := []any{}
	for _, attr := range attrs {
		if attr.Value.Kind() == log.KindError && attr.Value.Error() != nil {
			args = append(args, "err", redact.Text(attr.Value.Error().Error()))
		}
	}
	l.logger.Log(ctx, slog.Level(level), redact.Text(msg), args...)
}
