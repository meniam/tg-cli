---
title: Find a message in Saved Messages
task: «найди в Избранном», «найди сохранённое по тегу», «поищи в сохранённых сообщениях»
writes: false
access: [none]
commands: [saved list, saved tags, saved search]
live_checked: no
tags: [saved, search, reading]
---

# Find a message in Saved Messages

## When to use

The user wants to find something in their Telegram Saved Messages by text, source or tag.

## Prepare

Use the chosen profile with a running Daemon and a Telegram login.

## Commands

Search by text:

```bash
tg saved search "release checklist" --limit 20
```

If the user named a source or tag, find the source with `saved list` and the tag emoji with `saved tags`:

```bash
tg saved list
tg saved tags --peer @release_team
tg saved search "release checklist" --peer @release_team --tag '📌' --limit 20
```

Replace the query, source and tag with the requested values. Use only the requested filters.

## Notes

Use `--tag` without a text query to search by tag alone. Use `saved history` to browse a source without a query or tag. See `tg schema saved` and `docs/cli/saved.md`.

## Pitfalls

A filtered page can be empty. If it has `next_cursor`, pass it to `--cursor` with the same filters. Closed sources are excluded.

## Verify

Check the returned `messages` for the requested text or tag query. Report the matching message rather than a tag or source listing.
