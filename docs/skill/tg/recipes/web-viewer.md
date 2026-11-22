---
title: Browse saved chats in a local browser
task: «покажи чаты в браузере», «открой веб-интерфейс tg», «посмотри сохранённую переписку через web»
writes: false
access: [none]
commands: [web]
live_checked: no
tags: [web, history, browser]
---

# Browse saved chats in a local browser

## When to use

The owner wants to browse saved chats or search saved messages in a local browser.

## Prepare

Replace `work` with the chosen profile. It needs a running Daemon and a signed-in account.

## Commands

Open the viewer on loopback. If port 1313 is occupied, choose another free local port.

```bash
tg --profile work web --listen 127.0.0.1:1313 --open --fields listen,profile
```

## Notes

Search saved messages across chats or from the current chat header. The viewer stays running until Ctrl+C.

## Pitfalls

The command above omits the token-bearing `url` from stdout. If the browser launcher fails, stop the viewer. The owner can run it in a local terminal with `--open=false` and without `--fields`, then open the returned URL there. See [Local web viewer](../references/web.md) for address and token handling.

## Verify

Check that `listen` is on loopback and `profile` matches the selected profile. The browser should show that profile's saved chats.
