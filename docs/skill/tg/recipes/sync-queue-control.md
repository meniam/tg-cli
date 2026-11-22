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

- Check `state`: `queued`, `running` and `waiting_flood` are active. For `done`, read `complete` and `depth_reached`. For `failed`, read `error_code` and `error`.
- `cancel --all` also cancels a scheduled job; the schedule goes on at its next run. It needs no login and no connection.
- Restarting the Daemon clears the queue. Saved history remains, and the scheduler starts a new schedule if enabled.

## Pitfalls

- A cancel does not lift a `FLOOD_WAIT` pause that the account already has.
- To resume a cancelled or failed load, start it again for the chat. For a batch, [preview the selection again](sync-active-chats.md).
- Chat names are not in the JSON of `chat sync status`; the human `tg status` shows them.

## Verify

Check that the target jobs are no longer active. `cancel --all` returns `cancelled: N`; the list can still show entries with `state: cancelled`. A later scheduled job can appear with `source: background`.
