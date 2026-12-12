package tgclient

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/gotd/td/bin"
	"github.com/gotd/td/tg"
	"tg-cli/internal/rpc"
)

func auditLargeMessages() []tg.MessageClass {
	out := make([]tg.MessageClass, 100)
	for i := range out {
		m := testRawMessage(42, 100-i).(*tg.Message)
		m.Message = strings.Repeat("界", 4096)
		out[i] = m
	}
	return out
}

func TestSearchPageFitsByteBudget(t *testing.T) {
	api := tg.NewClient(writeInvoker(func(_ context.Context, _ bin.Encoder, out bin.Decoder) error {
		return respond(out, &tg.MessagesMessages{Messages: auditLargeMessages()})
	}))
	result, err := searchMessagesAPI(context.Background(), api, &tg.InputPeerChat{ChatID: 42}, rpc.Chat{ID: -42}, "x", &tg.InputMessagesFilterEmpty{}, 100, 0)
	if err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(result)
	if len(data) > 768<<10 || result.NextCursor == "" {
		t.Fatalf("size=%d cursor=%q", len(data), result.NextCursor)
	}
	cursor, err := decodeCursor(result.NextCursor, -42)
	if err != nil || cursor != result.Messages[len(result.Messages)-1].ID {
		t.Fatalf("cursor=%d err=%v", cursor, err)
	}
}

func TestContextKeepsCenterWithinBudget(t *testing.T) {
	api := tg.NewClient(writeInvoker(func(_ context.Context, _ bin.Encoder, out bin.Decoder) error {
		return respond(out, &tg.MessagesMessages{Messages: auditLargeMessages()})
	}))
	result, err := contextAPI(context.Background(), api, &tg.InputPeerChat{ChatID: 42}, rpc.Chat{ID: -42}, rpc.ContextParams{ID: 50, Before: 50, After: 50})
	if err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(result)
	var fields map[string]any
	_ = json.Unmarshal(data, &fields)
	found := false
	for _, m := range result.Messages {
		if m.ID == 50 {
			found = true
		}
	}
	if len(data) > 768<<10 || !found || fields["truncated"] != true {
		t.Fatalf("size=%d center=%v truncated=%v", len(data), found, fields["truncated"])
	}
}
