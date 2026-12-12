# Daemon, login, transport, config

One Daemon per profile holds the connection and the session, and the CLI sends it requests. Profiles are independent: `--profile <name>` selects the account, and each has its own Daemon.

## First run

```bash
tg --profile <name> daemon start   # background; desktop is the default preset when own credentials are absent
tg --profile <name> daemon status  # profile, connection, login, active requests, background_sync block
tg status                          # text dashboard: vectors, transcription, history, Telegram, storage, settings
tg daemon logs --tail 50           # log of Daemon requests and errors for debugging (--follow tails it)
tg auth login                      # the human runs this (! tg auth login): number, code, 2FA (or --qr)
tg auth resend                     # ask Telegram to send the login code another way (SMS); only when the human asks
tg auth status                     # whether the account is logged in and who it is
```

A background `daemon start` reports the existing Daemon when the profile already has one. Follow [First run](../SKILL.md#first-run) to select the profile and interpret doctor verdicts.

**Profiles.** There is no command that lists profiles. They are the directories `<home>/<profile>/` that hold `session.json` or `daemon.sock` (`home` is in `tg config show`; `db` and `models` are not profiles).

**Transport.** Set it at start: `tg daemon start --transport wss` or `tg daemon start --transport auto`. Choose `auto` when TCP may be blocked: it starts with TCP and recreates the client on WSS of the same DC after a connection or handshake error, and also if TCP did not become `ready` within 10 seconds. WSS stays until the Daemon stops. To change the network of a running Daemon, first run `daemon stop`.

**Proxy.** `TG_CLI_PROXY='socks5://...' tg daemon start`. SOCKS5 works with TCP and WSS. An HTTP proxy `http://user:password@host:port` works only with WSS and `auto`; with it `auto` uses WSS at once, and the Basic password is sent to the proxy without TLS. MTProxy cannot be used with WSS and `auto`. The selected profile stores the network settings in its database; `--proxy none` stores no proxy.

**Dashboard.** The vector, voice, history, Telegram and storage sections come from local Daemon state and are available after a lost login. See [output and errors](errors.md) for formats.

**Background load block.** `daemon status` has a `background_sync` block: `state` (`disabled`, `waiting_window`, `waiting_interval`, `running`), `next_run_at`, `last_run_at`, `last_result` and `last_chat_id`. The block also includes `enabled`, `window.start`, `window.end` and `current_chat_id`. Read `last_chat_id` with `last_result`: a skipped run can leave the previous chat ID in place. The scheduled load is on by default; `background_sync.enabled` controls it and requires a Daemon restart. `catchup.enabled` also defaults to true and requires a restart. Change either key only on the owner's request. Catchup needs both enabled. With `--idle-timeout` the Daemon may stop before a run, because waiting for the schedule does not count as activity.

**Semantic search.** `daemon status` includes a `semantic_search` block and `tg status` shows a `VECTOR INDEX` section. See [semantic-index-diagnose](../recipes/semantic-index-diagnose.md) for the coverage and query checks.

**Status and failures.** `daemon status` shows `connection`, the selected `transport`, the current `active_transport`, the count `transport_switches`, `dc` and the proxy address without the secret. When the client is recreated, a request to Telegram gets code 10 `offline`; a write that was already admitted gets 30 seconds to finish, then its context is canceled, and the Daemon does not retry it itself. On a connection drop, a request to Telegram waits up to 15 seconds and may return code 10 `offline`; local operations remain available.

`daemon start --foreground` keeps the Daemon in the terminal. `--idle-timeout 30m` stops it when idle; by default it runs until `daemon stop`. Your own keys instead of the preset: `TG_API_ID` and `TG_API_HASH` (cannot be combined with `--client`).

## Start at login (macOS)

Use `tg autostart status` first. `enabled` means the job file exists, `loaded` means launchd knows the job, and `executable` is the binary in the file. The macOS `tg status` dashboard also shows the autostart state.

```bash
tg autostart status          # enabled (job file exists), loaded (launchd knows it), executable (the binary it runs)
tg status                    # on macOS the Autostart row of the Telegram block says the same in one line
tg autostart on              # write ~/Library/LaunchAgents/dev.tg-cli.daemon.plist and load it
tg autostart off             # unload the job and delete the file
tg autostart on --profile work   # another profile: its own job dev.tg-cli.daemon.work
```

- **What the job runs.** `tg daemon start --foreground` with the full path of the running binary, with the settings saved for the profile (the official client preset included). Run `on` with the installed `tg` (for example `~/.local/bin/tg`): a temporary build or a `go run` binary is refused with exit code 2, and a moved binary shows up as a stale `executable` in `status` (run `on` again to replace the job).
- **Secrets.** Own application credentials (`TG_API_ID`, `TG_API_HASH`) are never written to the job file; `on` refuses with exit code 2 while they are set. The job file has no secret otherwise.
- **Stop.** The job restarts the Daemon only after a failure. `tg daemon stop` ends it with exit code 0 and launchd leaves it stopped until the next login; a stop from `off` also stops the Daemon launchd ran.
- **A Daemon started by hand** is not under launchd. Replacing an existing job can unload it and stop its Daemon; if a Daemon answered before the unload, the replacement is written but not loaded until the next login. `on` then writes the job file but does not load it (`loaded: false`, a `note`): launchd loads it at the next login. To put the daemon under launchd now, `tg daemon stop` and then `tg autostart on` again. Starting a profile that already has a Daemon is not an error and creates no second one.
- **After a reboot** the previous history sync queue is empty (it lives in Daemon memory). Catchup may be queued after downtime; see [after-downtime](../recipes/after-downtime.md). Only macOS: on another system all three commands give exit code 2.
- **Not verified on a live account:** the real `launchctl bootstrap`, the start after a reboot and the restart after a crash (`FEATURES.md`, item 2.13); tests use a stub `launchctl`.

## Config

Configuration that locates profiles is in `~/.config/tg-cli/config.toml`. `tg config path` shows its path. `tg config show` returns only `home`, `db_dir`, `default_profile` and `files`; it does not open the profile database. For values stored in the profile database, see [Profile settings](settings.md). `tg config init` writes this reduced template without overwriting an existing file (code 2). `tg config migrate` imports legacy settings once. `home` sets the directory of profile data (session, socket and logs), and `TG_CLI_HOME` overrides it for one call only. `home` defaults to `~/.config/tg-cli`. On macOS the first command moves data from the old default, `~/Library/Application Support/tg-cli`, there when `home` and `TG_CLI_HOME` are unset. Neither `home` nor `TG_CLI_HOME` moves the database. The database directory in `tg config show` is `db_dir`.

## Login and session loss

On `auth_lost`, stop the Daemon before importing a session. For a new login, do not stop the Daemon. The human runs `! tg auth login` and enters the code and, if needed, the password. After a successful login the Daemon recreates the client itself and `auth_lost` disappears. Reconnecting with an invalid key may fail.

A session string gives full access: import only a string from the owner, keep it in a file with mode 0600 and run only one process on the key, including other machines. Pass the 2FA password through a file with owner-only permissions.

## Build and install

`just build` builds the binary into `dist/tg`. Put it in `PATH` under the name `tg`. If another `tg` binary stands nearby, check which one answers `tg version` (this one has the `revision` field).
