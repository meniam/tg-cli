---
title: Diagnose and change a profile setting
task: «покажи настройки профиля», «почему настройка не применилась», «измени настройку профиля»
writes: true
access: [none]
commands: [settings list, settings get, settings set]
live_checked: no
tags: [settings, profile, diagnostics]
---

# Diagnose and change a profile setting

## When to use

The user wants to inspect a setting, find its effective source or change an ordinary profile setting.

## Prepare

Replace `work` with the chosen profile. If the profile still has legacy settings, get approval for migration before an offline settings call.

## Commands

For example, inspect the throttle setting:

```bash
tg --profile work settings list --prefix behavior.
tg --profile work settings get behavior.throttle_percent
```

Change it only if the user requested this value. Here the example value is 50:

```bash
tg --profile work settings set behavior.throttle_percent 50
```

## Notes

Settings can be inspected or changed with the Daemon stopped. See [Profile settings](../references/settings.md) for other edit operations and apply timing.

## Pitfalls

If `overridden_by` is present, report the winning source before proposing a restart. Refer requests to change `access.*` to the owner.

## Verify

Run the same `get` again. Compare `value`, `source` and `stored`. For writes, use `applied` to report whether the change is live, pending a restart or due at the next startup.
