package main

import (
	"context"
	"encoding/json"
	"path/filepath"
	"testing"
)

func TestStateKVUsesProfileDatabase(t *testing.T) {
	path := filepath.Join(t.TempDir(), "store.db")
	kv := &stateKV{path: path}
	ctx := context.Background()
	if value, found, err := kv.Get(ctx, "updates.state.42"); err != nil || found || value != nil {
		t.Errorf("missing value: %s %v %v", value, found, err)
	}
	if err := kv.Set(ctx, "updates.state.42", json.RawMessage(`{"Pts":7}`)); err != nil {
		t.Fatal(err)
	}
	if err := kv.Close(); err != nil {
		t.Fatal(err)
	}
	value, found, err := kv.Get(ctx, "updates.state.42")
	if err != nil || !found || string(value) != `{"Pts":7}` {
		t.Errorf("reopened value: %s %v %v", value, found, err)
	}
	if err := kv.Close(); err != nil {
		t.Fatal(err)
	}
}

func TestChannelCheckpointIsAtomicAndSurvivesReopen(t *testing.T) {
	kv := &stateKV{path: filepath.Join(t.TempDir(), "store.db")}
	defer kv.Close()
	ctx := t.Context()
	const index = "updates.channels.42"
	const key = "updates.channel.42.8"
	if err := kv.Set(ctx, index, json.RawMessage(`{"7":11,"8":15}`)); err != nil {
		t.Fatal(err)
	}
	if err := kv.SetChannelCheckpoint(ctx, key, index, 8, 17); err != nil {
		t.Fatal(err)
	}
	if err := kv.Close(); err != nil {
		t.Fatal(err)
	}
	raw, ok, err := kv.Get(ctx, index)
	var got map[int64]int
	if err != nil || !ok || json.Unmarshal(raw, &got) != nil || len(got) != 2 || got[7] != 11 || got[8] != 17 {
		t.Fatalf("reopened index=%s err=%v", raw, err)
	}
	if err := kv.Set(ctx, index, json.RawMessage("[]")); err != nil {
		t.Fatal(err)
	}
	if err := kv.SetChannelCheckpoint(ctx, key, index, 8, 18); err == nil {
		t.Fatal("accepted corrupt channel index")
	}
	if raw, ok, err := kv.Get(ctx, key); err != nil || !ok || string(raw) != "17" {
		t.Fatalf("partially committed checkpoint=%s err=%v", raw, err)
	}
}
