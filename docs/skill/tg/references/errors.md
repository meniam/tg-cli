# Exit codes and what to do

Check the process exit code, the selected format and the command-specific result. In ordinary JSON, stdout has an envelope with `ok` and either `data` or `error`. Hints and logs go to stderr. Use `tg schema <group>` for the supported formats and fields.

- `tg status` is a text dashboard. Use `tg daemon status` for machine-readable state.
- `daemon logs --follow` streams updates. JSON gives an envelope for each update, while JSONL prints each log line as a JSON string. For list commands, JSONL can have closing metadata such as `next_cursor` or `throttled_ms`. `message watch` and `message export` stream JSONL by default. See [Streams](stream.md) and [History](history.md).
- On `flood_wait`, use `error.retry_after_seconds` as the remaining delay when present. Otherwise read `error.message`. Top-level `throttled_ms` measures time already spent waiting in the throttle, in milliseconds. See [write recovery](safety.md#write-recovery) before repeating a write.
- For `message export-verify`, use JSON and require exit code 0 and `data.ok: true`. An integrity mismatch can have envelope `ok: true`, `data.ok: false` and exit code 1.
- Use `--fields` under `data` to keep the fields needed for the task. `--human` and `--verbose` are for inspection. `--quiet` hides hints and keeps errors.

| Code | Name | What to do |
|---|---|---|
| 0 | ok | |
| 1 | failure | Command failure or a [partial batch result](safety.md#write-recovery) |
| 2 | usage | wrong arguments, flags or environment: fix the call. Usually Telegram was not called, but a few Telegram rejections are mapped to 2 too (for example `REACTION_INVALID`); the command's own section and `error.message` say which |
| 3 | daemon_not_running | The profile socket did not answer. See [First run](../SKILL.md#first-run) |
| 4 | not_authorized | Check login and the expected account. See [First run](../SKILL.md#first-run) |
| 5 | telegram_error | show the reason from `error.message`; do not retry blindly |
| 6 | flood_wait | Wait for Telegram's reported delay |
| 7 | not_found | the chat, user, message or note does not exist or is invisible, including when closed by the access lists |
| 8 | cursor_expired | the event cursor is older than the retention limit (7 days or 100,000 events): run `message watch` without `--after` |
| 9 | write_disabled | the owner has not allowed this operation: the chat is not in `access.write`, or the `access.*` permission the command needs is missing. Name only that key and ask the owner to change it; do not ask for the passphrase. Read `error.message` first: another cause is possible (see the missing-permission case below) |
| 10 | offline | Telegram is unavailable or the Daemon is reconnecting. Local reads remain available |

## By symptom

- **`daemon_not_running` (3).** Follow [First run](../SKILL.md#first-run) for the profile named in the error. In `message watch`, exit 3 also covers a closed connection.
- **`not_authorized` (4).** See [First run](../SKILL.md#first-run) and [lost login](daemon-auth.md#login-and-session-loss).
- **`flood_wait` (6).** While the background history load waits out a long pause, any command that calls Telegram gets code 6 at once, with the remaining seconds (unless the Daemon was started with `TG_CLI_FLOOD_AUTOWAIT=0`: then commands queue instead). Wait for the pause to end or work locally. Global search (`message search --public`) quickly hits this code: make one or two probes with a pause.
- **`not_found` (7) for a chat that should exist.** The chat is closed by the access lists (indistinguishable from a nonexistent one), the `@username` did not resolve or the numeric id is unknown. Do not look for the same chat through another link: tell the user.
- **`write_disabled` (9).** Use [access permissions](safety.md#only-the-owner-grants-access-permission) to identify the missing key. Read `error.message`: an unresolved join invite can also give exit 9.
- **`telegram_error` (5) when reading members.** `CHAT_ADMIN_REQUIRED`: Telegram gives the member list of a channel only to admins. Do not retry and do not work around it.
- **Write failure.** See [write recovery](safety.md#write-recovery).
- **The export broke off.** The lines before the break are valid, the last stdout line is an error envelope, and stderr has `resume with --after N`. Continue with the same set of filters.
- **The stream returned `gap` or `lagged`.** `gap`: read the history with `message history` and do not treat the feed as complete. `lagged`: code 1; continue from the last cursor you actually processed (the stderr hint `--after <cursor>` is the last cursor delivered to the CLI, which with `--format json` can be ahead of what you saw).

Errors of individual commands (formatting, media, polls, members) are described in the references next to the commands: `writing.md`, `media.md`, `reading.md`, `history.md`, `stream.md`.
