---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
revises: [20261212_1713_restart_client_after_state_storage_failure]
paths: [internal/daemon/restart.go]
---
# Задержка перезапуска сбрасывается после устойчивой работы

## Context

Решение уточняет [предыдущее решение](20261212_1713_restart_client_after_state_storage_failure.md). Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Supervisor сбрасывает backoff после 60 секунд работы клиента с момента `Ready`; счётчик `client_restarts` растёт только после `Ready` заменённого клиента.

## Why

Немедленный сброс скрывает повторные падения; запуск updates не подходит неавторизованному клиенту.

## Cost

Повторные перезапуски после краткой готовности ждут дольше.
