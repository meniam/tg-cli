---
title: Diagnose semantic search and index coverage
task: «проверь семантический индекс», «почему поиск по смыслу не работает», «проверь Ollama для поиска»
writes: false
access: [none]
commands: [search index status, settings list, search]
live_checked: no
tags: [search, semantic, diagnostics, ollama]
---

# Diagnose semantic search and index coverage

## When to use

The user wants to know whether the local vector index can support semantic search.

## Prepare

Use the chosen profile with a running Daemon. These checks need no Telegram login.

## Commands

```bash
tg search index status --fields enabled,state,reason,model,coverage_measured,indexed,total,next_run_at
tg settings list --prefix semantic_search.
tg search --semantic "when does the order arrive" --limit 5 --fields vector_skipped,vector_dropped,fragments.sources
```

Replace the example query with the user's query when reviewing a search result.

## Notes

`unavailable` calls for checking Ollama at the configured endpoint. For `model_missing`, check that Ollama has the configured model. `index_empty` means the current model has no indexed fragments. That result alone cannot confirm Ollama is reachable. Check `next_run_at` before asking whether to run the indexer now.

## Pitfalls

`search index status` reads the last recorded state. The query tests the search path. `vector_skipped` explains a word-only fallback. `vector_dropped` counts candidates below the similarity threshold.

## Verify

Report `indexed` out of `total` only when `coverage_measured: true`. A fragment with `vector` in `sources` confirms that vector similarity contributed to that result. See the [semantic search reference](../references/reading.md#search-by-meaning).
