---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: no
revises: [20261116_1158_full_chat_data_is_a_background_job_with_progress_in_the_chats_table]
paths: [internal/daemon/chat_full_sync.go]
---
# Отмена chat full прерывает ожидание FLOOD_WAIT

## Context

[Фоновая задача полных данных чатов](20261116_1158_full_chat_data_is_a_background_job_with_progress_in_the_chats_table.md) ждала окончания `FLOOD_WAIT` с занятым lease клиента. Долгое ожидание задерживало отмену задачи и замену клиента.

## Decision

Отмена задачи прерывает её ожидание `FLOOD_WAIT`. Lease освобождается после запроса и до ожидания; повтор получает новый lease. Общая пауза аккаунта сохраняется. Текущий запрос завершается до отмены задачи.

## Why

Ожидание с занятым lease отвергнуто: оно задерживает замену клиента. Ожидание без lease, но без отмены, задерживает запуск новой задачи.

## Cost

Рабочий хранит отдельный контекст запуска и получает новый lease для повтора.
