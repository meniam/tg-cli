"""Контрольные вопросы к поиску: формат, разбор и оценка ответа.

Набор вопросов лежит в проекте, и ``atlas eval`` прогоняет его по индексу этого проекта.
Один формат для всех проектов и для стенда ``bench/``: вопрос, что должно найтись и на каком
месте. Файл — JSON ``{"questions": [...]}`` или TOML ``[[query]]``.
"""

import json
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atlas.errors import AtlasError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

DEFAULT_K = 5
FETCH_LIMIT = 30


@dataclass(frozen=True, slots=True)
class Question:
    """Один вопрос: что спросить, какие пути должны найтись и какие нет."""

    id: str
    kind: str
    args: tuple[str, ...]
    expect: tuple[str, ...]
    forbid: tuple[str, ...]
    k: int


@dataclass(frozen=True, slots=True)
class Outcome:
    """Результат вопроса: место первого ожидаемого файла и первый запрещённый в первых ``k``."""

    question: Question
    rank: int | None
    forbidden: str | None
    top: tuple[str, ...]

    @property
    def passed(self) -> bool:
        """Ожидаемый файл в первых ``k`` и запрещённых там нет.

        Вопрос без ожидаемых путей отрицательный: проект ничего не знает о теме, и он
        проходит, когда выдача пуста.
        """
        if not self.question.expect:
            return not self.top
        return (
            self.rank is not None
            and self.rank <= self.question.k
            and self.forbidden is None
        )


def load(path: Path) -> list[Question]:
    """Прочитать набор вопросов из JSON или TOML.

    JSON: ``{"questions": [{"id", "kind", "args", "expect", "forbid", "k", "each"}]}``.
    Пустой ``expect`` — отрицательный вопрос: выдача должна быть пустой.
    TOML: ``[[query]]`` с теми же полями; ``type`` значит ``kind``, ``text`` — ``args``
    из одного слова, ``relevant`` — ``expect``, ``scope`` — флаги ``--scope``.
    ``each`` — список имён: на каждое по вопросу, ``{name}`` подставляется в ``id``,
    ``args``, ``expect`` и ``forbid``.

    Returns:
        Вопросы в порядке файла, шаблоны раскрыты.

    Raises:
        AtlasError: Файл не читается, не разбирается или в вопросе нет обязательного поля.
    """
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise AtlasError(f"Cannot read the questions file: {error}") from error
    try:
        if path.suffix == ".toml":
            items = tomllib.loads(raw.decode("utf-8")).get("query", [])
        else:
            items = json.loads(raw.decode("utf-8")).get("questions", [])
    except (ValueError, AttributeError, RecursionError) as error:
        raise AtlasError(f"{path}: cannot parse the questions file: {error}") from error
    if not isinstance(items, list):
        raise AtlasError(f"{path}: questions must be an array")
    questions: list[Question] = []
    for position, item in enumerate(items, start=1):
        questions.extend(_expand(item, f"{path.name} #{position}"))
    if not questions:
        raise AtlasError(f"{path}: no questions found")
    return questions


