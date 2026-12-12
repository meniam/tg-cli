---
decided: 2026-12-12
decided_by: {name: "Evgenii Miazin", email: eugene.myazin@gmail.com, github: meniam}
confirmed: yes
paths: [internal/voice/gigaam/install.go]
---
# Установка voice удерживает блокировку каталога

## Context

Владелец делегировал выбор: «Решения сам прими я не разбираюсь».

## Decision

`voice install` берёт `flock` на `<root>/.install.lock`; второй процесс сразу завершает работу с кодом 1 и сообщением `another voice install is running`.

## Why

Ожидание без срока хуже явного отказа и может скрыть параллельную установку.

## Cost

Файл блокировки остаётся в каталоге; повторную установку нужно запустить снова.
