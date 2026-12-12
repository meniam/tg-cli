---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
revises: [20261212_1732_throttle_counts_batch_messages_and_bypasses_peer_waits]
paths: [internal/throttle/files.go, internal/throttle/throttle.go]
---
# Файловая очередь сохраняет приоритет общего бакета

## Context

Решение уточняет [предыдущее решение](20261212_1732_throttle_counts_batch_messages_and_bypasses_peer_waits.md). Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Файловая очередь уступает обычному запросу в очереди, если тот ждёт токен общего бакета аккаунта. Она не уступает запросу, который ждёт бакет чата или погашение долга резерва.

## Why

Приоритет общего бакета сохраняет прежний порядок; ожидание бакета чата не должно задерживать независимую передачу файла.

## Cost

Файловый запрос может ждать обычный запрос, даже когда общий токен ещё недоступен.
