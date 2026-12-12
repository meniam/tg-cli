package exec

import (
	"slices"
	"testing"
)

func TestConvertSpecLimitsOutputSize(t *testing.T) {
	s := convertSpec("ffmpeg", "/tmp/input", "/tmp/output.wav", 0, 12345)
	i := slices.Index(s.args, "-fs")
	if i < 0 || i+1 >= len(s.args) || s.args[i+1] != "12345" {
		t.Fatalf("ffmpeg output has no size limit: %v", s.args)
	}
}
