---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
paths: [internal/rpc/timeouts.go, internal/cli/cli.go, internal/daemon/daemon.go]
---
# Длительные таймауты методов хранятся в одном реестре

## Context

Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Реестр `internal/rpc` задаёт таймауты длительных методов для Daemon и CLI; CLI ждёт на 30 секунд дольше серверного срока.

## Why

Отдельные списки CLI и Daemon расходятся.

## Cost

При добавлении длительного метода нужно обновить общий реестр.
