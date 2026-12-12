package daemon

import (
	"os"
	"path/filepath"
	"testing"
)

func TestJournalSurvivesFailedRotation(t *testing.T) {
	path := filepath.Join(t.TempDir(), "daemon.log")
	j, err := openJournal(path, 3)
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	if _, err = j.Write([]byte("old")); err != nil {
		t.Fatal(err)
	}
	if err = os.Mkdir(path+".3", 0700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(path+".3", "keep"), []byte("x"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = j.Write([]byte("a")); err == nil {
		t.Fatal("expected rotation error")
	}
	if _, err = j.Write([]byte("b")); err != nil {
		t.Fatalf("write after failed rotation: %v", err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if string(data) != "oldb" {
		t.Fatalf("journal = %q", data)
	}
}
