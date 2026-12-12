---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
paths: [internal/cli/read_cmd.go, internal/cli/download_cmd.go]
---
# Частичный список сохраняет ошибки в каждом формате

## Context

Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Частичный `message download` в JSONL завершает список строкой с `partial: true` и `errors`. В JSON, TOON и human эти поля сохраняются при `--fields`.

## Why

Вывод ошибок только в stderr не входит в данные ответа для агента.

## Cost

Потребитель JSONL должен обработать завершающую строку.
