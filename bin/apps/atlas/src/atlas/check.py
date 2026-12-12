"""Проверка ``.atlas.json`` по индексу: что в конфигурации ничего не делает.

Опечатка в ключе синонима или в варианте не даёт ошибки: запрос просто не находит того,
что ожидали. Команда ``check`` называет такие места. Проверяется только то, что видно по
индексу и самому конфигу: какие слова запрос сам написать не может, неизвестно, поэтому ключ,
которому не отвечает ни одно слово проекта, ошибкой не считается: документы на английском,
а вопросы русские.
"""

from typing import TYPE_CHECKING, Any

from atlas.search import STOP_WORDS, _Group, _match_expression
from atlas.text import normalize

if TYPE_CHECKING:
    from atlas.config import Config
    from atlas.store.db import Store


def check(config: Config, store: Store) -> dict[str, Any]:
    """Найти в конфигурации ключи и значения, которые не сработают.

    Returns:
        ``{"ok": true}`` или ``{"ok": false}`` с группами находок: ``synonyms``, ``scopes``,
        ``stop_words``; пустые группы опущены.
    """
    found: dict[str, Any] = {}
    if synonyms := _synonyms(config, store):
        found["synonyms"] = synonyms
    if empty := _empty_scopes(config, store):
        found["scopes"] = {"empty": empty}
    if redundant := sorted(config.stop_words & STOP_WORDS):
        found["stop_words"] = {"redundant": redundant}
    return {"ok": not found, **found}


def _synonyms(config: Config, store: Store) -> dict[str, Any]:
    """Ключи, которые запрос не найдёт, и варианты, которых нет в индексе."""
    unreachable: list[dict[str, str]] = []
    dead: list[dict[str, str]] = []
    for key, variants in config.synonyms.items():
        if reason := _key_problem(key, config):
            unreachable.append({"key": key, "why": reason})
        dead.extend(
            {"key": key, "variant": variant}
            for variant in variants
            if not _occurs(store, normalize(variant))
        )
    result: dict[str, Any] = {}
    if unreachable:
        result["unreachable_keys"] = unreachable
    if dead:
        result["dead_variants"] = dead
    return result


def _key_problem(key: str, config: Config) -> str:
    """Почему ключ никогда не совпадёт со словом запроса; пусто, если совпадёт.

    Слово запроса нормализуется до одного слова в нижнем регистре, поэтому ключ из двух слов
    или с заглавными буквами не найдётся. Стоп-слово отбрасывается раньше синонимов.

    Returns:
        Причина или пустая строка.
    """
    normalized = normalize(key)
    if " " in normalized:
        return "a key is one word: the query matches synonyms word by word"
    if normalized != key:
        return f"a query word is normalized first, write the key as {normalized!r}"
    if key in STOP_WORDS or key in config.stop_words:
        return "a stop word: the query drops it before synonyms apply"
    return ""


def _occurs(store: Store, variant: str) -> bool:
    """Есть ли вариант хотя бы в одной записи индекса, по тем же правилам, что у поиска."""
    if not variant:
        return False
    expression = _match_expression(_Group(variant, (variant,)))
    row = store.execute(
        "SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 1", (expression,)
    ).fetchone()
    return row is not None


def _empty_scopes(config: Config, store: Store) -> list[str]:
    """Области из ``paths.scopes``, которым не отвечает ни один файл."""
    present = {
        str(scope) for (scope,) in store.execute("SELECT DISTINCT scope FROM files")
    }
    return [name for name in config.scopes if name not in present]
