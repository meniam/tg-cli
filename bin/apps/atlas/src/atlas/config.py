"""Поиск и проверка ``.atlas.json``.

Конфигурацию ищут от каталога пускового файла вверх, а не от текущего каталога: так
агент попадает в индекс своего проекта из любого места, а у каждого worktree свой индекс.
"""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atlas.errors import AtlasError, ExitCode

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

CONFIG_NAME = ".atlas.json"
CONFIG_ENV = "ATLAS_CONFIG"
SUPPORTED_VERSION = 1

_TOP_KEYS = frozenset(
    {
        "$schema",
        "version",
        "root",
        "index",
        "paths",
        "symfony",
        "ansible",
        "bridges",
        "search",
    }
)
_PATHS_KEYS = frozenset({"code", "docs", "exclude", "scopes"})
_SYMFONY_KEYS = frozenset({"apps"})
_ANSIBLE_KEYS = frozenset({"roots"})
_BRIDGES_KEYS = frozenset({"http", "http_wrappers"})
_HTTP_BRIDGE_KEYS = frozenset({"from_codebase", "path_prefix", "to_app", "rewrite"})
_REWRITE_KEYS = frozenset({"from", "to"})
_SEARCH_KEYS = frozenset(
    {
        "synonyms",
        "default_scopes",
        "scope_bonus",
        "synonym_weight",
        "stop_words",
        "identity_fields",
    }
)
_BUILTIN_SCOPES = frozenset({"source", "test", "documentation", "agent"})
_GLOB_CHARS = frozenset("*?[")


@dataclass(frozen=True, slots=True)
class HttpBridge:
    """Прокси, через который запросы одной кодовой базы уходят в контур другой."""

    from_codebase: str
    path_prefix: str
    to_app: str
    rewrite_from: str | None
    rewrite_to: str | None


@dataclass(frozen=True, slots=True)
class Config:
    """Проверенная конфигурация проекта.

    ``paths`` — относительно ``root``, ``index`` — относительно каталога ``.atlas.json``.
    """

    root: Path
    config_path: Path
    index_dir: Path
    code: tuple[str, ...]
    docs: tuple[str, ...]
    exclude: tuple[str, ...]
    scopes: Mapping[str, tuple[str, ...]]
    symfony_apps: tuple[str, ...] | None
    ansible_roots: tuple[str, ...]
    http_bridges: tuple[HttpBridge, ...]
    http_wrappers: tuple[str, ...]
    synonyms: Mapping[str, tuple[str, ...]]
    default_scopes: tuple[str, ...]
    scope_bonus: Mapping[str, int]
    synonym_weight: float
    stop_words: frozenset[str]
    identity_fields: tuple[tuple[str, ...], ...]
    paths_hash: str

    @property
    def database_path(self) -> Path:
        """Файл SQLite внутри каталога индекса."""
        return self.index_dir / "atlas.sqlite"

    @property
    def lock_path(self) -> Path:
        """Файл блокировки записи рядом с базой."""
        return self.index_dir / "atlas.lock"


