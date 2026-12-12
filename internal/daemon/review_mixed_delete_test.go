package daemon

import (
	"testing"
	"tg-cli/internal/rpc"
)

func TestReviewMixedKnownUnknownDelete(t *testing.T) {
	d, _, db, path := accessTestDaemon(t)
	writeAccess(t, path, `{"allow":[1]}`)
	d.saveMessages(t.Context(), "test", []rpc.Message{testMessage(9, 1, "known")})
	d.handleEvent(testEvent(t, rpc.EventMessageDelete, nil, rpc.MessageDeleteData{IDs: []int{9, 1234}}, "del:0:9,1234"))
	got, err := db.GetMessage(t.Context(), 1, 9)
	if err != nil {
		t.Fatal(err)
	}
	if got.DeletedAt == nil {
		t.Fatal("known visible message 1/9 remains undeleted because another deleted ID was not cached")
	}
}
