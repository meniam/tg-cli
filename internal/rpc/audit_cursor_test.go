package rpc

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"testing"
	"time"
)

func TestLaggedCursorDuringReplayKeepsAfter(t *testing.T) {
	a, b := net.Pipe()
	c := NewClient(a)
	defer c.Close()
	defer b.Close()
	go func() {
		fr := newFrameReader(b)
		line, e := fr.next()
		if e != nil {
			return
		}
		var req Request
		json.Unmarshal(line, &req)
		w := &frameWriter{w: b}
		w.write(Response{JSONRPC: Version, ID: req.ID, Result: json.RawMessage(`{"subscription_id":"s","cursor":"2000.0.0.0"}`)})
		for i := 1; i <= SubscriberQueueSize+1; i++ {
			p, _ := json.Marshal(Event{ID: fmt.Sprintf("%d.0.0.0", i), Type: EventMessageNew})
			if w.write(Request{JSONRPC: Version, Method: MethodEvent, Params: p}) != nil {
				return
			}
		}
	}()
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	n := 0
	_, err := c.SubscribeWithStart(ctx, SubscribeParams{After: "0.0.0.0"}, func(SubscribeResult) {
		select {
		case <-c.done:
		case <-ctx.Done():
		}
	}, func(Event) error { n++; return nil })
	var lag *LaggedError
	if !errors.As(err, &lag) {
		t.Fatal(err)
	}
	t.Logf("delivered=%d resume=%s", n, lag.Cursor)
	if lag.Cursor != "0.0.0.0" {
		t.Fatalf("undelivered replay skipped: resume=%s", lag.Cursor)
	}
}
func TestLaggedCursorIgnoresEphemeralEvents(t *testing.T) {
	a, b := net.Pipe()
	c := NewClient(a)
	defer c.Close()
	defer b.Close()
	entered, release := make(chan struct{}), make(chan struct{})
	go func() {
		fr := newFrameReader(b)
		line, e := fr.next()
		if e != nil {
			return
		}
		var req Request
		json.Unmarshal(line, &req)
		w := &frameWriter{w: b}
		w.write(Response{JSONRPC: Version, ID: req.ID, Result: json.RawMessage(`{"subscription_id":"s","cursor":"10.0.0.0"}`)})
		p, _ := json.Marshal(Event{Type: EventTyping})
		w.write(Request{JSONRPC: Version, Method: MethodEvent, Params: p})
		<-entered
		for i := 1; i <= SubscriberQueueSize+1; i++ {
			p, _ := json.Marshal(Event{ID: fmt.Sprintf("%d.0.0.0", 10+i), Type: EventMessageNew})
			if w.write(Request{JSONRPC: Version, Method: MethodEvent, Params: p}) != nil {
				return
			}
		}
		<-c.done
		close(release)
	}()
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	_, err := c.Subscribe(ctx, SubscribeParams{}, func(Event) error { close(entered); <-release; return nil })
	var lag *LaggedError
	if !errors.As(err, &lag) {
		t.Fatal(err)
	}
	if lag.Cursor != "10.0.0.0" {
		t.Fatalf("durable cursor erased: %q", lag.Cursor)
	}
}
