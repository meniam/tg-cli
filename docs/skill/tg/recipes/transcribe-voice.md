---
title: Transcribe a voice message, a video note or a video
task: «расшифруй голосовое», «что сказано в кружке», «переведи голосовое в текст», «что в войсе», «расшифруй видео»
writes: true
access: [none]
commands: [message context, message transcribe, voice install, voice list]
live_checked: no
tags: [voice, transcription, reading]
---

# Transcribe a voice message, a video note or a video

## When to use

The user wants the transcript of one message.

## Prepare

Use the chosen profile and a running Daemon. Replace `@release_team` and `4711` with the visible chat and message ID.

## Commands

Check for a finished transcript on the target message first:

```bash
tg message context @release_team 4711 --local --before 0 --after 0 --fields messages.id,messages.transcription
```

If there is no stored transcript and the chat is known to be visible, check the local engine. Request transcription once the check returns `installed: true`:

```bash
tg voice install --check
tg message transcribe @release_team 4711 --wait 120s --fields id,text,source,pending,cached
```

If the result is pending, empty or failed, look for this message in the job list:

```bash
tg voice list --chat @release_team --fields next_cursor,jobs.message_id,jobs.state,jobs.reason
```

## Notes

The local engine recognises Russian. The default wait is 60 seconds, with a maximum of 600 seconds locally or 90 seconds with `--telegram`. Use Telegram transcription only on request. `cached: true` can return a previous `source: telegram` even without that flag.

## Pitfalls

If the engine check reports missing components, ask before installing them. If the job is `queued` or `running`, wait and check again. Pass `next_cursor` to `--cursor` with the same chat filter if the target job is on a later page. Read the job's `reason` on failure or skip. See [Voice transcription](../references/voice.md) for errors and recovery.

## Verify

A stored `messages.transcription` or a result with `pending: false` gives the finished transcript. Report its actual `source`. For an empty local result, `done` with `no_audio` or `no_speech` means successful processing of a recording without audio or speech.
