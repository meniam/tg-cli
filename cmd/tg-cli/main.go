// Command tg is a console client for a personal Telegram account. The binary is
// installed as "tg"; the module and this directory keep the working name
// "tg-cli". This file only wires the pieces together.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/signal"
	"sync"
	"syscall"

	"tg-cli/internal/chatref"
	"tg-cli/internal/cli"
	"tg-cli/internal/daemon"
	"tg-cli/internal/store"
	"tg-cli/internal/tgclient"
)

// stateKV opens the profile database only after the daemon owns its lock.
// It uses a separate pool because the Telegram client is assembled before Run
// opens the Daemon's database; both pools belong to the same process.
type stateKV struct {
	mu   sync.Mutex
	path string
	db   *store.DB
}

func (s *stateKV) open() (*store.DB, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.db == nil {
		db, err := store.Open(s.path)
		if err != nil {
			return nil, err
		}
		s.db = db
	}
	return s.db, nil
}
func (s *stateKV) Get(ctx context.Context, key string) (json.RawMessage, bool, error) {
	db, err := s.open()
	if err != nil {
		return nil, false, err
	}
	return db.GetAccountState(ctx, key)
}
func (s *stateKV) Set(ctx context.Context, key string, value json.RawMessage) error {
	db, err := s.open()
	if err != nil {
		return err
	}
	return db.SetAccountState(ctx, key, value)
}
func (s *stateKV) SetChannelCheckpoint(ctx context.Context, key, index string, channelID int64, pts int) error {
	db, err := s.open()
	if err != nil {
		return err
	}
	return db.SetChannelCheckpoint(ctx, key, index, channelID, pts)
}

func (s *stateKV) Close() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.db == nil {
		return nil
	}
	err := s.db.Close()
	s.db = nil
	return err
}

type managedTelegram struct {
	*tgclient.Client
	state *stateKV
}

// DownloadVoiceFile and CleanVoiceTempDir make the client the voice downloader
// of the Daemon. The Daemon declares its own types so that it does not import
// tgclient; this adapter translates the two limit errors the worker acts on.
func (m *managedTelegram) DownloadVoiceFile(ctx context.Context, ref chatref.Ref, messageID int, req daemon.VoiceDownload) (daemon.VoiceFile, error) {
	file, err := m.Client.DownloadToFile(ctx, ref, messageID, tgclient.FileDownload{Dir: req.Dir, MaxBytes: req.MaxBytes, ExpectedSize: req.ExpectedSize})
	switch {
	case errors.Is(err, tgclient.ErrFileTooLarge):
		return daemon.VoiceFile{}, daemon.ErrVoiceTooLarge
	case errors.Is(err, tgclient.ErrFileSizeMismatch):
		return daemon.VoiceFile{}, daemon.ErrVoiceSizeMismatch
	case err != nil:
		return daemon.VoiceFile{}, err
	}
	return daemon.VoiceFile{Path: file.Path, Size: file.Size}, nil
}

var _ daemon.VoiceDownloader = (*managedTelegram)(nil)

func (m *managedTelegram) CleanVoiceTempDir(dir string) error { return tgclient.CleanTempDir(dir) }

func (m *managedTelegram) Run(ctx context.Context) error {
	if m.state != nil {
		defer m.state.Close()
	}
	return m.Client.Run(ctx)
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	// After the first interrupt restore the default behavior, so that a second
	// Ctrl-C ends the process even if something blocks.
	go func() {
		<-ctx.Done()
		stop()
	}()
	code := cli.Execute(ctx, os.Args[1:], cli.DefaultDeps(newTelegram))
	stop()
	os.Exit(code)
}

func newTelegram(cfg daemon.TelegramConfig) (daemon.Telegram, error) {
	var state *stateKV
	var persisted tgclient.StateKV // stays a nil interface when there is no path
	if cfg.StatePath != "" {
		state = &stateKV{path: cfg.StatePath}
		persisted = state
	}
	client, err := tgclient.NewWithNetwork(tgclient.Config{
		Network:     cfg.Network,
		Log:         cfg.Log,
		AppID:       cfg.AppID,
		AppHash:     cfg.AppHash,
		SessionPath: cfg.SessionPath,
		DeviceModel: cfg.DeviceModel,
		Throttle:    cfg.Throttle,
		StateKV:     persisted,
	})
	if err != nil {
		return nil, err
	}
	return &managedTelegram{Client: client, state: state}, nil
}
