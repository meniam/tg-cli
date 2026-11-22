---
title: Start the Daemon at login on macOS
task: «запускай tg при старте компьютера», «автозапуск демона», «чтобы демон сам стартовал после перезагрузки», «отключи автозапуск»
writes: true
access: [none]
commands: [autostart status, autostart on, autostart off]
live_checked: no
tags: [daemon, macos, launchd, autostart]
---

# Start the Daemon at login on macOS

## When to use

The user wants the Daemon to start at macOS login or wants to turn autostart off.

## Prepare

Use an installed `tg` and a profile with a saved official client preset. Run the commands for the chosen profile. See [Daemon and auth](../references/daemon-auth.md#start-at-login-macos) for prerequisites and errors.

## Commands

Check the job file, launchd state and executable before making a change:

```bash
tg autostart status --profile work
```

Choose the command the user requested. Run `on` to enable or replace the job. If the request is to enable autostart and the expected job is already loaded, report that state. Run `off` to disable autostart and stop the Daemon if launchd is running it.

```bash
# Enable or replace
tg autostart on --profile work
# Disable
tg autostart off --profile work
```

## Notes

When a Daemon is already running by hand, `on` saves the job for the next login. To hand it over to launchd now, get approval for the interruption, stop the Daemon, then run `on`.

## Pitfalls

Replacing a loaded job can stop the Daemon and defer the new job until the next login. Check the current state first and get approval before interrupting a running Daemon.

## Verify

Run `autostart status` again. After `on`, check for `enabled: true`, the expected `executable` and either `loaded: true` now or `loaded: false` with a deferral `note` in the `on` response. After `off`, check that both fields are false.
