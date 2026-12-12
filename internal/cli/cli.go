package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"tg-cli/internal/config"
	"tg-cli/internal/daemon"
	"tg-cli/internal/exitcode"
	"tg-cli/internal/rpc"
)

// defaultCallTimeout bounds one RPC call, matching the daemon request deadline.
const defaultCallTimeout = 2 * time.Minute
const mediaCallTimeout = 600 * time.Second

// transcribeCallTimeout covers the longest wait of message transcribe through
// the local queue (600 seconds) and a margin for the answer.
const transcribeCallTimeout = 630 * time.Second

func (a *app) callTimeout(method string) time.Duration {
	if method == rpc.MethodMessageSendMedia || method == rpc.MethodMessageEditMedia || method == rpc.MethodMessageForward || method == rpc.MethodMessageScheduledSendNow {
		return mediaCallTimeout
	}
	if method == rpc.MethodMessageTranscribe {
		return transcribeCallTimeout
	}
	return a.deps.CallTimeout
}

// Deps are the things the commands need from the outside world. Tests replace
// them; main fills them with the real ones.
type Deps struct {
	Stdout io.Writer
	Stderr io.Writer
	Stdin  io.Reader
	// ConfigPath overrides the default configuration path.
	ConfigPath string
	// Getenv reads environment variables.
	Getenv func(string) string
	// ReadLine prints prompt to stderr and reads a line of input.
	ReadLine func(prompt string) (string, error)
	// ReadSecret does the same without echoing the input.
	ReadSecret func(prompt string) (string, error)
	// NewTelegram creates the Telegram client of the daemon.
	NewTelegram func(daemon.TelegramConfig) (daemon.Telegram, error)
	// FetchPresets downloads the file with the official client presets.
	FetchPresets func(context.Context) ([]byte, error)
	// LaunchDaemon starts the detached daemon process of a background start.
	// It is a field so that tests start nothing for real.
	LaunchDaemon func(args []string, logPath string) (int, func() error, error)
	// CallTimeout bounds one RPC call; defaultCallTimeout when zero.
	CallTimeout time.Duration
	// DialRPC replaces the daemon connection in transport-level tests.
	DialRPC func(context.Context, string, string) (*rpc.Client, error)
	// LegacyHome names the previous default data directory, or returns an empty
	// string when there is none. A nil function turns the move of the data
	// directory off, so that a test never touches the real profile.
	LegacyHome func() string
	// RunLaunchctl runs launchctl for `autostart` and returns its output; nil runs
	// the real one. A test replaces it so that nothing reaches launchd.
	RunLaunchctl func(args ...string) (string, error)
	// GOOS names the operating system for `autostart`; empty means runtime.GOOS.
	GOOS string
	// Executable returns the path of the running binary for `autostart`; nil means os.Executable.
	Executable func() (string, error)
}

// cmdError carries the exit code of a failed command.
type cmdError struct {
	exit    int
	msg     string
	printed bool
	data    map[string]any
}

func (e *cmdError) Error() string { return e.msg }

func fail(exit int, format string, args ...any) *cmdError {
	return &cmdError{exit: exit, msg: fmt.Sprintf(format, args...)}
}

type app struct {
	deps         Deps
	config       config.Config
	throttledMS  int64
	storedClient bool
	// homeChecked is set once the move of the previous data directory has been
	// looked at in this process.
	homeChecked bool
	// specs holds the annotation of every runnable command, filled while the
	// command tree is built and read by `schema`.
	specs map[*cobra.Command]commandSpec
}

