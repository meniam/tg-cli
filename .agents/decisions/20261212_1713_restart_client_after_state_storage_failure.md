---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
revises: [20261114_1000_live_events_through_gotd_updates_with_stored_cursor]
paths: [internal/daemon/restart.go, internal/tgclient/update_state.go, internal/tgclient/updates_events.go]
---
# Daemon перезапускает клиент после ошибки записи состояния обновлений

## Context

Уточняет стоимость [менеджера обновлений gotd](20261114_1000_live_events_through_gotd_updates_with_stored_cursor.md). В gotd v0.166.0 ошибка записи состояния при `StopOnApplyError` завершает менеджер и клиент. Ранее Daemon оставался offline без повтора.

## Decision

`StopOnApplyError` остаётся включён. После неожиданного выхода Daemon перезапускает клиент с задержкой от 5 секунд до 5 минут и продолжает с сохранённого состояния. При потере авторизации и остановке Daemon повтора нет. Ошибки SQLite BUSY при записи состояния получают два коротких повтора.

## Why

Отключение `StopOnApplyError` отвергнуто: менеджер мог бы продолжить работу после ошибки записи состояния. Перезапуск сохраняет возможность восстановить обновления с последнего записанного состояния.

## Cost

Повторная обработка обновлений возможна; журнал событий устраняет дубли по ключу. Приёмник событий по-прежнему не возвращает ошибку менеджеру: устойчивый сбой записи события может привести к потере и `gap`. Продолжительная блокировка SQLite задерживает восстановление.
