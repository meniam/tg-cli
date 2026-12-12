---
date: 2026-12-12T17:33:32+03:00
type: Изменено
decision: 20261212_1732_throttle_counts_batch_messages_and_bypasses_peer_waits
---
A request waiting only for its chat tokens now lets ready requests from other chats and general reads pass, preserving per-chat order and queue priority.
