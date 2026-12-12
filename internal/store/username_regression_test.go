package store

import (
	"context"
	"testing"
)

func TestUsernameMovesToNewOwner(t *testing.T) {
	db := openTestDB(t)
	ctx := context.Background()
	name, empty := "sharedname", ""
	if err := db.UpsertChats(ctx, []Chat{{ID: 1, Type: "user", Title: "Old", Username: &name}}); err != nil {
		t.Fatal(err)
	}
	if err := db.UpsertChats(ctx, []Chat{{ID: 1, Type: "user", Username: &empty}, {ID: 2, Type: "user", Title: "New", Username: &name}}); err != nil {
		t.Fatal(err)
	}
	got, err := db.FindChatByUsername(ctx, name)
	if err != nil {
		t.Fatal(err)
	}
	if got.ID != 2 {
		t.Fatalf("username resolves to %d, want 2", got.ID)
	}
}
func TestUsernameNewOwnerWithoutClear(t *testing.T) {
	db := openTestDB(t)
	ctx := context.Background()
	name := "sharedname"
	upper := "SHAREDNAME"
	if err := db.UpsertChats(ctx, []Chat{{ID: 1, Type: "user", Title: "Old", Username: &name}, {ID: 2, Type: "user", Title: "New", Username: &upper}}); err != nil {
		t.Fatal(err)
	}
	old, err := db.GetChat(ctx, 1)
	if err != nil {
		t.Fatal(err)
	}
	if old.Username != nil && *old.Username != "" {
		t.Fatalf("old owner retains username %q", *old.Username)
	}
}
