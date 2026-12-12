package daemon

import (
	"testing"
	"tg-cli/internal/rpc"
)

func TestReviewFullChatListClearsReleasedUsername(t *testing.T) {
	d, _, db, _ := accessTestDaemon(t)
	d.saveChats(t.Context(), "chat.list", []rpc.Chat{{ID: 1, Type: "user", Title: "Person", Username: "oldname"}}, true)
	d.saveChats(t.Context(), "chat.list", []rpc.Chat{{ID: 1, Type: "user", Title: "Person", Username: ""}}, true)
	got, err := db.FindChatByUsername(t.Context(), "oldname")
	if err == nil {
		t.Fatalf("released username still resolves to old chat %d", got.ID)
	}
}