// Execute runs the command line and returns the process exit code. A result is
// one envelope on stdout in the chosen format, or one item per line for JSONL;
// logs and prompts go to stderr.
func Execute(ctx context.Context, args []string, deps Deps) int {
	if deps.CallTimeout == 0 {
		deps.CallTimeout = defaultCallTimeout
	}
	a := &app{deps: deps, specs: map[*cobra.Command]commandSpec{}}
	root := a.rootCommand()
	root.SetArgs(args)
	root.SetOut(deps.Stdout)
	root.SetErr(deps.Stderr)

	prepareGroupHint(root, args)
	command, err := root.ExecuteContextC(ctx)
	if err == nil {
		return exitcode.OK
	}
	exit := exitcode.Usage // cobra reports unknown commands and flags as plain errors
	var ce *cmdError
	if errors.As(err, &ce) {
		exit = ce.exit
		if ce.printed {
			return exit
		}
	}
	// The command that failed may be a subcommand, an unknown name or nothing at
	// all: the format is read from wherever cobra stopped.
	message := withIDHint(err.Error(), args)
	if ce == nil && command != nil && (command.CommandPath() == "tg settings" || strings.HasPrefix(command.CommandPath(), "tg settings ")) {
		message = "invalid settings command arguments"
	}
	if exit == exitcode.Usage && command != nil && command.Runnable() && !strings.Contains(message, "choose a subcommand:") {
		message += "\nusage: " + command.UseLine()
	}
	var data map[string]any
	if ce != nil {
		data = ce.data
	}
	a.failure(root, exit, message, data)
	return exit
}

// negativeID matches a chat id of a group or a channel, as typed on the command line.
var negativeID = regexp.MustCompile(`^-[0-9]{3,}$`)

// withIDHint explains the one parsing trap of the command line: a negative id
// looks like a flag, so it needs -- before it.
func withIDHint(message string, args []string) string {
	if !strings.Contains(message, "unknown shorthand flag") {
		return message
	}
	for _, arg := range args {
		if negativeID.MatchString(arg) {
			return message + ": put -- before negative chat ids, like `chat info -- " + arg + "`"
		}
	}
	return message
}

func (a *app) rootCommand() *cobra.Command {
	root := &cobra.Command{
		Use:           "tg",
		Short:         "Console client for a personal Telegram account",
		SilenceUsage:  true,
		SilenceErrors: true,
	}
	root.CompletionOptions.DisableDefaultCmd = true
	// Reject output usage errors before any command can read, write or delete data.
	root.PersistentPreRunE = func(cmd *cobra.Command, _ []string) error {
		if flag := cmd.Flags().Lookup("limit"); flag != nil && flag.Changed {
			limit, err := cmd.Flags().GetInt("limit")
			if err != nil || limit < 1 {
				return fail(exitcode.Usage, "--limit must be at least 1")
			}
		}
		if _, err := a.outputSettingsFor(cmd); err != nil {
			return err
		}
		path := a.deps.ConfigPath
		if path == "" {
			dir, err := config.DefaultConfigDir()
			if err != nil {
				return fail(exitcode.Failure, "%v", err)
			}
			path = filepath.Join(dir, "config.toml")
		}
		a.deps.ConfigPath = path
		cfg, err := config.Load(path)
		if err != nil {
			var configErr *config.Error
			if errors.As(err, &configErr) {
				return fail(exitcode.Usage, "invalid config %s: %v", path, configErr)
			}
			return fail(exitcode.Failure, "cannot read config %s", path)
		}
		a.config = cfg
		seen := make(map[string]bool)
		for _, warning := range cfg.Warnings {
			if !seen[warning] {
				fmt.Fprintln(a.deps.Stderr, "warning: "+warning)
				seen[warning] = true
			}
		}
		return nil
	}
	root.PersistentFlags().String("expect-user", "", "require account id or @username (or TG_CLI_EXPECT_USER)")
	root.PersistentFlags().String("profile", daemon.DefaultProfile, "account profile, each has its own session and daemon")
	addOutputFlags(root)
	root.AddCommand(
		a.configCommand(),
		a.settingsCommand(),
		a.daemonCommand(),
		a.autostartCommand(),
		a.authCommand(),
		a.sessionCommand(),
		a.chatCommand(),
		a.userCommand(),
		a.contactCommand(),
		a.messageCommand(),
		a.stickerCommand(),
		a.folderCommand(),
		a.savedCommand(),
		a.accountCommand(),
		a.noteCommand(),
		a.searchWithIndexCommand(),
		a.voiceCommand(),
		a.statusCommand(),
		a.webCommand(),
		a.versionCommand(),
		a.schemaCommand(root),
	)
	return root
}
