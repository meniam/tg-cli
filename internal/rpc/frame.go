package rpc

import (
	"bufio"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"sync"
	"time"
)

// MaxFrameSize is the largest accepted message, matching the installed tg.
const MaxFrameSize = 1 << 20

// ErrFrameTooLarge is returned when a line exceeds MaxFrameSize.
var ErrFrameTooLarge = errors.New("rpc: frame exceeds 1 MiB")

type frameReader struct {
	r    *bufio.Reader
	conn net.Conn
}

func newFrameReader(r io.Reader) *frameReader {
	return &frameReader{r: bufio.NewReaderSize(r, 4*1024)}
}

const frameReadTimeout = 30 * time.Second

// next returns the next non-empty line. The slice is valid until the next call.
func (f *frameReader) next() ([]byte, error) {
	for {
		if f.conn != nil {
			if _, err := f.r.Peek(1); err != nil {
				return nil, err
			}
			if err := f.conn.SetReadDeadline(time.Now().Add(frameReadTimeout)); err != nil {
				return nil, err
			}
		}
		var line []byte
		for {
			part, err := f.r.ReadSlice('\n')
			if len(line)+len(part) > MaxFrameSize+1 {
				return nil, ErrFrameTooLarge
			}
			line = append(line, part...)
			if errors.Is(err, bufio.ErrBufferFull) {
				continue
			}
			if err != nil && !errors.Is(err, io.EOF) {
				return nil, err
			}
			if len(line) > 0 && line[len(line)-1] == '\n' {
				line = line[:len(line)-1]
			}
			if len(line) > MaxFrameSize {
				return nil, ErrFrameTooLarge
			}
			if len(line) > 0 && line[len(line)-1] == '\r' {
				line = line[:len(line)-1]
			}
			if len(line) > 0 {
				if f.conn != nil {
					_ = f.conn.SetReadDeadline(time.Time{})
				}
				return line, nil
			}
			if errors.Is(err, io.EOF) {
				return nil, io.EOF
			}
			if f.conn != nil {
				_ = f.conn.SetReadDeadline(time.Time{})
			}
			break
		}
	}
}

type frameWriter struct {
	once    sync.Once
	gate    chan struct{}
	w       io.Writer
	timeout time.Duration
}

const responseWriteTimeout = 10 * time.Second

func (f *frameWriter) write(v any) error {
	return f.writeWithTimeout(v, f.timeout)
}

// writeWithTimeout serializes both the frame and the connection write deadline.
func (f *frameWriter) writeWithTimeout(v any, timeout time.Duration) error {
	data, err := json.Marshal(v)
	if err != nil {
		return err
	}
	data = append(data, '\n')
	f.once.Do(func() { f.gate = make(chan struct{}, 1) })
	if timeout <= 0 {
		f.gate <- struct{}{}
		defer func() { <-f.gate }()
		_, err = f.w.Write(data)
		return err
	}
	deadline := time.Now().Add(timeout)
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case f.gate <- struct{}{}:
	case <-timer.C:
		return os.ErrDeadlineExceeded
	}
	defer func() { <-f.gate }()
	if timeout > 0 {
		if conn, ok := f.w.(net.Conn); ok {
			if err := conn.SetWriteDeadline(deadline); err != nil {
				return err
			}
			defer conn.SetWriteDeadline(time.Time{})
		}
	}
	_, err = f.w.Write(data)
	return err
}
