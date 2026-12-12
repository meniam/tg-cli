package output

import (
	"bytes"
	"strings"
	"testing"
)

func TestHumanEscapesTerminalControls(t *testing.T) {
	payload := "\r\x1b[2K\x1b]52;c;dA==\x07\x7f\u009b"
	for _, paths := range [][]string{nil, {"text"}} {
		var out bytes.Buffer
		if err := HumanWithUntrusted(&out, SuccessData(map[string]any{"text": payload}), paths); err != nil {
			t.Fatal(err)
		}
		for _, r := range []rune{'\r', '\x1b', '\x07', '\x7f', '\u009b'} {
			if strings.ContainsRune(out.String(), r) {
				t.Errorf("raw control %U in %q", r, out.String())
			}
		}
		for _, want := range []string{`\x0d`, `\x1b`, `\x07`, `\x7f`, `\u009b`} {
			if !strings.Contains(out.String(), want) {
				t.Errorf("missing %s in %q", want, out.String())
			}
		}
	}
}

func TestHumanFramesUntrustedSubtree(t *testing.T) {
	var out bytes.Buffer
	data := map[string]any{"data": map[string]any{"names": map[string]any{"y0": "foreign graph label"}, "columns": []any{[]any{"value"}}}}
	if err := HumanWithUntrusted(&out, SuccessData(data), []string{"data"}); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "| foreign graph label") || !strings.Contains(out.String(), "| value") {
		t.Fatalf("unframed: %s", out.String())
	}
}
