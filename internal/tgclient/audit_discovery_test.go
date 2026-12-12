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
	found := false
	for _, m := range result.Messages {
		if m.ID == 50 {
			found = true
		}
	}
	if len(data) > 768<<10 || !found || !result.Truncated {
		t.Fatalf("size=%d center=%v truncated=%v", len(data), found, result.Truncated)
	}
}

func TestCommentsPageFitsByteBudget(t *testing.T) {
	api := tg.NewClient(writeInvoker(func(_ context.Context, _ bin.Encoder, out bin.Decoder) error {
		return respond(out, &tg.MessagesMessages{Messages: auditLargeMessages()})
	}))
	result, err := commentsAPI(context.Background(), api, &tg.InputPeerChannel{ChannelID: 42}, rpc.Chat{ID: -42}, 1, 100, 0)
	if err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(result)
	if len(data) > 768<<10 || result.NextCursor == "" {
		t.Fatalf("size=%d cursor=%q", len(data), result.NextCursor)
	}
	offset, err := decodeCursor(result.NextCursor, -42)
	if err != nil || offset != result.Messages[len(result.Messages)-1].ID {
		t.Fatalf("offset=%d err=%v", offset, err)
	}
}

func TestPublicSearchPageFitsByteBudgetAndContinues(t *testing.T) {
	messages := auditLargeMessages()
	api := tg.NewClient(writeInvoker(func(_ context.Context, input bin.Encoder, out bin.Decoder) error {
		req := input.(*tg.MessagesSearchGlobalRequest)
		var page []tg.MessageClass
		for _, raw := range messages {
			if req.OffsetID == 0 || raw.(*tg.Message).ID < req.OffsetID {
				page = append(page, raw)
			}
		}
		return respond(out, &tg.MessagesMessagesSlice{Count: 100, Messages: page})
	}))
	var cursor publicCursor
	var ids []int
	for page := 0; page < 4; page++ {
		result, err := searchPublicAPI(context.Background(), api, "x", 100, cursor)
		if err != nil {
			t.Fatal(err)
		}
		data, _ := json.Marshal(result)
		if len(data) > 768<<10 {
			t.Fatalf("page %d: size=%d", page, len(data))
		}
		if page == 0 && (len(result.Hits) >= 100 || result.NextCursor == "") {
			t.Fatalf("first page was not shortened: hits=%d cursor=%q", len(result.Hits), result.NextCursor)
		}
		for _, hit := range result.Hits {
			ids = append(ids, hit.Message.ID)
		}
		if result.NextCursor == "" {
			break
		}
		cursor, err = decodePublicCursor(result.NextCursor, "x")
		if err != nil {
			t.Fatal(err)
		}
		if cursor.ID != ids[len(ids)-1] {
			t.Fatalf("cursor=%d last=%d", cursor.ID, ids[len(ids)-1])
		}
	}
	if len(ids) != 100 {
		t.Fatalf("got %d hits, want 100", len(ids))
	}
	for i, id := range ids {
		if id != 100-i {
			t.Fatalf("hit %d = %d, want %d", i, id, 100-i)
		}
	}
}
