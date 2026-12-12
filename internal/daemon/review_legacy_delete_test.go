package daemon

import (
	"encoding/json"
	"testing"
	"tg-cli/internal/rpc"
	"tg-cli/internal/store"
	"time"
)

func TestReviewLegacyDeleteDoesNotExposeUnknownIDs(t *testing.T) {
	d, _, db, path := accessTestDaemon(t)
	d.saveMessages(t.Context(), "test", []rpc.Message{testMessage(9, 1, "known")})
	// Old binaries stored an account-scoped deletion verbatim. ID 1234 can
	// belong to a chat with no locally cached messages.
	_, _, err := db.AddEvent(t.Context(), store.Event{Type: rpc.EventMessageDelete, CreatedAt: time.Now(), Payload: []byte(`{"ids":[9,1234]}`), DedupKey: "legacy"})
	if err != nil {
		t.Fatal(err)
	}
	writeAccess(t, path, `{"allow":[1]}`)
	plan, err := d.replayEvents(t.Context(), rpc.SubscribeParams{After: "0.0.0.0"})
	if err != nil {
		t.Fatal(err)
	}
	for _, event := range plan.Events {
		var data rpc.MessageDeleteData
		if err := json.Unmarshal(event.Data, &data); err != nil {
			t.Fatal(err)
		}
		for _, id := range data.IDs {
			if id == 1234 {
				t.Fatalf("replay leaks unknown potentially closed-chat ID under allow:[1]: %s", event.Data)
			}
		}
	}
}
