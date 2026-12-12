---
title: Send a text report
task: «отправь в чат», «пришли результат в телегу», «уведоми меня о X», «отправь отчёт в чат»
writes: true
access: [write]
commands: [message send, message get]
live_checked: 2026-11-14
tags: [writing, sending, notifications]
---

# Send a text report

## When to use

The user asks to send text to a specific Telegram chat.

## Prepare

Resolve the recipient with [find-chat](find-chat.md) and check `access.write`. Replace `@release_team` with that chat and use one fresh key for this delivery. The key in the example is a placeholder.

## Commands

1. Preview the exact text and verify the destination in the result.

   ```bash
   tg message send @release_team --dry-run --text "Deploy 42 is green" --idempotency-key example-report-key
   ```

2. After the user confirms the recipient and text, send once with the same key.

   ```bash
   tg message send @release_team --text "Deploy 42 is green" --idempotency-key example-report-key
   ```

3. Read the message using the ID from the send response. The example uses `4102`.

   ```bash
   tg message get @release_team 4102
   ```

## Notes

The preview returns `dry_run: true`. The send returns `chat_id`, `id` and `date`.

## Pitfalls

For `flood_wait`, timeout or another failed write, follow [write recovery](../references/safety.md#write-recovery) before deciding whether to send again.

## Verify

Check that the returned chat, message ID and text match the requested delivery.
