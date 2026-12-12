"""Полнотекстовый поиск по коду и документации.

FTS5 отбирает кандидатов: по отдельному ``MATCH`` на каждое слово запроса, выше те, где
совпало больше слов, затем bm25. Окончательный порядок считается здесь по полям записи.
Ответ честно говорит, каких слов нет нигде в проекте и сколько слов совпало у каждой записи.
"""

import json
import math
import re
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from atlas import lang
from atlas.errors import AtlasError
from atlas.query import location
from atlas.text import normalize

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from atlas.store.db import Store

CANDIDATE_LIMIT = 300
# WHY: запись, где слова запроса совпали с заголовком или путём, нельзя терять только из-за
# bm25. Карточка хоста («host: stat», 20 строк) стояла 326-й среди 4694 совпадений и не
# доходила до оценки, а подъём CANDIDATE_LIMIT до 1000 стоил +95 мс на запрос. Поэтому за
# пределами CANDIDATE_LIMIT просматриваются ещё RESCUE_SCAN записей по заголовку, пути и
# символам, и до RESCUE_LIMIT из них, где совпала половина веса запроса, идут в оценку.
RESCUE_SCAN = 3000
RESCUE_LIMIT = 100
RESCUE_SHARE = 0.5
PER_FILE = 2
PREFIX_MIN_LENGTH = 4
BUILTIN_SCOPES = ("source", "test", "documentation", "agent")
# Виды записей — виды узлов графа, как в ``node``; ``section`` — раздел Markdown.
KINDS = (
    "class",
    "interface",
    "trait",
    "enum",
    "type",
    "function",
    "method",
    "file",
    "section",
)
# Места совпадения от сильного к слабому: имя из кода целиком, имя символа или заголовок,
# путь, импорты файла, текст.
MATCH_ORDER = ("exact", "name", "path", "links", "text")
_MATCH_FIELD = {
    "title": "name",
    "symbols": "name",
    "path": "path",
    "relations": "links",
    "content": "text",
}

STOP_WORDS = frozenset(
    {
        "а",
        "без",
        "в",
        "во",
        "где",
        "для",
        "до",
        "и",
        "из",
        "или",
        "как",
        "какая",
        "какие",
        "какой",
        "кто",
        "куда",
        "ли",
        "на",
        "о",
        "об",
        "от",
        "по",
        "при",
        "про",
        "с",
        "со",
        "что",
        "это",
        "через",
        "между",
        "после",
        "перед",
        "над",
        "под",
        "к",
        "ко",
        "у",
        "за",
        "же",
        "бы",
        "не",
        "нет",
        "есть",
        "был",
        "была",
        "было",
        "будет",
        "можно",
        "нужно",
        "надо",
        "этот",
        "эта",
        "эти",
        "тот",
        "та",
        "те",
        "все",
        "всё",
        "так",
        "там",
        "тут",
        "если",
        "когда",
        "чтобы",
        "также",
        "только",
        "уже",
        "ещё",
        "еще",
        "мы",
        "вы",
        "он",
        "она",
        "они",
        "его",
        "её",
        "их",
        "происходит",
        "работает",
        "устроен",
        "устроено",
        "устроена",
        "сделан",
        "сделано",
        # Глаголы вопроса «как X доходит до Y»: в коде их нет, а по редкости они весят
        # больше имён предметной области и поднимают случайные комментарии
        # («доходит» → «доход»).
        "доходит",
        "доходят",
        "попадает",
        "попадают",
        "приходит",
        "приходят",
        "проходит",
        "проходят",
        "идёт",
        "идет",
        "идут",
        "работают",
        "устроены",
        "происходят",
        "вызывается",
        "вызываются",
        "используется",
        "используются",
        "связан",
        "связана",
        "связано",
        "связаны",
        # Разговорные слова вопроса «что знаем про X»: предмета они не называют, а редкое
        # «знаем» весило 1.0 и вытесняло «хост» и «stat» (0.09 и 0.17). Проект дополняет
        # список ключом ``search.stop_words``.
        "знаем",
        "знаешь",
        "знаете",
        "знает",
        "знают",
        "знаю",
        "известно",
        "хочу",
        "хотим",
        "хотел",
        "хотела",
        "покажи",
        "покажите",
        "расскажи",
        "расскажите",
        "объясни",
        "объясните",
        "подскажи",
        "подскажите",
        "скажи",
        "скажите",
        "интересует",
        "a",
        "an",
        "and",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "of",
        "on",
        "or",
        "the",
        "to",
        "what",
        "where",
        "which",
        "who",
        "with",
    }
)
_FIELD_WEIGHTS_PHRASE = {
    "title": 120,
    "path": 90,
    "symbols": 110,
    "relations": 45,
    "content": 25,
}
_FIELD_WEIGHTS_TERM = {
    "title": 24,
    "path": 18,
    "symbols": 22,
    "relations": 9,
    "content": 5,
}
# Документы выше кода, но умеренно: при +120 большие документы, где упомянуто всё
# (docs/api-platform.md), вытесняли код из ответов на вопросы. Подобрано на стенде bench/.
_SCOPE_BONUS = {"agent": 60, "documentation": 60, "source": 10, "test": 10}
IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*(?:(?:\\|::|\.)[A-Za-z_$][\w$]*)*")
# Имена каталогов и файлов парка: node-exporter-audit, ru-db-haproxy02. Только латиница и цифры:
# русские «что-то», «по-моему» именами не считаются.
HYPHEN_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
# Адрес IPv4, при желании с маской: ``172.16.1.37``, ``10.0.0.0/8``. Для индекса это четыре
# числа через пробел, и по отдельности «172», «16» и «37» находятся в каждом втором документе.
IPV4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?(?!\w)")


