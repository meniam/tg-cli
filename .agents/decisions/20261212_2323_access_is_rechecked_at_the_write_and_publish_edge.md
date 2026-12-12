---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
paths: [internal/daemon/access_guard.go, internal/daemon/write.go, internal/daemon/download.go, internal/fileroot/parallel.go]
---
# Доступ проверяется у границы записи и выдачи

## Context

Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Запись в Telegram держит `accessMu.RLock` от последней проверки до конца вызова. Перед выдачей данных проверяется текущая политика; локальная сборка ответа и публикация файла выполняются под блокировкой. При отзыве доступа во время download текущий временный файл удаляется, ранее опубликованные файлы остаются; вызов возвращает `not_found` или `write_disabled` без списка файлов.

## Why

Проверка только в начале не упорядочена с отзывом. Отмена всех выполняющихся операций сложнее блокировки и повторной проверки.

## Cost

Отзыв ждёт завершения текущей записи.
