---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
revises: [20261114_1000_live_events_through_gotd_updates_with_stored_cursor]
paths: [internal/daemon/events.go, internal/store/events.go]
---
# Событие удаления содержит найденный локально чат

## Context

Решение уточняет [предыдущее решение](20261114_1000_live_events_through_gotd_updates_with_stored_cursor.md). Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

`message.delete` содержит `chat_id`, если база знает чат, независимо от фильтра; удаления разных чатов разделяются. При фильтре replay скрывает удаление без `chat_id`, если идентификаторы не определяются в открытые чаты. Очистка по возрасту удаляет только непрерывный префикс журнала.

## Why

Без чата replay не может применить фильтр. Непрерывный префикс сохраняет курсоры без дополнительной границы пропусков.

## Cost

Потребители должны учитывать несколько событий удаления; старые события без чата могут скрываться.
