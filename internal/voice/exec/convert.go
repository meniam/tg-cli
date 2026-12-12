package exec

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// convertStdoutLimit bounds ffmpeg stdout, which stays empty with -v error.
const convertStdoutLimit = 1 << 20

// Convert makes a 16 kHz mono PCM16 WAV from any media file with ffmpeg.
// in and out must be absolute (the program runs in another directory) and out
// must end in .wav. A timeout of zero or less means MinTimeout; the value is
// capped at MaxTimeout. The caller removes out.
func Convert(ctx context.Context, ffmpegPath, in, out string, timeout time.Duration, maxBytes int64) error {
	if ffmpegPath == "" {
		return errors.New("ffmpeg: path is empty")
	}
	if !filepath.IsAbs(in) || !filepath.IsAbs(out) {
		return errors.New("ffmpeg: input and output paths must be absolute")
	}
	if !strings.EqualFold(filepath.Ext(out), ".wav") {
		return errors.New("ffmpeg: output must be a .wav file")
	}
	if maxBytes <= 0 {
		return errors.New("ffmpeg: output size limit must be positive")
	}
	if _, err := run(ctx, convertSpec(ffmpegPath, in, out, timeout, maxBytes)); err != nil {
		return err
	}
	info, err := os.Stat(out)
	if err != nil {
		return fmt.Errorf("ffmpeg: no output file produced: %w", err)
	}
	if info.Size() == 0 {
		return errors.New("ffmpeg: output file is empty")
	}
	if info.Size() >= maxBytes {
		return errors.New("ffmpeg: output file reached the size limit")
	}
	return nil
}

// convertSpec is the fixed ffmpeg command line: no shell, audio only, mono,
// 16 kHz, PCM16 WAV. The environment is empty because ffmpeg needs none.
func convertSpec(ffmpegPath, in, out string, timeout time.Duration, maxBytes int64) spec {
	return spec{
		label: "ffmpeg",
		path:  ffmpegPath,
		args: []string{
			"-nostdin", "-v", "error", "-y",
			"-i", in,
			"-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
			"-fs", strconv.FormatInt(maxBytes, 10),
			out,
		},
		env:       nil,
		timeout:   timeout,
		maxStdout: convertStdoutLimit,
		scrub:     []string{in, out},
		classify:  classifyConvert,
	}
}

// noAudioMarker is the part of the ffmpeg error for a file with no audio stream:
// with -vn nothing is left to write, and ffmpeg ends with "Output file does not
// contain any stream" (older versions write "Output file #0 does not contain
// any stream"). ffprobe is not used: the text is the only signal this program
// run gives.
const noAudioMarker = "does not contain any stream"

// classifyConvert finds the one failure of ffmpeg that is not a fault: a file
// with no audio. Any other stderr stays a plain failure.
func classifyConvert(stderr string) error {
	if strings.Contains(strings.ToLower(stderr), noAudioMarker) {
		return ErrNoAudio
	}
	return nil
}
