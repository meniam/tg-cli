package rpc

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net"
	"testing"
	"time"
)

func TestPartialWriteClosesConnection(t *testing.T) {
	a, b := net.Pipe()
	c := NewClient(a)
	defer c.Close()
	defer b.Close()
	read := make(chan struct{})
	go func() { _, _ = io.ReadFull(b, make([]byte, 24)); close(read); <-c.done }()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	err := c.Call(ctx, "slow", bytes.Repeat([]byte("x"), 10000), nil)
	cancel()
	<-read
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("first call: %v", err)
	}
	ctx2, cancel2 := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel2()
	err = c.Call(ctx2, "ping", nil, nil)
	if err == nil || errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("connection remained usable or blocked: %v", err)
	}
}
