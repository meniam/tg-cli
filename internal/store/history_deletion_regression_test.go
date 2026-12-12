package store

import (
	"context"
	"testing"
)

func TestStaleHistoryPageKeepsDeletion(t *testing.T) {
	db := openTestDB(t)
	ctx := context.Background()
	msg := Message{ChatID: 42, ID: 7, Date: 100, Text: "original", Raw: raw(`{}`)}
	if err := db.UpsertMessages(ctx, []Message{msg}); err != nil {
		t.Fatal(err)
	}
	if _, err := db.MarkMessagesDeleted(ctx, 42, []int{7}); err != nil {
		t.Fatal(err)
	}
	msg.Text = "stale"
	if _, err := db.SaveHistoryPage(ctx, 42, []Message{msg}, nil, false, GapPass{}); err != nil {
		t.Fatal(err)
	}
	got, err := db.GetMessage(ctx, 42, 7)
	if err != nil {
		t.Fatal(err)
	}
	if got.DeletedAt == nil || got.Text != "original" {
		t.Fatalf("stale page changed deleted message: %+v", got)
	}
}
