package rpc

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestUnreadResponsesFreeSlots(t *testing.T) {
	s := NewServer(nil)
	s.responseTimeout = 100 * time.Millisecond
	defer s.Close()
	s.Handle("large", func(context.Context, json.RawMessage) (any, error) { return strings.Repeat("x", 900<<10), nil })
	s.Handle("ping", func(context.Context, json.RawMessage) (any, error) { return "pong", nil })
	for i := 0; i < 2; i++ {
		client, server := net.Pipe()
		t.Cleanup(func() { _ = client.Close() })
		go s.ServeConn(server)
		for j := 0; j < 8; j++ {
			if _, err := fmt.Fprintf(client, "{\"jsonrpc\":\"2.0\",\"id\":%d,\"method\":\"large\"}\n", j); err != nil {
				t.Fatal(err)
			}
		}
	}
	deadline := time.Now().Add(2 * time.Second)
	for s.Active() != 16 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if s.Active() != 16 {
		t.Fatalf("active = %d, want 16", s.Active())
	}
	time.Sleep(250 * time.Millisecond)
	client, server := net.Pipe()
	defer client.Close()
	go s.ServeConn(server)
	_ = client.SetDeadline(time.Now().Add(time.Second))
	if _, err := fmt.Fprintln(client, `{"jsonrpc":"2.0","id":1,"method":"ping"}`); err != nil {
		t.Fatal(err)
	}
	var resp Response
	if err := json.NewDecoder(bufio.NewReader(client)).Decode(&resp); err != nil {
		t.Fatal(err)
	}
	if resp.Error != nil {
		t.Fatalf("ping: %v", resp.Error)
	}
}

type onceFailListener struct {
	net.Listener
	failed bool
}

func (l *onceFailListener) Accept() (net.Conn, error) {
	if !l.failed {
		l.failed = true
		return nil, syscall.EMFILE
	}
	return l.Listener.Accept()
}

func TestAcceptErrorDoesNotStopServe(t *testing.T) {
	l, err := net.Listen("unix", filepath.Join(t.TempDir(), "rpc.sock"))
	if err != nil {
		t.Fatal(err)
	}
	s := NewServer(nil)
	defer s.Close()
	done := make(chan error, 1)
	go func() { done <- s.Serve(&onceFailListener{Listener: l}) }()
	c, err := net.Dial("unix", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	_ = c.SetDeadline(time.Now().Add(time.Second))
	if _, err = fmt.Fprintln(c, `{"jsonrpc":"2.0","id":1,"method":"unknown"}`); err != nil {
		t.Fatal(err)
	}
	var resp Response
	if err = json.NewDecoder(c).Decode(&resp); err != nil {
		select {
		case serveErr := <-done:
			t.Fatalf("Serve stopped: %v", serveErr)
		default:
			t.Fatal(err)
		}
	}
}

func TestConnectionLimit(t *testing.T) {
	s := NewServer(nil)
	defer s.Close()
	l, err := net.Listen("unix", filepath.Join(t.TempDir(), "rpc.sock"))
	if err != nil {
		t.Fatal(err)
	}
	go s.Serve(l)
	for i := 0; i < 64; i++ {
		c, err := net.Dial("unix", l.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
	}
	deadline := time.Now().Add(time.Second)
	for {
		s.mu.Lock()
		n := len(s.conns)
		s.mu.Unlock()
		if n == 64 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("connections = %d", n)
		}
		time.Sleep(time.Millisecond)
	}
	c, err := net.Dial("unix", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	_ = c.SetReadDeadline(time.Now().Add(200 * time.Millisecond))
	var resp Response
	if err = json.NewDecoder(c).Decode(&resp); err != nil {
		t.Fatal(err)
	}
	if resp.Error == nil || resp.Error.Code != CodeBusy {
		t.Fatalf("response = %+v", resp)
	}
}
