# Profile settings and access policy

Profile settings live in the profile database. `settings` uses the running Daemon or opens the local database under a lock if the socket reports that the Daemon is stopped. The offline path needs a usable profile and can migrate legacy settings. It does not start the Daemon or require a Telegram login.

## Inspect and change settings

- Use `tg settings list --prefix behavior.` for a group of keys and `tg settings get <key>` for one value. Use `tg schema settings` for command syntax, the `settings` block of `tg schema` for key types, defaults and overrides, and `docs/cli/settings.md` for the full contract.
- Use `set` for a scalar, `unset` to remove the database override, and `add` or `remove` for individual members of an ID or path list. After `unset`, an active flag or environment override still wins.
- Precedence is command-line flag, environment, profile database, then built-in default. Running Daemons keep the overrides from startup. The web viewer also applies its own flags and environment when it starts.

## Read the result

- `value` is the effective value. `source` is `flag`, `env`, `database` or `default`. Secret values are redacted.
- `stored` is the database value when one exists. It can differ from `value` because of an override or a pending restart. `overridden_by` identifies the winning flag or environment source.
- `restart_required` marks restart settings and changes that could not be applied live. After a write, `applied` reports `live`, `restart_required` or `next_start` (offline). Check `value` and `overridden_by` before reporting a change as effective.

## Owner access in a terminal

For an `access.*` change, give the owner the key and let them run the command. The CLI reads the passphrase from the terminal without echo. Keep it out of chat, arguments and logs.

Ordinary `list` and `get` show counts for `access.allow` and `access.block`, and only visible IDs for `access.write` and `access.admin`. Only the owner runs `--show-ids` in a terminal to see all four lists. With `get`, the flag applies only to those ID lists.

Only the owner runs `settings token` commands in a terminal. `init` sets the first passphrase. `change` requires the current one. `reset` is dangerous: it removes the passphrase hash with the Daemon stopped and requires the owner to type `yes` at the prompt. After reset, the owner runs `init` to set the new passphrase. On a passphrase error or lockout, report the reason and leave recovery to the owner.