@dataclass(frozen=True, slots=True)
class _Group:
    """Слово запроса и его варианты: само слово и синонимы из ``.atlas.json``."""

    word: str
    variants: tuple[str, ...]
    # Варианты из ``search.synonyms``: подмножество ``variants``, весят меньше слова запроса.
    synonyms: tuple[str, ...] = ()
    # Адрес целиком: ищется фразой из соседних слов и без префикса, ``…1.37`` не находит ``…1.370``.
    exact: bool = False


class Candidate(TypedDict):
    """Типизированный фрагмент из полнотекстового индекса."""

    kind: str
    scope: str
    path: str
    start_line: int
    end_line: int
    title: str
    symbols: list[str]
    content: str
    search_relations: str
    search_content: str
    generated: bool
    # Скалярные поля YAML-шапки документа (``files.fields``): личность карточки.
    fields: dict[str, str]


class Score(TypedDict):
    """Чистый результат ранжирования фрагмента."""

    score: int
    missed: list[str]
    coverage: float
    matched_in: list[str]
    exact: NotRequired[bool]
    exact_phrase: NotRequired[bool]
    explain: NotRequired[dict[str, Any]]
    checked: NotRequired[str]


class SearchHit(Score):
    """Результат поиска для JSON-ответа."""

    kind: str
    scope: str
    path: str
    start_line: int
    end_line: int
    title: str
    symbols: list[str]
    content: str
    generated: bool


