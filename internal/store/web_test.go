package store

import (
	"context"
	"testing"
)

func TestWebTopicsTitlesFromActions(t *testing.T) {
	db := openTestDB(t)
	_, err := db.write.Exec(`INSERT INTO messages(chat_id,id,date,topic_id,raw,first_seen_at,last_seen_at,deleted_at) VALUES
 (42,10,1,10,'{"action":{"_":"messageActionTopicCreate","title":"original"}}',1,1,NULL),
 (42,11,2,10,'{"action":{"_":"messageActionTopicEdit","title":"renamed"}}',1,1,NULL),
 (42,12,3,10,'{"action":{"_":"messageActionTopicEdit","title":"deleted"}}',1,1,1),
 (42,20,4,NULL,'{"action":{"_":"messageActionTopicCreate","title":"by id"}}',1,1,NULL),
 (42,21,5,20,'{}',1,1,NULL),
 (42,30,6,30,'{}',1,1,NULL)`)
	if err != nil {
		t.Fatal(err)
	}
	topics, err := db.WebTopics(context.Background(), 42)
	if err != nil {
		t.Fatal(err)
	}
	if len(topics) != 3 {
		t.Fatalf("got %d topics, want 3", len(topics))
	}
	want := map[int]string{10: "renamed", 20: "by id", 30: "Topic 30"}
	for _, topic := range topics {
		if topic.Title != want[topic.ID] {
			t.Errorf("topic %d title %q, want %q", topic.ID, topic.Title, want[topic.ID])
		}
	}
}
