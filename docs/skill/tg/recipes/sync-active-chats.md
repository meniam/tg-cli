---
title: Queue the history load of a batch of chats
task: «синхронизируй чаты людей, с кем я общался», «подгрузи последние сообщения всех активных чатов», «поставь в очередь 50 чатов», «загрузи чаты за последние 60 дней»
writes: true
access: [none]
commands: [chat sync queue, chat sync status, chat list]
live_checked: no
tags: [history, loading, batch, queue]
---

# Queue the history load of a batch of chats

## When to use

The user wants to load history for several chats. This example selects personal chats with an incoming or outgoing message in the last 60 days.

## Prepare

Use a running Daemon with a logged-in account. The load adds messages to the local database and makes requests to Telegram.

## Commands

Preview the selection. Check `would_queue` and `chats[].chat_id`, then show the result to the user:

```bash
tg chat sync queue --type user --active-days 60 --unsynced --messages 100 --dry-run
```

After approval, submit the batch with the same filters:

```bash
tg chat sync queue --type user --active-days 60 --unsynced --messages 100
tg chat sync status --fields chat_id,state,complete,depth_reached,wait_seconds,error_code,error
```

To inspect dialog activity separately, keep the cursor in the projection:

```bash
tg chat list --type user --limit 500 --fields next_cursor,chats.id,chats.title,chats.last_message_date
```

## Notes

Pass `next_cursor` to `--cursor` with the same `--type` for the next page. The [history reference](../references/history.md#deep-history-load) explains the selection counters.

## Pitfalls

- After a restart the jobs are gone and the saved pages remain. To resume specific chats, run `chat sync start` for the original chat IDs with the intended depth. To select a new batch that also includes partial loads, preview again without `--unsynced`.
- If dialog enumeration hits `FLOOD_WAIT`, the command queues nothing. See [sync-queue-control](sync-queue-control.md) for waiting jobs and cancellation.

## Verify

Take chat IDs from the actual queue response and check those jobs. Each successful job reaches `done` with either `depth_reached: true` or `complete: true`. Report any `failed` or `cancelled` jobs separately.
