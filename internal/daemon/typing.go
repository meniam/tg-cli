package daemon

import (
	"context"
	"encoding/json"
	"tg-cli/internal/rpc"
)

func (d *daemon) chatTyping(ctx context.Context, raw json.RawMessage) (any, error) {
	var p rpc.TypingParams
	if err := decodeParams(raw, &p); err != nil {
		return nil, err
	}
	if err := rpc.ValidateTypingParams(p); err != nil {
		return nil, err
	}
	ref, id, err := d.writeReference(ctx, p.Chat, true)
	if err != nil {
		return nil, err
	}
	if p.DryRun {
		return rpc.TypingResult{ChatID: id, Action: p.Action, DryRun: true}, nil
	}
	releaseAccess, err := d.lockChatWrite(id)
	if err != nil {
		return nil, err
	}
	result, err := d.telegram(ctx).Typing(ctx, ref, p)
	releaseAccess()
	if err != nil {
		return nil, err
	}
	result.ChatID = id
	return result, nil
}
