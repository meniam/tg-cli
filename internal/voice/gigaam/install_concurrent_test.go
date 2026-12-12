package gigaam

import (
	"context"
	"io"
	"net/http"
	"os"
	"strings"
	"testing"
)

type installTestTransport struct{}

func (installTestTransport) RoundTrip(*http.Request) (*http.Response, error) {
	return &http.Response{StatusCode: 200, ContentLength: 3, Body: io.NopCloser(strings.NewReader("abc"))}, nil
}
func TestSecondInstallDoesNotTouchActiveRun(t *testing.T) {
	p := pathsFromRoot(t.TempDir())
	a := Artifact{Component: ComponentVAD, URL: "https://example.invalid/vad", Size: 3, SHA256: sum([]byte("abc"))}
	var second error
	called := false
	first := Install(context.Background(), Options{Paths: p, Artifacts: []Artifact{a}, HTTPClient: &http.Client{Transport: installTestTransport{}}, Progress: func(step string, _ int64) {
		if step == ComponentVAD+":verify" {
			called = true
			second = Install(context.Background(), Options{Paths: p, Artifacts: []Artifact{}})
		}
	}})
	if !called {
		t.Fatal("verification not reached")
	}
	if second == nil || !strings.Contains(second.Error(), "another voice install is running") {
		t.Errorf("second install: %v", second)
	}
	if first != nil {
		t.Fatalf("first install: %v", first)
	}
	b, err := os.ReadFile(p.VAD)
	if err != nil || string(b) != "abc" {
		t.Fatalf("VAD: %q, %v", b, err)
	}
}
