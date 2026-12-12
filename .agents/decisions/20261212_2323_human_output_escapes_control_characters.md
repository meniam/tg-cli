---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
revises: [20261114_0031_toon_human_quiet_verbose_output_modes]
paths: [internal/output/human.go]
---
# Human-вывод экранирует управляющие символы

## Context

Решение уточняет [предыдущее решение](20261114_0031_toon_human_quiet_verbose_output_modes.md). Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

Human-вывод видимо экранирует C0, кроме `\n` и `\t`, а также DEL и C1. Метка `untrusted` объекта распространяется на всё поддерево.

## Why

Замена символов на U+FFFD теряет их значение; сырые последовательности могут управлять терминалом.

## Cost

Управляющие символы занимают больше места в выводе.
