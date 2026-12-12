package fileroot

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func TestOpenRejectsFIFOSwappedAfterStat(t *testing.T) {
	root := t.TempDir()
	path := filepath.Join(root, "file")
	if err := os.WriteFile(path, []byte("ok"), 0600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		f, _, err := open([]string{root}, path, 100, func(p string) (*os.File, error) {
			if err := os.Remove(p); err != nil {
				return nil, err
			}
			if err := syscall.Mkfifo(p, 0600); err != nil {
				return nil, err
			}
			return os.OpenFile(p, os.O_RDONLY|syscall.O_NONBLOCK, 0)
		})
		if f != nil {
			_ = f.Close()
		}
		done <- err
	}()
	select {
	case err := <-done:
		if !errors.Is(err, ErrNotRegular) {
			t.Fatalf("got %v, want ErrNotRegular", err)
		}
	case <-time.After(time.Second):
		t.Fatal("open blocked on FIFO")
	}
}

func TestProductionOpenRejectsSwappedFIFOWithoutBlocking(t *testing.T) {
	root := t.TempDir()
	path := filepath.Join(root, "file")
	if err := os.WriteFile(path, []byte("ok"), 0600); err != nil {
		t.Fatal(err)
	}
	afterStatHook = func(p string) {
		if err := os.Remove(p); err != nil {
			panic(err)
		}
		if err := syscall.Mkfifo(p, 0600); err != nil {
			panic(err)
		}
	}
	defer func() { afterStatHook = nil }()
	done := make(chan error, 1)
	go func() {
		f, _, err := Open([]string{root}, path, 100)
		if f != nil {
			_ = f.Close()
		}
		done <- err
	}()
	select {
	case err := <-done:
		if !errors.Is(err, ErrNotRegular) {
			t.Fatalf("got %v, want ErrNotRegular", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("production opener blocked on FIFO")
	}
}
