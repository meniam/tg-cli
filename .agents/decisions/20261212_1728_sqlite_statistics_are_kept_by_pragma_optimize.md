---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: no
paths: [internal/store/store.go, internal/vectors/store.go, internal/daemon/events.go, internal/daemon/history_sync.go]
---
# Статистика SQLite поддерживается через PRAGMA optimize

## Context

Без статистики планировщик выбирал медленные планы для поиска голосовых сообщений и чтения векторов. На копии базы `ANALYZE` занял 0,84 секунды.

## Decision

При открытии `store.db` и `vectors.db` после миграций выполняется `PRAGMA optimize=0x10002`. Пока Daemon работает, `PRAGMA optimize` запускается каждые шесть часов и после большой загрузки истории.

## Why

Ручной `ANALYZE` требует отдельного действия оператора и повторно анализирует всю базу. Без сбора статистики планировщик может продолжать выбирать медленные запросы. `PRAGMA optimize` обновляет статистику по необходимости.

## Cost

Первое открытие базы без статистики задерживает старт; на измеренной копии полный `ANALYZE` занял 0,84 секунды. Последующее обслуживание занимает writer на время работы SQLite.