def search(
    store: Store,
    text: str,
    *,
    synonyms: Mapping[str, Sequence[str]],
    limit: int,
    kinds: Sequence[str] = (),
    scopes: Sequence[str] = (),
    files_only: bool = False,
    custom_scopes: Sequence[str] = (),
    default_scopes: Sequence[str] = (),
    scope_bonus: Mapping[str, int] | None = None,
    synonym_weight: float = 1.0,
    explain: bool = False,
    stop_words: Collection[str] = (),
    where: Sequence[str] = (),
    identity_fields: Sequence[Sequence[str]] = (),
) -> dict[str, Any]:
    """Найти записи по запросу; с ``files_only`` — только файлы, лучшие первыми.

    Без ``scopes`` ищет по встроенным областям и по своим из ``default_scopes``
    (``search.default_scopes`` в конфигурации); явный ``scopes`` их заменяет.
    ``scope_bonus`` перекрывает встроенные бонусы областей, ``synonym_weight`` — вес варианта
    из синонимов относительно слова запроса. С ``explain`` каждая запись несёт разбор очков.
    ``where`` оставляет документы, у которых поле YAML-шапки отвечает условию
    (``checked<2026-10-01``); условия соединяются по «и». ``identity_fields`` — поля шапки,
    по которым карточка опознаётся: значение совпало со словом запроса — карточка идёт выше
    упоминаний; группа из нескольких полей (``hypervisor``, ``vmid``) совпадает целиком.

    Returns:
        JSON-совместимый ответ с результатами и сигналами полноты.

    Raises:
        AtlasError: В запросе нет значимых слов или фильтр назван неизвестным значением.
    """
    _check_filters(kinds, scopes, custom_scopes)
    conditions = _where_conditions(store, where)
    normalized = normalize(text)
    groups = _groups(normalized, synonyms, text, stop_words)
    if not groups:
        raise AtlasError(f"No meaningful words in the query: {text!r}")
    limit = max(1, min(500 if files_only else 50, limit))
    expressions = [_match_expression(group) for group in groups]
    frequencies = [
        int(
            store.execute(
                "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (e,)
            ).fetchone()[0]
        )
        for e in expressions
    ]
    missing = [
        group.word
        for group, count in zip(groups, frequencies, strict=True)
        if count == 0
    ]
    record_count = int(store.execute("SELECT count(*) FROM chunks").fetchone()[0])
    weights = _weights(record_count, frequencies)
    candidates, total = _candidates(
        store,
        expressions,
        weights,
        kinds,
        scopes or (*BUILTIN_SCOPES, *default_scopes),
        groups,
        conditions,
        broad=not scopes and sum(frequencies) > max(RESCUE_SCAN, record_count // 6),
        file_limit=limit if files_only else 0,
    )

    identifiers = [
        token
        for token in text.split()
        if IDENTIFIER.fullmatch(token) and is_code_like(token)
    ]
    identifiers += ip_addresses(text)
    names = hyphen_names(text)
    spoken = _spoken(text)
    bonuses = {**_SCOPE_BONUS, **(scope_bonus or {})}
    results: list[SearchHit] = []
    # WHY: в вопросе между именами кода могут быть предлоги. Соседство
    # нескольких имён в исходнике сильнее отдельного упоминания каждого.
    phrase = None
    if len(identifiers) > 1:
        phrase = re.compile(
            r"(?<![\w$])" + r"\s+".join(map(re.escape, identifiers)) + r"(?![\w$])"
        )
    lone = None
    if missing and len(missing) == len(groups) - 1:
        lone = next(g for g, w in zip(groups, weights, strict=True) if w)
    name_terms: frozenset[str] = frozenset()
    if len(groups) > 1 and lang.is_cyrillic(normalized):
        name_terms = frozenset(
            v
            for g in groups
            if not g.exact
            for v in g.variants
            if v not in g.synonyms or synonym_weight == 1
        )
    prefixes = tuple(v for v in name_terms if len(v) >= PREFIX_MIN_LENGTH)
    for row in candidates:
        fields = _fields(row)
        match = _score(
            fields,
            normalized,
            groups,
            weights,
            row,
            name_terms=name_terms,
            prefixes=prefixes,
            scope_bonus=bonuses,
            synonym_weight=synonym_weight,
            explain=explain,
        )
        bonus, exact = _identifier_bonus(row, identifiers)
        if exact and phrase and phrase.search(row["content"]):
            match["exact_phrase"] = True
        name_points, name_exact = _name_bonus(row, names)
        bonus += name_points
        exact = exact or name_exact
        who = _identity_bonus(row, identity_fields, spoken)
        match["score"] += bonus + who
        if "explain" in match:
            if bonus:
                match["explain"]["bonus"]["identifier"] = bonus
            if who:
                match["explain"]["bonus"]["identity"] = who
        if identifiers or names or who:
            match["exact"] = exact or bool(who)
        if len(match["missed"]) == len(groups):
            continue
        if lone and _weak_prefix(lone, match, fields["content"]):
            continue
        hit: SearchHit = {
            **match,
            "kind": row["kind"],
            "scope": row["scope"],
            "path": row["path"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
            "title": row["title"],
            "symbols": row["symbols"],
            "generated": row["generated"],
            "content": row["content"],
        }
        if checked := _checked(row):
            hit["checked"] = checked
        results.append(hit)
    # WHY: имя из кода в запросе делит выдачу на ярусы. Запись с точным вхождением
    # «AclDomain» всегда выше записи, где совпали только части «acl» и «domain» — например,
    # через путь src/Domain/Acl/, который есть у любого файла каталога.
    # Сгенерированный файл уступает ручному при том же совпадении: у заглушки генератора
    # то же имя, что у реализации, но ответа на вопрос в ней нет.
    # Покрытие сравнивается точным числом. Ярусы (все слова / больше половины веса /
    # остальное, или шаг 0.1) пробовали: на стенде bench/ recall пар из git падал
    # с 0.59 до 0.51 и 0.57.
    results.sort(
        key=lambda r: (
            -int(r.get("exact", False)),
            -int(r.get("exact_phrase", False)),
            -r["coverage"],
            r["generated"],
            -r["score"],
            r["path"],
            r["start_line"],
        )
    )
    if files_only:
        exact_hits = [r for r in results if r.get("exact")]
        files = list(dict.fromkeys(str(r["path"]) for r in (exact_hits or results)))
        meta = _meta(groups, missing, total)
        if exact_hits:
            # Точные вхождения имени нашлись: файлы, где совпали только части имени,
            # не выводятся, как у rg -l, но их число видно.
            partial = {str(r["path"]) for r in results} - set(files)
            meta["partial_files"] = len(partial)
        return {"meta": meta, "files": files[:limit]}
    limited = _limit_per_file(results, limit)
    meta = _meta(groups, missing, total)
    if explain and (stopped := _stopped(normalized, stop_words)):
        meta["stop_words"] = stopped
    # WHY: для формирования отрывка надо нормализовать строки исходника. Это нужно
    # только для записей, которые вошли в ответ, и никогда при выдаче путей.
    variants = [v for g in groups for v in g.variants]
    return {"meta": meta, "results": [_public(result, variants) for result in limited]}


def _weak_prefix(group: _Group, match: Score, content: str) -> bool:
    # WHY: если весь остальной запрос неизвестен, одного совпадения
    # по началу русского слова в тексте мало. «Квантовый» даёт «квантование».
    return (
        not match.get("exact")
        and match["matched_in"] == ["content"]
        and lang.is_cyrillic(group.word)
        and len(group.variants) == 1
        and group.word != group.variants[0]
        and not _term_pattern((group.word, *group.variants), exact=True).search(content)
    )


def _meta(groups: Sequence[_Group], missing: list[str], total: int) -> dict[str, Any]:
    """Сведения о запросе, а не записи: как понят запрос и насколько полон ответ.

    ``variants`` — только для слов, которые расширили основа, словарь или синонимы; само
    слово в своём списке не повторяется.

    Returns:
        Блок ``meta`` ответа.
    """
    meta: dict[str, Any] = {"words": [group.word for group in groups]}
    variants = {
        group.word: extra
        for group in groups
        if (extra := [v for v in group.variants if v != group.word])
    }
    if variants:
        meta["variants"] = variants
    if missing:
        meta["missing_words"] = missing
    meta["total"] = total
    return meta


def _stopped(normalized: str, stop_words: Collection[str]) -> list[str]:
    """Слова запроса, отброшенные как стоп-слова: их порядок и повторы сохранены без дублей."""
    return list(
        dict.fromkeys(
            term
            for term in normalized.split(" ")
            if len(term) >= 2 and (term in STOP_WORDS or term in stop_words)
        )
    )


_WHERE = re.compile(r"\s*([A-Za-z_][\w-]*)\s*(<=|>=|!=|=|~|<|>)\s*(.*?)\s*")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _where_conditions(store: Store, where: Sequence[str]) -> list[tuple[str, Any]]:
    """Условия ``--where`` как SQL по JSON-полю ``files.fields``.

    ``ПОЛЕ ОПЕРАТОР ЗНАЧЕНИЕ``, оператор ``<``, ``<=``, ``>``, ``>=``, ``=``, ``!=`` или
    ``~`` (поле со словами через пробел содержит слово: ``tags~план``). Число сравнивается как число, остальное как текст: даты ISO (``2026-10-01``)
    упорядочены как строки. Документ без поля условию не отвечает, в том числе при ``!=``.

    Returns:
        Фрагменты SQL с одним параметром каждый.

    Raises:
        AtlasError: Условие записано неверно или такого поля нет ни в одном документе.
    """
    if not where:
        return []
    known = sorted(
        str(row[0])
        for row in store.execute(
            "SELECT DISTINCT j.key FROM files f, json_each(f.fields) j "
            "WHERE f.fields IS NOT NULL"
        )
    )
    conditions: list[tuple[str, Any]] = []
    for expression in where:
        parsed = _WHERE.fullmatch(expression)
        if parsed is None or not parsed.group(3):
            raise AtlasError(
                f"Bad --where {expression!r}: expected FIELD OPERATOR VALUE, "
                "e.g. checked<2026-10-01",
                operators=["<", "<=", ">", ">=", "=", "!=", "~"],
            )
        field, operator, raw = parsed.groups()
        if field not in known:
            raise AtlasError(
                f"Unknown --where field {field}: no document header has it.",
                allowed_fields=known,
            )
        value = raw.strip("\"'")
        column = f"json_extract(f.fields, '$.\"{field}\"')"
        if operator == "~":
            conditions.append(
                (f"' ' || {column} || ' ' LIKE ? ESCAPE '\\'", f"% {_like(value)} %")
            )
        elif _NUMBER.fullmatch(value):
            conditions.append((f"CAST({column} AS REAL) {operator} ?", float(value)))
        else:
            conditions.append((f"{column} {operator} ?", value))
    return conditions


def _like(value: str) -> str:
    """Значение для ``LIKE`` без подстановочных знаков."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _check_filters(
    kinds: Sequence[str], scopes: Sequence[str], custom_scopes: Sequence[str]
) -> None:
    """Неизвестный вид или область — ошибка: иначе опечатка выглядит как пустая выдача."""
    known_scopes = (*BUILTIN_SCOPES, *custom_scopes)
    for scope in scopes:
        if scope not in known_scopes:
            hint = (
                f" Looks like a record kind: --kind {scope}." if scope in KINDS else ""
            )
            raise AtlasError(
                f"Unknown --scope {scope}.{hint}",
                allowed_scopes=list(known_scopes),
            )
    for kind in kinds:
        if kind not in KINDS:
            hint = (
                f" Looks like a scope: --scope {kind}." if kind in known_scopes else ""
            )
            raise AtlasError(f"Unknown --kind {kind}.{hint}", allowed_kinds=list(KINDS))


def _groups(
    normalized: str,
    synonyms: Mapping[str, Sequence[str]],
    raw: str = "",
    stop_words: Collection[str] = (),
) -> list[_Group]:
    """Слова запроса с вариантами: основа русского слова, английские термины, транслит.

    Всё это — расширение запроса; индекс не знает о русской морфологии и не должен.

    Returns:
        Значимые слова с вариантами поиска.

    """
    index = _synonym_index(synonyms)
    addresses = ip_addresses(raw)
    if addresses:
        normalized = normalize(IPV4.sub(" ", raw))
    proper = {
        normalize(token)
        for token in raw.split()
        if re.fullmatch(r"[А-ЯЁ][а-яё]+", token)
    }
    groups: list[_Group] = [
        _Group(address, (normalize(address),), exact=True) for address in addresses
    ]
    seen: set[tuple[str, ...]] = {group.variants for group in groups}
    for term in normalized.split(" "):
        if len(term) < 2 or term in STOP_WORDS or term in stop_words:
            continue
        literal = [term]
        extra: list[str] = []
        if lang.is_cyrillic(term):
            base = lang.stem(term)
            literal = [base, *lang.english(term, base)]
            for spelling in lang.spellings(base):
                literal.append(spelling)
                literal.extend(lang.english(spelling, spelling))
                extra += index.get(spelling, ())
            if term in proper:
                literal.append(lang.translit(base))
            extra += index.get(base, ())
        extra += index.get(term, ())
        words = tuple(v for v in dict.fromkeys(normalize(c) for c in literal) if v)
        from_synonyms = tuple(
            v
            for v in dict.fromkeys(normalize(c) for c in extra)
            if v and v not in words
        )
        variants = (*words, *from_synonyms)
        if not variants or variants in seen:
            continue
        seen.add(variants)
        groups.append(_Group(term, variants, from_synonyms))
    return groups


def _synonym_index(synonyms: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """Синонимы по ключу и по основе ключа: «вывел» в конфигурации сработает на «выведен».

    Запрос ищет синонимы по основе слова, поэтому ключ, написанный словом целиком, раньше
    молча не срабатывал.

    Returns:
        Варианты по ключу и по основе русского ключа.
    """
    index: dict[str, list[str]] = {}
    for key, variants in synonyms.items():
        keys = {key}
        if lang.is_cyrillic(key):
            keys.add(lang.stem(key))
        for name in keys:
            index.setdefault(name, []).extend(variants)
    return index


def _weights(total: int, frequencies: Sequence[int]) -> list[float]:
    """Вес слова запроса по редкости, от 0 до 1: частое «api» весит меньше редкого «прокс».

    Без весов запись, где совпали три общих слова, обгоняет запись с двумя редкими, и
    на вопрос по-русски первыми идут документы, где просто много слов «admin» и «api».

    Returns:
        Нормализованные веса редкости в порядке терминов.

    """
    idf = [
        math.log((total + 1) / (count + 1)) + 0.1 if count else 0.0
        for count in frequencies
    ]
    top = max(idf) or 1.0
    return [value / top for value in idf]


def _match_expression(group: _Group) -> str:
    """Выражение FTS5 для группы: варианты через OR, длинные — по префиксу."""
    parts = []
    for variant in group.variants:
        quoted = '"' + variant.replace('"', '""') + '"'
        prefix = len(variant) >= PREFIX_MIN_LENGTH and not group.exact
        parts.append(quoted + "*" if prefix else quoted)
    return " OR ".join(parts)


def _candidates(
    store: Store,
    expressions: list[str],
    weights: Sequence[float],
    kinds: Sequence[str],
    scopes: Sequence[str],
    groups: Sequence[_Group],
    conditions: Sequence[tuple[str, Any]] = (),
    *,
    file_limit: int = 0,
    broad: bool = False,
) -> tuple[list[Candidate], int]:
    """Кандидаты: лучшие по весу совпавших слов и bm25, плюс совпавшие по имени.

    Первые ``CANDIDATE_LIMIT`` идут по весу совпавших слов, затем bm25. За ними
    просматриваются ещё ``RESCUE_SCAN`` записей: те, где заголовок, путь и символы
    покрывают ``RESCUE_SHARE`` веса запроса, добираются до ``RESCUE_LIMIT`` штук. Без этого
    короткая запись с точным именем (карточка хоста) вылетала из пула из-за bm25.

    Returns:
        Кандидаты с текстами и общее число совпавших записей.
    """
    active = [(w, e) for w, e in zip(weights, expressions, strict=True) if w]
    if not active:
        return [], 0
    match = (
        "SELECT rowid AS id, rank, ? AS hits FROM chunks_fts WHERE chunks_fts MATCH ?"
    )
    hits = match
    if len(active) > 1:
        union = " UNION ALL ".join([match] * len(active))
        hits = f"SELECT id, sum(hits) AS hits, sum(rank) AS rank FROM ({union}) GROUP BY id"  # noqa: S608  # одинаковые SELECT с параметрами
    params: list[Any] = [value for pair in active for value in pair]
    if broad and not kinds and not conditions:
        # WHY: при десятках тысяч совпадений дешевле один раз взять исключённые
        # id из chunks_file, чем читать страницы chunks с текстами для каждого id.
        selection = (
            "WHERE h.id NOT IN (SELECT c.id FROM files f CROSS JOIN chunks c "
            "ON c.file_id=f.id WHERE f.scope NOT IN (SELECT value FROM json_each(?)))"
        )
        params.append(json.dumps(scopes))
    else:
        params.extend(scopes)
        scope_marks = ", ".join("?" for _ in scopes)
        filters = [f"f.scope IN ({scope_marks})"]
        if kinds:
            filters.append(f"c.kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        for fragment, value in conditions:
            filters.append(fragment)
            params.append(value)
        selection = (
            "JOIN chunks c ON c.id=h.id JOIN files f ON f.id=c.file_id WHERE "
            + " AND ".join(filters)
        )
    # COUNT и выдача используют один отфильтрованный набор id и весов.
    ranked = store.execute(
        f"WITH hits AS ({hits}), filtered AS MATERIALIZED ("  # noqa: S608  # SQL-фрагменты — литералы, значения переданы параметрами
        f"SELECT h.id, h.hits, h.rank FROM hits h {selection}) "
        "SELECT h.id, c.title, f.path, c.symbols, (SELECT count(*) FROM filtered) "
        "FROM (SELECT * FROM filtered ORDER BY hits DESC, rank ASC, id LIMIT ?) h "
        "JOIN chunks c ON c.id=h.id JOIN files f ON f.id=c.file_id "
        "ORDER BY h.hits DESC, h.rank ASC, h.id",
        [*params, CANDIDATE_LIMIT + RESCUE_SCAN],
    ).fetchall()
    if not ranked:
        return [], 0
    total = int(ranked[0][-1])
    chosen = [int(row[0]) for row in ranked[:CANDIDATE_LIMIT]]
    tail = ranked[CANDIDATE_LIMIT:]
    chosen += _rescued(tail, groups, weights)
    if file_limit and tail:
        # WHY: ограничение пула действует на записи, а -o path считает разные файлы.
        selected = set(chosen)
        paths = {row[2] for row in ranked if row[0] in selected}
        for chunk_id, _, path, *_ in tail:
            if len(paths) >= file_limit:
                break
            if path not in paths:
                chosen.append(int(chunk_id))
                paths.add(path)
    marks = ", ".join("?" for _ in chosen)
    rows = {
        int(row[0]): row[1:]
        for row in store.execute(
            "SELECT c.id, c.kind, f.scope, f.path, c.start_line, c.end_line, c.title, "  # noqa: S608  # метки позиций — литералы
            "c.symbols, c.content, f.search_relations, c.search_content, f.generated, "
            "f.fields "
            f"FROM chunks c JOIN files f ON f.id=c.file_id WHERE c.id IN ({marks})",
            chosen,
        )
    }
    rows_in_order = [rows[chunk_id] for chunk_id in chosen]
    candidates: list[Candidate] = [
        {
            "kind": kind,
            "scope": scope,
            "path": path,
            "start_line": start,
            "end_line": end,
            "title": title,
            "symbols": json.loads(symbols),
            "content": zlib.decompress(content).decode("utf-8", errors="replace"),
            "search_relations": search_relations,
            "search_content": zlib.decompress(search_content).decode("utf-8"),
            "generated": bool(generated),
            "fields": json.loads(fields) if fields else {},
        }
        for (
            kind,
            scope,
            path,
            start,
            end,
            title,
            symbols,
            content,
            search_relations,
            search_content,
            generated,
            fields,
        ) in rows_in_order
    ]
    return candidates, total


_normalize_short = lru_cache(maxsize=8192)(normalize)


def _label(value: str) -> str:
    # WHY: отбор и ранжирование повторно нормализуют одни и те же имена.
    # Тела файлов и длинные заголовки не должны оставаться в кэше между запросами.
    return _normalize_short(value) if len(value) <= 512 else normalize(value)


@lru_cache(maxsize=1024)
def _file_stem(path: str) -> str:
    return normalize(PurePosixPath(path).stem)


def _rescued(
    tail: Sequence[Sequence[Any]], groups: Sequence[_Group], weights: Sequence[float]
) -> list[int]:
    """Записи за пределом ``CANDIDATE_LIMIT``, где имя совпало с запросом.

    Заголовок, путь и символы записи покрывают долю веса запроса: слово совпало в имени —
    его вес в сумме. Берутся записи с долей не ниже ``RESCUE_SHARE``, лучшие первыми.

    Returns:
        Идентификаторы записей, не больше ``RESCUE_LIMIT``.
    """
    if not tail:
        return []
    patterns = [_term_pattern(group.variants, exact=group.exact) for group in groups]
    # WHY: normalize стоит дороже всего остального в этой функции, а пути и заголовки
    # соседних записей одного файла повторяются. Строка без единого варианта запроса
    # совпасть не может: её отбрасывает дешёвая проверка подстрокой до normalize.
    variants = tuple({v for group in groups for v in group.variants})
    needed = RESCUE_SHARE * (sum(weights) or 1.0)
    scored: list[tuple[float, int, int]] = []
    for position, (chunk_id, title, path, symbols, _total) in enumerate(tail):
        raw = f"{title} {path} {symbols}".lower()
        if not any(variant in raw for variant in variants):
            continue
        name = " ".join((_label(title), _label(path), _label(symbols)))
        covered = sum(
            weight
            for pattern, weight in zip(patterns, weights, strict=True)
            if pattern.search(name)
        )
        # Заголовок из одного термина важен даже при малом весе этого слова.
        if covered >= needed or _label(title) in variants:
            scored.append((-covered, position, int(chunk_id)))
    scored.sort()
    return [chunk_id for _, _, chunk_id in scored[:RESCUE_LIMIT]]


def _fields(row: Candidate) -> dict[str, str]:
    return {
        "title": _label(row["title"]),
        "path": _label(row["path"]),
        "symbols": _label(" ".join(row["symbols"])),
        "relations": row["search_relations"],
        "content": row["search_content"],
    }


def _score(
    fields: Mapping[str, str],
    query: str,
    groups: Sequence[_Group],
    weights: Sequence[float],
    row: Candidate,
    *,
    name_terms: frozenset[str],
    prefixes: tuple[str, ...],
    scope_bonus: Mapping[str, int],
    synonym_weight: float = 1.0,
    explain: bool = False,
) -> Score:
    """Очки записи: фраза целиком, каждое слово с весом его редкости, бонусы пути и области.

    ``coverage`` — доля суммарного веса слов запроса, найденных в записи: главный ключ
    порядка. Слово, найденное только через синоним, даёт ``synonym_weight`` своего веса.
    ``missed`` называет слова запроса, которых в записи нет. С ``explain`` в ответе
    разбор очков: фраза, слова по полям и бонусы.

    Returns:
        Оценка фрагмента и покрытие запроса.

    """
    score = 0.0
    matched_in: list[str] = []
    phrase: dict[str, int] = {}
    for name, value in fields.items():
        if value == query:
            points = _FIELD_WEIGHTS_PHRASE[name] * 2
        elif query in value:
            points = _FIELD_WEIGHTS_PHRASE[name]
        else:
            continue
        score += points
        matched_in.append(name)
        phrase[name] = points
    missed: list[str] = []
    matched_weight = 0.0
    words: dict[str, Any] = {}
    for group, weight in zip(groups, weights, strict=True):
        literal = tuple(v for v in group.variants if v not in group.synonyms)
        word_pattern = _term_pattern(literal, exact=group.exact) if literal else None
        synonym_pattern = _term_pattern(group.synonyms) if group.synonyms else None
        found: dict[str, float] = {}
        by_word = False
        for name, value in fields.items():
            if word_pattern and word_pattern.search(value):
                factor = 1.0
                by_word = True
            elif synonym_pattern and synonym_pattern.search(value) and synonym_weight:
                factor = synonym_weight
            else:
                continue
            term_points = _FIELD_WEIGHTS_TERM[name] * (0.25 + weight) * factor
            score += term_points
            matched_in.append(name)
            found[name] = round(term_points, 1)
        if found:
            matched_weight += weight if by_word else weight * synonym_weight
            words[group.word] = {
                "via": "word" if by_word else "synonym",
                "weight": round(weight, 2),
                "fields": found,
            }
        else:
            missed.append(group.word)
    bonus: dict[str, int] = {}
    stem = _file_stem(row["path"])
    if name_terms and row["scope"] == "source":
        # WHY: в вопросе по-русски порядок слов часто обратен имени в коде.
        # Учитываем и составное имя файла, и пару «владелец + метод».
        terms = set(stem.split())
        named = {
            word for word in terms if word in name_terms or word.startswith(prefixes)
        }
        if len(named) >= 2 and named == terms:
            bonus["file_name_terms"] = 120
        if row["kind"] == "method" and named:
            method = _label(row["title"].rsplit("::", 1)[-1].rsplit(".", 1)[-1])
            if named - {method} and any(
                method in group.variants and method not in group.synonyms
                for group in groups
            ):
                bonus["method_is_term"] = 40
    if stem == query:
        bonus["file_name_is_query"] = 300
    if fields["title"].endswith(query):
        bonus["title_ends_with_query"] = 160
    if row["kind"] == "section" and _leads_with(fields["title"], query):
        bonus["title_starts_with_query"] = 200
    if scope_points := scope_bonus.get(str(row["scope"]), 0):
        bonus["scope"] = scope_points
    score += sum(bonus.values())
    # Отсутствующие во всём индексе слова не участвуют в отборе FTS,
    # но при их пропуске покрытие не должно равняться единице.
    total_weight = sum(weights) + weights.count(0.0)
    result: Score = {
        "score": int(score),
        "missed": missed,
        "coverage": round(matched_weight / total_weight, 2),
        "matched_in": list(dict.fromkeys(matched_in)),
    }
    if explain:
        result["explain"] = {"phrase": phrase, "words": words, "bonus": bonus}
    return result


def _leads_with(title: str, query: str) -> bool:
    """Заголовок начинается с запроса, перед которым может стоять одно слово-квалификатор.

    ``public acl group …`` начинается с ``acl group``: так выглядит заголовок карточки
    ``public.acl_group — Группа прав ACL``. Вызывающий проверяет, что запись — раздел
    документа: у кода заголовок — полное имя, и метод класса ``Bar::run`` начинался бы с ``bar``.

    Returns:
        Заголовок (нормализованный) начинается с запроса.
    """
    if title.startswith(f"{query} ") or title == query:
        return True
    head, _, rest = title.partition(" ")
    return bool(head) and (rest.startswith(f"{query} ") or rest == query)


def name_matcher(
    text: str, synonyms: Mapping[str, Sequence[str]]
) -> Callable[[str], bool]:
    r"""Проверка «слово запроса есть в имени», с теми же вариантами, что у поиска.

    >>> in_name = name_matcher("список поставщиков", {"поставщик": ["supplier"]})
    >>> in_name("ListSuppliersHandler::handle"), in_name("EtaService::calculate")
    (True, False)

    Returns:
        Функция от короткого имени записи.
    """
    patterns = [
        _term_pattern(group.variants, exact=group.exact)
        for group in _groups(normalize(text), synonyms, text)
    ]

    def matches(name: str) -> bool:
        value = normalize(name)
        return any(pattern.search(value) for pattern in patterns)

    return matches


def is_code_like(token: str) -> bool:
    """Токен похож на имя из кода: camelCase, PascalCase, snake_case или с разделителем."""
    return bool(re.search(r"[a-z][A-Z]|_|\\|::|\.", token)) or (
        token[:1].isupper() and len(token) > 3
    )


def hyphen_names(text: str) -> list[str]:
    """Дефисные имена из запроса: ``server-info``, ``node-exporter-audit``, ``nv88-de``.

    >>> hyphen_names("server-info, снять сведения; что-то и e-mail")
    ['server-info', 'e-mail']

    Returns:
        Имена в нижнем регистре без повторов, в порядке запроса.
    """
    found: list[str] = []
    for token in text.split():
        name = token.strip(".,;:!?()[]{}\"'`").lower()
        if HYPHEN_NAME.fullmatch(name) and name not in found:
            found.append(name)
    return found


def _name_bonus(row: Candidate, names: Sequence[str]) -> tuple[int, bool]:
    """Бонус и признак точного совпадения дефисного имени с каталогом, файлом или заголовком.

    В отличие от ``_identifier_bonus``, текст записи не смотрится: слово через дефис в прозе
    («built-in», «real-time») встречается в сотнях документов и не называет ничего.

    Returns:
        Бонус и признак точного совпадения.
    """
    if not names:
        return 0, False
    parts = str(row["path"]).lower().split("/")
    stem = PurePosixPath(parts[-1]).stem
    title = str(row["title"]).lower()
    bonus = 0
    exact = False
    for name in names:
        if name in parts or name == stem:
            bonus += 300
            exact = True
        elif re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", title):
            bonus += 150
            exact = True
    return bonus, exact


IDENTITY_BONUS = 400


def _spoken(text: str) -> frozenset[str]:
    """Слова запроса как их написал человек, в нижнем регистре и без знаков по краям."""
    words = {token.strip(".,;:!?()[]{}\"'`").lower() for token in text.split()}
    return frozenset(word for word in words | set(ip_addresses(text)) if word)


def _identity_bonus(
    row: Candidate, identity_fields: Sequence[Sequence[str]], spoken: frozenset[str]
) -> int:
    """Бонус карточке, чьё поле шапки (``ip``, ``host``) названо в запросе.

    Группа из нескольких полей (``hypervisor`` и ``vmid``) совпадает, когда названы все её
    значения: каждое по отдельности ничего не опознаёт.

    Returns:
        ``IDENTITY_BONUS`` или 0.
    """
    fields = row["fields"]
    if not fields:
        return 0
    for group in identity_fields:
        values = [fields.get(name, "").lower() for name in group]
        if all(values) and all(value in spoken for value in values):
            return IDENTITY_BONUS
    return 0


def _heads_title(title: str, identifier: str) -> bool:
    """Заголовок раздела начинается с имени, возможно с квалификатором: ``public.acl_group — …``."""
    return bool(
        re.match(rf"(?:[\w$]+(?:\.|::|\\))*{re.escape(identifier)}(?![\w$])", title)
    )


def _identifier_bonus(row: Candidate, identifiers: Sequence[str]) -> tuple[int, bool]:
    """Бонус и признак точного вхождения имени из запроса в запись.

    ``AclDomain`` в запросе должен поднять класс ``AclDomain`` и места его использования
    выше класса ``SameDomainAcl``, у которого совпадают те же слова в другом порядке.

    Returns:
        Бонус и признак точного совпадения идентификатора.

    """
    bonus = 0
    exact = False
    for identifier in identifiers:
        tail = re.split(r"\\|::|\.", identifier)[-1]
        if (
            str(row["title"]).endswith(identifier)
            or tail in row["symbols"]
            or (
                row["kind"] == "section" and _heads_title(str(row["title"]), identifier)
            )
        ):
            bonus += 300
            exact = True
        elif identifier in str(row["title"]):
            bonus += 150
            exact = True
        if re.search(
            rf"(?<![\w$]){re.escape(identifier)}(?![\w$])", str(row["content"])
        ):
            bonus += 120
            exact = True
    return bonus, exact


def ip_addresses(text: str) -> list[str]:
    """Адреса IPv4 из запроса: октеты до 255, маска до 32.

    >>> ip_addresses("хост 172.16.1.37 и сеть 10.0.0.0/8, не 999.1.1.1 и не 1.2.3")
    ['172.16.1.37', '10.0.0.0/8']

    Returns:
        Адреса без повторов в порядке запроса.
    """
    found: list[str] = []
    for match in IPV4.finditer(text):
        address, _, prefix = match.group().partition("/")
        octets = [int(part) for part in address.split(".")]
        valid = max(octets) <= 255 and (not prefix or int(prefix) <= 32)
        if valid and match.group() not in found:
            found.append(match.group())
    return found


@lru_cache(maxsize=256)
def _term_pattern(variants: tuple[str, ...], *, exact: bool = False) -> re.Pattern[str]:
    alternatives = [
        re.escape(v) + ("" if len(v) >= PREFIX_MIN_LENGTH and not exact else r"(?= |$)")
        for v in variants
    ]
    return re.compile(r"(?:^| )(?:" + "|".join(alternatives) + ")")


def _snippet(content: str, variants: Sequence[str]) -> str:
    lines = content.splitlines()
    for line in lines:
        normalized = normalize(line)
        if any(variant in normalized for variant in variants):
            return line.strip()[:240]
    return (lines[0].strip() if lines else "")[:240]


def _checked(row: Candidate) -> str:
    """Дата ``checked`` из шапки документа: по ней агент называет возраст факта.

    Returns:
        Дата для первого фрагмента документа с такой шапкой, иначе пустая строка.
    """
    if row["kind"] != "section" or row["start_line"] != 1:
        return ""
    return row["fields"].get("checked", "")


def _public(result: SearchHit, variants: Sequence[str]) -> dict[str, Any]:
    """Запись ответа: что открыть, что это, затем оценки; пустое и подразумеваемое опущено."""
    path = str(result["path"])
    public: dict[str, Any] = {
        "file": location(path, int(result["start_line"]), int(result["end_line"])),
        "kind": result["kind"],
    }
    title = _short_title(str(result["title"]), path)
    if title:
        public["title" if result["kind"] == "section" else "name"] = title
    public["snippet"] = _snippet(result["content"], variants)
    public["score"] = result["score"]
    public["match"] = _strongest(result)
    if result["missed"]:
        public["missed"] = result["missed"]
        public["coverage"] = result["coverage"]
    if result["scope"] != "source":
        public["scope"] = result["scope"]
    if result["generated"]:
        public["generated"] = True
    if "checked" in result:
        public["checked"] = result["checked"]
    if "explain" in result:
        public["explain"] = result["explain"]
    return public


def _strongest(result: SearchHit) -> str:
    """Самое сильное место совпадения записи по ``MATCH_ORDER``."""
    if result.get("exact"):
        return "exact"
    found = {_MATCH_FIELD[name] for name in result["matched_in"]}
    return next((place for place in MATCH_ORDER if place in found), "text")


def _short_title(title: str, path: str) -> str | None:
    r"""Заголовок без того, что уже есть в пути.

    >>> _short_title("App\\Acl\\AclRegistry::get", "src/Acl/AclRegistry.php")
    'AclRegistry::get'
    >>> _short_title("docs/acl.md", "docs/acl.md") is None
    True

    Returns:
        Короткий заголовок или ``None``, если заголовок совпадает с путём.
    """
    if title == path:
        return None
    short = title.rsplit("\\", 1)[-1]
    # WHY: пространство имён повторяет каталоги пути; короткое имя однозначно рядом с путём.
    return short if short.split("::", 1)[0] in path else title


def _limit_per_file(results: list[SearchHit], limit: int) -> list[SearchHit]:
    limited: list[SearchHit] = []
    per_file: dict[str, int] = {}
    for result in results:
        path = str(result["path"])
        if per_file.get(path, 0) >= PER_FILE:
            continue
        limited.append(result)
        per_file[path] = per_file.get(path, 0) + 1
        if len(limited) == limit:
            break
    return limited
