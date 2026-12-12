---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
paths: [internal/store/telegram.go, internal/daemon/history_sync.go]
---
# Страница истории сохраняет более новую отметку удаления

## Context

Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Страница истории или догонки не снимает `deleted_at` и не возвращает старое содержимое, если удаление произошло не раньше начала запроса страницы.

## Why

Сравнение времени обходится без нового столбца поколения и миграции.

## Cost

Нужно передавать время начала запроса каждой страницы.
