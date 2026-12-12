package rpc

import "time"

// MethodTimeouts contains daemon deadlines for long-running RPC methods.
var MethodTimeouts = map[string]time.Duration{
	MethodMessageSendMedia:        600 * time.Second,
	MethodMessageEditMedia:        600 * time.Second,
	MethodMessageForward:          600 * time.Second,
	MethodMessageScheduledSendNow: 600 * time.Second,
	MethodMessageDownload:         600 * time.Second,
	MethodMessageExportMonth:      600 * time.Second,
	MethodMessageExportVerify:     600 * time.Second,
	MethodMessageTranscribe:       630 * time.Second,
}

// SetLongMethodTimeouts registers deadlines after all handlers are installed.
func (s *Server) SetLongMethodTimeouts() {
	for method, timeout := range MethodTimeouts {
		s.SetMethodTimeout(method, timeout)
	}
}

// CLITimeout leaves time for the daemon to return its timeout error.
func CLITimeout(method string, def time.Duration) time.Duration {
	if timeout, ok := MethodTimeouts[method]; ok {
		return timeout + 30*time.Second
	}
	return def
}
