package tgclient

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"testing/synctest"
)

type busyError struct{}

func (busyError) Error() string { return "busy" }
func (busyError) Code() int     { return 5 }

type busyKV struct {
	calls int
	err   error
}

func (k *busyKV) Get(context.Context, string) (json.RawMessage, bool, error) { return nil, false, nil }
func (k *busyKV) Set(context.Context, string, json.RawMessage) error {
	k.calls++
	if k.calls < 3 {
		return k.err
	}
	return nil
}

func TestUpdateStateRetriesOnlyBusy(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		k := &busyKV{err: busyError{}}
		s := &updateStateStorage{kv: k}
		if err := s.set(context.Background(), "x", json.RawMessage(`{}`)); err != nil || k.calls != 3 {
			t.Fatalf("busy: calls=%d err=%v", k.calls, err)
		}
		k = &busyKV{err: errors.New("other")}
		s.kv = k
		if err := s.set(context.Background(), "x", json.RawMessage(`{}`)); err == nil || k.calls != 1 {
			t.Fatalf("other: calls=%d err=%v", k.calls, err)
		}
	})
}
