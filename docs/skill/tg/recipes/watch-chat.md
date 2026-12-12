---
title: Watch a chat and resume from a cursor
task: «следи за чатом», «сообщи, когда напишут», «что приходит в канал», «подпишись на чат»
writes: false
access: [none]
commands: [message watch]
live_checked: 2026-11-14
tags: [stream, events, reading]
---

# Watch a chat and resume from a cursor

## When to use

You need to react to new messages, edits, deletions and reactions as they appear, or to wait for an answer without asking Telegram again and again. For a one-off read, use `message history`. To write to someone and wait for the reply, see [talk-to-contact](talk-to-contact.md). Watching is the replacement for a polling loop: a `while` that repeats `message history` every few seconds sends a request each time and ends in `FLOOD_WAIT`.

## Prepare

Use a running, logged-in Daemon. The chat must already be known locally. Read it with `message history` if needed. Set a deadline in the caller for this invocation, or stop the foreground command with Ctrl+C at the deadline.

## Commands

Resume with the last processed cursor and the same filters. Replace `@release_team` and the cursor with the saved values. For a first watch, omit `--after`.

```bash
tg message watch --chat @release_team --types message.new,message.edit --after '123.45.0.1795200000' --max-events 20 --fields id,type,chat_id,data
```

## Notes

The default is one JSONL event per line. After handling each event with an `id`, save the entire `id` as the next resume cursor. `--max-events` caps the event count and a quiet chat may wait until the deadline.

## Pitfalls

On `lagged`, resume from your saved cursor. On `gap` or exit 8, report the missing span and use [the stream reference](../references/stream.md) to recover. Keep the same chat, type and topic filters.

## Verify

Check that replayed journal events are after the saved cursor and that the new saved cursor is the last event actually handled.
