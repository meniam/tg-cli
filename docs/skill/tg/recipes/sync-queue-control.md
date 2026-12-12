---
title: Check the history load queue and stop it
task: «что сейчас синхронизируется», «останови синхронизацию», «отмени всю очередь», «сколько осталось в очереди»
writes: true
access: [none]
commands: [chat sync status, chat sync cancel, status]
live_checked: no
tags: [history, loading, queue, cancel]
---

# Check the history load queue and stop it

## When to use

A load was started earlier and the user asks what is running, how far it is, or wants to stop one chat or everything.

## Prepare

Use a running Daemon. Listing jobs and cancelling all work without login. Cancelling one chat requires login. A per-chat status lookup may also need login if the Daemon has no retained job for that chat.

## Commands

```bash
tg chat sync status --fields chat_id,state,source,pages,loaded,complete,depth_reached,wait_seconds,error_code,error
tg status                          # the HISTORY block shows the jobs with chat names, coverage and the next scheduled run
tg chat sync status -- <chat_id>   # one chat; a negative id goes after --
```

Stop one chat, or all, only when the user asks:

```bash
tg chat sync cancel @release_team   # one chat: a queued job is dropped, the running one is aborted
tg chat sync cancel --all           # every queued job and the running one; answers how many were cancelled
```

## Notes

- Every load goes through this one queue: `chat sync start`, `chat sync queue` and the Daemon itself. A new chat gets its latest 100 messages queued automatically on its first live message (`new_chat_sync.messages`), shown with `source: background`; do not queue it again. The Daemon loads one chat at a time.
- States: `queued` waits, `running` loads, `waiting_flood` waits out a Telegram pause by itself (`wait_seconds`), `done`, `failed` (`error_code`, `error`), `cancelled`. `source` is `manual` for a command, `background` for scheduled and new-chat loads, and `catchup` for catchup. Manual jobs go first, then catchup and new-chat jobs in arrival order, then scheduled jobs. A manual `start` that queues work cancels background jobs but not catchup.
- `cancel --all` also cancels a scheduled job; the schedule goes on at its next run. It needs no login and no connection.
- The queue lives in Daemon memory: a restart empties the previous jobs. Catchup may be queued separately after downtime.

## Pitfalls

- A cancel does not lift a `FLOOD_WAIT` pause that the account already has.
- `cancelled` and `failed` are not finished loads. To continue, run `start` or `queue` again: a chat with a gap starts at `gap_to`; otherwise it continues from `oldest_id`.
- Chat names are not in the JSON of `chat sync status`; the human `tg status` shows them.
- To see progress, read `chat sync status`; do not start a second load of the same chat or a script to "check" it.

## Verify

Check that the target jobs are no longer active. `cancel --all` returns `cancelled: N`; the list can still show entries with `state: cancelled`. A later scheduled job can appear with `source: background`.