def _expand(item: object, where: str) -> list[Question]:
    if not isinstance(item, dict):
        raise AtlasError(f"{where}: question must be an object")
    raw_args = item.get("args") or ([item["text"]] if item.get("text") else [])
    if isinstance(raw_args, str):
        raw_args = [raw_args]
    if (
        not isinstance(raw_args, list)
        or not raw_args
        or not all(isinstance(a, str) for a in raw_args)
    ):
        raise AtlasError(f"{where}: args (or text) must be a non-empty list of strings")
    raw_expect = item.get("expect", item.get("relevant"))
    if not isinstance(raw_expect, list) or not all(
        isinstance(p, str) for p in raw_expect
    ):
        raise AtlasError(
            f"{where}: expect (or relevant) must list the paths to find; "
            "an empty list makes a negative question"
        )
    args: list[str] = list(raw_args)
    expect: list[str] = list(raw_expect)
    scope = item.get("scope", [])
    for name in _strings(
        [scope] if isinstance(scope, str) else scope, f"{where}.scope"
    ):
        args.extend(("--scope", name))
    base_id = str(item.get("id") or args[0])
    kind = str(item.get("kind") or item.get("type") or "query")
    forbid = _strings(item.get("forbid", []), f"{where}.forbid")
    k = item.get("k", DEFAULT_K)
    if type(k) is not int or k < 1:
        raise AtlasError(f"{where}.k: positive integer expected")
    names: Sequence[str | None] = (
        _strings(item["each"], f"{where}.each") if "each" in item else [None]
    )
    return [
        Question(
            id=base_id if name is None else f"{base_id}-{name}",
            kind=kind,
            args=tuple(_fill(a, name) for a in args),
            expect=tuple(_fill(p, name) for p in expect),
            forbid=tuple(_fill(p, name) for p in forbid),
            k=k,
        )
        for name in names
    ]


def _strings(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
        raise AtlasError(f"{where}: array of strings expected")
    return value


def _fill(text: str, name: str | None) -> str:
    return text if name is None else text.replace("{name}", name)


def missing(questions: Sequence[Question], exists: Callable[[str], bool]) -> list[str]:
    """Ожидаемые пути, которых нет на диске: опечатка в наборе, а не промах поиска.

    ``exists`` — функция от пути к проекту: ``Path.exists`` корня.

    Returns:
        Строки ``id: путь``.
    """
    return [
        f"{question.id}: {prefix}"
        for question in questions
        for prefix in question.expect
        if not exists(prefix)
    ]


def judge(question: Question, files: Sequence[str]) -> Outcome:
    """Оценить ответ: файлы без повторов в порядке выдачи."""
    rank = next(
        (
            place
            for place, path in enumerate(files, start=1)
            if any(path.startswith(prefix) for prefix in question.expect)
        ),
        None,
    )
    top = tuple(files[: question.k])
    forbidden = next(
        (
            path
            for path in top
            if any(path.startswith(prefix) for prefix in question.forbid)
        ),
        None,
    )
    return Outcome(question, rank, forbidden, top)


def report(outcomes: Sequence[Outcome], *, everything: bool) -> dict[str, Any]:
    """Сводка: сколько прошло, MRR, разбивка по видам и вопросы, которые не прошли.

    Returns:
        JSON-совместимый ответ; с ``everything`` — все вопросы, а не только упавшие.
    """
    total = len(outcomes)
    by_kind: dict[str, dict[str, int]] = {}
    for outcome in outcomes:
        entry = by_kind.setdefault(outcome.question.kind, {"passed": 0, "total": 0})
        entry["total"] += 1
        entry["passed"] += int(outcome.passed)
    passed = sum(outcome.passed for outcome in outcomes)
    positive = [o for o in outcomes if o.question.expect]
    reciprocal = sum(1 / o.rank for o in positive if o.rank is not None)
    result: dict[str, Any] = {
        "total": total,
        "passed": passed,
        "mrr": round(reciprocal / len(positive), 2) if positive else 0.0,
        "by_kind": by_kind,
    }
    shown = outcomes if everything else [o for o in outcomes if not o.passed]
    entries = [_entry(outcome) for outcome in shown]
    if everything:
        result["questions"] = entries
    elif entries:
        result["failed"] = entries
    return result


def _entry(outcome: Outcome) -> dict[str, Any]:
    question = outcome.question
    entry: dict[str, Any] = {
        "id": question.id,
        "kind": question.kind,
        "passed": outcome.passed,
        "rank": outcome.rank,
    }
    if question.k != DEFAULT_K:
        entry["k"] = question.k
    if outcome.forbidden:
        entry["forbidden"] = outcome.forbidden
    if not outcome.passed:
        entry["top"] = list(outcome.top)
    return entry
