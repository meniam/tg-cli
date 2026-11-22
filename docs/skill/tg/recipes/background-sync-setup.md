---
title: Configure scheduled history loading
task: «настрой фоновую синхронизацию», «измени окно фоновой загрузки», «отключи фоновую синхронизацию»
writes: true
access: [none]
commands: [settings list, settings set, daemon status]
live_checked: no
tags: [history, background-sync, settings]
---

# Configure scheduled history loading

## When to use

The user wants to change the history load schedule or turn it on or off.

## Prepare

Replace `work` with the chosen running profile. Use local time on the machine running the Daemon.

## Commands

Inspect the effective settings and current schedule:

```bash
tg --profile work settings list --prefix background_sync.
tg --profile work daemon status --fields background_sync
```

Apply only the requested change. These are alternatives: moving the window start to 09:00 or disabling the scheduler.

```bash
tg --profile work settings set background_sync.window_start 09:00
tg --profile work settings set background_sync.enabled false
```

Use `true` for `background_sync.enabled` when enabling it. That key takes effect after a Daemon restart. Get approval before interrupting a running Daemon and follow [Daemon and auth](../references/daemon-auth.md).

## Notes

Window, interval and page-pause settings apply without a restart. See [scheduled history](../references/history.md#deep-history-load).

## Pitfalls

Keep the start before the end. An active environment override can mask a stored change. A timer already scheduled can keep its previous deadline.

## Verify

Repeat the status command. Compare `background_sync.window` with the requested local times, or check `enabled` and `state` after a restart. Check `next_run_at` when a run is scheduled.
