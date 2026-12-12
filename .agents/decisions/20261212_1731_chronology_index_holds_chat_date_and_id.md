---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: no
paths: [internal/store/migrations/0018_messages_indexes.sql, internal/store/overview.go, internal/store/chat_limit.go, internal/store/fragment_source.go]
---
# Индекс хронологии содержит chat_id, date и id

## Context

История, обзор чатов и очистка сообщений упорядочивают строки по дате и идентификатору. Индекс `(chat_id, date DESC)` требовал отдельной сортировки идентификаторов при равной дате.

## Decision

Миграция `0018` заменяет `messages_chat_date_idx` индексом `messages_chat_date_id_idx` по `(chat_id, date, id)`. Обзор выбирает страницу чатов по последней дате, затем читает остальные агрегаты только для этой страницы.

## Why

Старый индекс уступает: он не задаёт полный порядок `(date, id)`. Два индекса вместе занимали бы дополнительное место и увеличивали стоимость записи без нового порядка выборки.

## Cost

При первой миграции SQLite перестраивает индекс на всей таблице сообщений. На измеренной копии новый индекс занимает 33 366 016 байт; время зависит от размера базы и состояния кэша.