def discover(launcher: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Найти ``.atlas.json`` для пускового файла.

    Путь пускового файла только приводится к абсолютному: символическая ссылка
    ``bin/atlas`` в проекте ищет конфигурацию своего проекта, даже если указывает на
    общую установку. ``ATLAS_CONFIG`` отключает поиск, это нужно тестам и отладке.

    Returns:
        Путь найденной конфигурации.

    Raises:
        AtlasError: Файл не найден; в ``details`` перечислены просмотренные каталоги.
    """
    env = os.environ if environ is None else environ
    explicit = env.get(CONFIG_ENV)
    if explicit:
        path = Path(explicit).absolute()
        if not path.is_file():
            raise AtlasError(
                f"{CONFIG_ENV} points to a missing file: {path}",
                ExitCode.NO_INDEX,
                searched=[str(path)],
            )
        return path

    searched: list[str] = []
    # WHY: absolute(), а не resolve(): resolve() развернёт символическую ссылку, и
    # ссылка из проекта на общую установку найдёт конфигурацию установки, а не проекта.
    directory = launcher.absolute().parent
    for candidate_dir in (directory, *directory.parents):
        searched.append(str(candidate_dir))
        candidate = candidate_dir / CONFIG_NAME
        if candidate.is_file():
            return candidate
    raise AtlasError(
        f"{CONFIG_NAME} not found above the launcher {launcher}",
        ExitCode.NO_INDEX,
        searched=searched,
    )


def load(config_path: Path) -> Config:
    """Прочитать и проверить конфигурацию.

    Неизвестный ключ — ошибка, а не молчаливое игнорирование: опечатка в ``paths``
    иначе выглядела бы как пустая выдача.

    Returns:
        Проверенная конфигурация проекта.

    Raises:
        AtlasError: Файл не читается, не JSON или не проходит проверку.
    """
    try:
        raw_bytes = config_path.read_bytes()
    except OSError as error:
        raise AtlasError(f"Cannot read {config_path}: {error}") from error
    try:
        data = json.loads(raw_bytes)
    except (ValueError, RecursionError) as error:
        raise AtlasError(f"{config_path}: invalid JSON: {error}") from error

    config_dir = config_path.parent
    obj = _object(data, "")
    _check_keys(obj, _TOP_KEYS, "")
    if "$schema" in obj and not isinstance(obj["$schema"], str):
        raise AtlasError("$schema: string expected")
    version = obj.get("version", SUPPORTED_VERSION)
    if type(version) is not int or version != SUPPORTED_VERSION:
        raise AtlasError(
            f"version: only {SUPPORTED_VERSION} is supported, got {version!r}"
        )

    if "index" not in obj:
        raise AtlasError(
            'index: required key, the index directory, e.g. "var/cache/atlas"'
        )
    index_dir = _index_dir(config_dir, _string(obj["index"], "index"))
    root = _root(config_dir, obj.get("root"))

    if "paths" not in obj:
        raise AtlasError("paths: required key, what to analyze (code, docs)")
    paths = _object(obj["paths"], "paths")
    _check_keys(paths, _PATHS_KEYS, "paths")
    code = _patterns(paths.get("code", []), "paths.code")
    docs = _patterns(paths.get("docs", []), "paths.docs")
    exclude = _patterns(paths.get("exclude", []), "paths.exclude")
    scopes_raw = _object(paths.get("scopes", {}), "paths.scopes")
    scopes = {
        name: _patterns(value, f"paths.scopes.{name}")
        for name, value in scopes_raw.items()
    }

    symfony_apps: tuple[str, ...] | None = None
    if "symfony" in obj:
        symfony = _object(obj["symfony"], "symfony")
        _check_keys(symfony, _SYMFONY_KEYS, "symfony")
        if "apps" in symfony:
            symfony_apps = _strings(symfony["apps"], "symfony.apps")

    ansible = _object(obj.get("ansible", {}), "ansible")
    _check_keys(ansible, _ANSIBLE_KEYS, "ansible")
    ansible_roots = _patterns(ansible.get("roots", []), "ansible.roots")
    if not code and not docs and not ansible_roots:
        raise AtlasError(
            "paths: at least one path in code, docs or ansible.roots is required"
        )

    bridges = _object(obj.get("bridges", {}), "bridges")
    _check_keys(bridges, _BRIDGES_KEYS, "bridges")
    http_bridges = tuple(
        _http_bridge(item, f"bridges.http[{index}]")
        for index, item in enumerate(_list(bridges.get("http", []), "bridges.http"))
    )
    http_wrappers = _strings(bridges.get("http_wrappers", []), "bridges.http_wrappers")

    search = _object(obj.get("search", {}), "search")
    _check_keys(search, _SEARCH_KEYS, "search")
    synonyms_raw = _object(search.get("synonyms", {}), "search.synonyms")
    synonyms = {
        term.lower(): _variants(variants, f"search.synonyms.{term}")
        for term, variants in synonyms_raw.items()
    }
    default_scopes = _default_scopes(
        _strings(search.get("default_scopes", []), "search.default_scopes"), scopes
    )

    scope_bonus = _scope_bonus(
        _object(search.get("scope_bonus", {}), "search.scope_bonus"), scopes
    )
    synonym_weight = _synonym_weight(search.get("synonym_weight", 1.0))
    stop_words = frozenset(
        word.lower()
        for word in _strings(search.get("stop_words", []), "search.stop_words")
    )

    identity_fields = _identity_fields(search.get("identity_fields", []))

    # WHY: при пересечении масок первая область побеждает. sort_keys стирает
    # порядок словаря, поэтому имена областей сохраняем и списком.
    paths_hash = hashlib.sha256(
        json.dumps(
            {
                "paths": paths,
                "scope_order": list(scopes),
                "ansible": list(ansible_roots),
                "root": str(root.resolve()),
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    return Config(
        root=root,
        config_path=config_path,
        index_dir=index_dir,
        code=code,
        docs=docs,
        exclude=exclude,
        scopes=scopes,
        symfony_apps=symfony_apps,
        ansible_roots=ansible_roots,
        http_bridges=http_bridges,
        http_wrappers=http_wrappers,
        synonyms=synonyms,
        default_scopes=default_scopes,
        scope_bonus=scope_bonus,
        synonym_weight=synonym_weight,
        stop_words=stop_words,
        identity_fields=identity_fields,
        paths_hash=paths_hash,
    )


def _default_scopes(
    entries: tuple[str, ...], scopes: Mapping[str, tuple[str, ...]]
) -> tuple[str, ...]:
    """Свои области, которые входят в поиск без ``--scope``: имена и маски имён.

    Встроенные области в поиске всегда, поэтому их имена в списке допустимы и ничего не
    меняют. Имя без маски, которого нет среди ``paths.scopes``, — опечатка и ошибка;
    маска без совпадений — нормально: ``script-*`` не обязана находить скрипты сегодня.

    Returns:
        Имена своих областей без повторов, в порядке объявления записей списка.

    Raises:
        AtlasError: Имя без маски не объявлено в ``paths.scopes`` и не встроенное.
    """
    chosen: dict[str, None] = {}
    for index, entry in enumerate(entries):
        if _GLOB_CHARS & set(entry):
            chosen.update(dict.fromkeys(n for n in scopes if fnmatchcase(n, entry)))
        elif entry in scopes:
            chosen[entry] = None
        elif entry not in _BUILTIN_SCOPES:
            raise AtlasError(
                f"search.default_scopes[{index}]: unknown scope {entry}; "
                f"declared in paths.scopes: {sorted(scopes)}"
            )
    return tuple(chosen)


def _scope_bonus(
    raw: Mapping[str, Any], scopes: Mapping[str, tuple[str, ...]]
) -> dict[str, int]:
    """Бонус области к очкам записи: имя или маска имени -> целое число.

    Маска раскрывается по встроенным и объявленным областям; записи применяются по порядку,
    поэтому более частное имя после маски её перекрывает. Имя без маски, которого нет ни
    среди встроенных, ни в ``paths.scopes``, — опечатка и ошибка.

    Returns:
        Бонус по имени области; встроенные значения по умолчанию здесь не заполняются.

    Raises:
        AtlasError: Значение не целое или имя без маски неизвестно.
    """
    known = [*sorted(_BUILTIN_SCOPES), *scopes]
    bonus: dict[str, int] = {}
    for name, value in raw.items():
        where = f"search.scope_bonus.{name}"
        if isinstance(value, bool) or not isinstance(value, int):
            raise AtlasError(f"{where}: integer expected")
        if _GLOB_CHARS & set(name):
            bonus.update({n: value for n in known if fnmatchcase(n, name)})
        elif name in known:
            bonus[name] = value
        else:
            raise AtlasError(
                f"{where}: unknown scope; built-in or declared in paths.scopes: {known}"
            )
    return bonus


def _identity_fields(value: object) -> tuple[tuple[str, ...], ...]:
    """Поля шапки, по которым опознаётся карточка: имя или группа имён.

    ``["ip", ["hypervisor", "vmid"]]``: карточка с ``ip``, названным в запросе, или с
    названными ``hypervisor`` и ``vmid`` вместе.

    Returns:
        Группы полей; одиночное имя — группа из одного поля.

    Raises:
        AtlasError: Элемент не строка и не непустой массив строк.
    """
    groups: list[tuple[str, ...]] = []
    for index, item in enumerate(_list(value, "search.identity_fields")):
        where = f"search.identity_fields[{index}]"
        names = (
            _strings(item, where) if isinstance(item, list) else (_string(item, where),)
        )
        if not names:
            raise AtlasError(f"{where}: at least one field name expected")
        groups.append(names)
    return tuple(groups)


def _synonym_weight(value: object) -> float:
    """Вес варианта из ``search.synonyms`` относительно слова запроса: число от 0 до 1."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise AtlasError("search.synonym_weight: number from 0 to 1 expected")
    if not 0 <= value <= 1:
        raise AtlasError("search.synonym_weight: number from 0 to 1 expected")
    return float(value)


def _index_dir(config_dir: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    resolved = (config_dir / path).resolve()
    if not resolved.is_relative_to(config_dir.resolve()):
        raise AtlasError(f"index: relative path escapes the config directory: {value}")
    return config_dir / path


def _root(config_dir: Path, value: object) -> Path:
    """Корень анализируемого проекта; по умолчанию каталог конфигурации."""
    if value is None:
        return config_dir
    path = Path(_string(value, "root"))
    root = path if path.is_absolute() else (config_dir / path).resolve()
    if not root.is_dir():
        raise AtlasError(f"root: directory does not exist: {root}")
    return root


def _http_bridge(value: object, where: str) -> HttpBridge:
    obj = _object(value, where)
    _check_keys(obj, _HTTP_BRIDGE_KEYS, where)
    for required in ("from_codebase", "path_prefix", "to_app"):
        if required not in obj:
            raise AtlasError(f"{where}.{required}: required key")
    rewrite_from: str | None = None
    rewrite_to: str | None = None
    if "rewrite" in obj:
        rewrite = _object(obj["rewrite"], f"{where}.rewrite")
        _check_keys(rewrite, _REWRITE_KEYS, f"{where}.rewrite")
        rewrite_from = _string(rewrite.get("from"), f"{where}.rewrite.from")
        rewrite_to = _string(rewrite.get("to"), f"{where}.rewrite.to")
        try:
            re.compile(rewrite_from).sub(rewrite_to, "")
        except (re.error, OverflowError, RecursionError, IndexError) as error:
            raise AtlasError(f"{where}.rewrite: {error}") from error
    return HttpBridge(
        from_codebase=_string(obj["from_codebase"], f"{where}.from_codebase"),
        path_prefix=_string(obj["path_prefix"], f"{where}.path_prefix"),
        to_app=_string(obj["to_app"], f"{where}.to_app"),
        rewrite_from=rewrite_from,
        rewrite_to=rewrite_to,
    )


def _check_keys(obj: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        prefix = f"{where}: " if where else ""
        raise AtlasError(
            f"{prefix}unknown keys {unknown}; allowed: {sorted(allowed)}",
            unknown_keys=unknown,
        )


def _object(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AtlasError(f"{where or 'root'}: object expected")
    return value


def _list(value: object, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise AtlasError(f"{where}: array expected")
    return value


def _string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise AtlasError(f"{where}: non-empty string expected")
    if "\0" in value or re.search(r"[\ud800-\udfff]", value):
        raise AtlasError(f"{where}: invalid character in string")
    return value


def _strings(value: object, where: str) -> tuple[str, ...]:
    return tuple(
        _string(item, f"{where}[{index}]")
        for index, item in enumerate(_list(value, where))
    )


def _variants(value: object, where: str) -> tuple[str, ...]:
    """Варианты синонима: массив строк или одна строка через запятую."""
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    return _strings(value, where)


def _patterns(value: object, where: str) -> tuple[str, ...]:
    patterns = _strings(value, where)
    for pattern in patterns:
        if pattern.startswith("/") or ".." in Path(pattern).parts:
            raise AtlasError(
                f"{where}: path must be relative and inside the project: {pattern}"
            )
    return tuple(pattern.rstrip("/") for pattern in patterns)


def schema_text() -> str:
    """JSON Schema для редактора: печатается командой ``atlas schema``."""
    return (Path(__file__).parent / "schema" / "atlas.schema.json").read_text(
        encoding="utf-8"
    )


def keys_in_schema() -> dict[str, Sequence[str]]:
    """Ключи, которые понимает проверка; тест сверяет их со схемой."""
    return {
        "": sorted(_TOP_KEYS),
        "paths": sorted(_PATHS_KEYS),
        "symfony": sorted(_SYMFONY_KEYS),
        "bridges": sorted(_BRIDGES_KEYS),
        "search": sorted(_SEARCH_KEYS),
    }
