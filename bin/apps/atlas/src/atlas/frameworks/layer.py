"""Пересборка слоя фреймворков в базе: чтение графа, правила, запись маршрутов и рёбер.

При правке PHP меняются маршруты Symfony и API Platform, при правке JS/TS — Next.js.
Мосту нужны маршруты обеих сторон, в том числе оставшиеся от прошлого прохода.
"""

import hashlib
import json
import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atlas.model import EdgeKind, NodeKind, Provenance
from atlas.scan import is_project_path
from atlas.store.db import dumps
lazy from atlas.frameworks import http, nextjs, symfony

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from atlas.config import Config
    from atlas.frameworks.routes import RouteSpec
    from atlas.store.db import Store

_SQL_BATCH = 500


@dataclass(frozen=True, slots=True)
class LayerReport:
    """Что построил слой: маршруты, их рёбра и итог моста по вызовам.

    ``requests`` — вызовы с однозначным маршрутом, ``guessed_requests`` — со связью-догадкой
    к нескольким маршрутам, ``ambiguous_requests`` и ``unmatched_requests`` — без связи.
    """

    routes: int = 0
    edges: int = 0
    requests: int = 0
    guessed_requests: int = 0
    ambiguous_requests: int = 0
    unmatched_requests: int = 0

    def as_meta(self) -> str:
        """Итог для ``meta`` базы: его показывает ``status``."""
        return json.dumps(
            {
                "routes": self.routes,
                "route_edges": self.edges,
                "requests": self.requests,
                "guessed_requests": self.guessed_requests,
                "ambiguous_requests": self.ambiguous_requests,
                "unmatched_requests": self.unmatched_requests,
            }
        )


def codebases(markers: Iterable[str]) -> list[str]:
    """Каталоги кодовых баз по маркерам (``composer.json``, ``package.json``)."""
    return sorted({posixpath.dirname(marker) or "." for marker in markers} | {"."})


def input_digests(
    config: Config, bases: Iterable[str], store: Store
) -> tuple[str, str]:
    """Отпечатки конфигураций Symfony и Next.js, включая вложенные YAML прошлого обхода."""
    root = config.root
    php = {
        root / name for name in json.loads(store.get_meta("framework_imports") or "[]")
    }
    js: set[Path] = set()
    for base in bases:
        directory = root / base
        if not is_project_path(root, directory):
            continue
        php.update(symfony.input_files(directory))
        js.update(nextjs.input_files(directory))
    return _digest(root, php) + dumps(config.symfony_apps), _digest(root, js)


def _digest(root: Path, paths: set[Path]) -> str:
    parts: list[str] = []
    for path in paths:
        if not is_project_path(root, path):
            continue
        try:
            stat = path.stat(follow_symlinks=False)
        except OSError:
            continue
        parts.append(
            f"{path.relative_to(root).as_posix()}:{stat.st_size}:{stat.st_mtime_ns}"
        )
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def rebuild(
    store: Store, config: Config, bases: Iterable[str], *, php: bool, js: bool
) -> LayerReport:
    """Обновить затронутые маршруты и сопоставить вызовы с полным набором целей."""
    # WHY: удаление маршрута каскадно удаляет его связи. Запрос мог сменить
    # цель с сохранённого маршрута на новый, поэтому мост пересчитывается целиком.
    if php:
        store.execute("DELETE FROM nodes WHERE kind = 'route' AND language = 'php'")
    if js:
        store.execute(
            "DELETE FROM nodes WHERE kind = 'route' AND language IN ('typescript','tsx','javascript')"
        )
    store.execute(
        "DELETE FROM edges WHERE provenance = 'framework' AND kind = 'requests'"
    )
    store.delete_edges_by_via("http.template-candidates")
    specs: list[tuple[str, RouteSpec]] = []
    imports: set[Path] = set()
    bases = tuple(bases)
    for base in bases:
        directory = config.root / base
        if not is_project_path(config.root, directory):
            continue
        if php and symfony.detect(directory):
            contours = symfony.read_contours(
                directory, config.symfony_apps, inputs=imports
            )
            classes, constants = _php_classes(store, base, contours)
            specs += [
                (base, spec)
                for spec in symfony.routes(contours, classes, constants, base)
            ]
        if js and nextjs.detect(directory):
            specs += [
                (base, spec) for spec in nextjs.routes(base, _next_files(store, base))
            ]
    if php:
        store.set_meta(
            "framework_imports",
            json.dumps(
                sorted(path.relative_to(config.root).as_posix() for path in imports)
            ),
        )
        store.set_meta("symfony_inputs", input_digests(config, bases, store)[0])
    written = _write_routes(store, specs)
    _write_targets(store, written)
    endpoints: list[http.Endpoint] = []
    routes = 0
    for node, base, raw in store.execute(
        "SELECT id, codebase, meta FROM nodes WHERE kind = 'route' ORDER BY key"
    ):
        routes += 1
        meta = json.loads(raw)
        if meta.get("type") != "page":
            endpoints.append(
                http.Endpoint(
                    node=node,
                    path=meta["path"],
                    methods=tuple(meta["methods"]),
                    codebase=base,
                    apps=tuple(meta.get("apps", ())),
                )
            )
    edges = store.execute(
        "SELECT count(*) FROM nodes n JOIN edges e ON e.source=n.id "
        "WHERE n.kind='route' AND e.provenance='framework'"
    ).fetchone()[0]
    report = http.link(
        _calls(store),
        endpoints,
        config.http_bridges,
        config.http_wrappers,
    )
    store.insert_edge_rows(
        (
            item.call.source,
            item.endpoint.node,
            EdgeKind.REQUESTS,
            item.call.line,
            item.call.col,
            Provenance.HEURISTIC if item.guess else Provenance.FRAMEWORK,
            item.confidence,
            item.via,
            item.call.file_id,
        )
        for item in report.links
    )
    return LayerReport(
        routes=routes,
        edges=edges,
        requests=sum(1 for item in report.links if not item.guess),
        guessed_requests=report.guessed,
        ambiguous_requests=report.ambiguous,
        unmatched_requests=report.unmatched,
    )


# --- чтение графа ---------------------------------------------------------------------


def _php_classes(
    store: Store, base: str, contours: list[symfony.Contour]
) -> tuple[list[symfony.PhpClass], dict[str, object]]:
    """Классы с атрибутами и контроллеры YAML, их методы-обработчики и константы атрибутов."""
    controllers = {
        route.controller.lstrip("\\").partition("::")[0].lower()
        for contour in contours
        for route in contour.routes
    }
    # WHY: атрибут Route бывает только у метода. Его владельца выбираем
    # вместе с контроллерами YAML, даже если на самом классе нет атрибутов.
    methods = store.execute(
        "SELECT key, qualified_name, attributes FROM nodes WHERE codebase = ? "
        "AND language = 'php' AND kind = 'method' "
        "AND (name = '__invoke' OR attributes LIKE '%Route%')",
        (base,),
    ).fetchall()
    owners = {
        str(qualified).rpartition("::")[0].lower()
        for _, qualified, attributes in methods
        if attributes
    } | controllers
    classes = {
        str(qualified).lower(): symfony.PhpClass(
            key, qualified, path, line, tuple(json.loads(attributes))
        )
        for key, qualified, path, line, attributes in store.execute(
            "SELECT key, qualified_name, path, start_line, attributes FROM nodes "
            "WHERE codebase = ? AND language = 'php' AND kind IN ('class', 'enum') "
            "AND attributes IS NOT NULL",
            (base,),
        )
    }
    for key, qualified, path, line, codebase in _in_batches(
        store,
        "SELECT key, qualified_name, path, start_line, codebase FROM nodes WHERE language = 'php' "
        "AND kind = 'class' AND lower(qualified_name) IN ({marks})",
        sorted(owners - classes.keys()),
    ):
        if codebase == base:
            classes[str(qualified).lower()] = symfony.PhpClass(
                key, qualified, path, line, ()
            )
    for key, qualified, attributes in methods:
        owner, _, name = str(qualified).rpartition("::")
        found = classes.get(owner.lower())
        if found is not None:
            found.methods[name.lower()] = (
                key,
                name,
                tuple(json.loads(attributes)) if attributes else (),
            )
    for key, qualified in _in_batches(
        store,
        "SELECT key, qualified_name FROM nodes WHERE kind = 'method' AND path IN ({marks})",
        sorted({classes[name].path for name in controllers & classes.keys()}),
    ):
        owner, _, name = str(qualified).rpartition("::")
        if (
            owner.lower() in controllers
            and (found := classes.get(owner.lower())) is not None
        ):
            found.methods.setdefault(name.lower(), (key, name, ()))
    result = list(classes.values())
    return result, _constants(store, result, base)


def _constants(
    store: Store, classes: Iterable[symfony.PhpClass], base: str
) -> dict[str, object]:
    names: set[str] = set()
    for php_class in classes:
        _const_names(php_class.attributes, names)
        for _, _, attributes in php_class.methods.values():
            _const_names(attributes, names)
    values: dict[str, object] = {}
    for qualified, meta, codebase in _in_batches(
        store,
        "SELECT qualified_name, meta, codebase FROM nodes WHERE kind = 'constant' "
        "AND lower(qualified_name) IN ({marks})",
        sorted(names),
    ):
        if codebase != base:
            continue
        value = json.loads(meta).get("value") if meta else None
        if value is not None:
            values[str(qualified).lower()] = value
    return values


def _const_names(value: object, names: set[str]) -> None:
    if isinstance(value, dict):
        const = value.get("const")
        if isinstance(const, str):
            names.add(const.lower())
        for item in value.values():
            _const_names(item, names)
    elif isinstance(value, list | tuple):
        for item in value:
            _const_names(item, names)


def _next_files(store: Store, base: str) -> list[nextjs.SourceFile]:
    prefix = "" if base in {"", "."} else f"{base}/"
    roots = ("app/", "src/app/", "pages/", "src/pages/")
    files = [
        (file_id, key, path, meta)
        for file_id, key, path, meta in store.execute(
            "SELECT file_id, key, path, meta FROM nodes WHERE kind = 'file' AND codebase = ? "
            "AND language IN ('typescript', 'tsx', 'javascript')",
            (base,),
        )
        if str(path).removeprefix(prefix).startswith(roots)
    ]
    symbols: dict[int, dict[str, tuple[str, str]]] = {}
    for file_id, key, qualified, meta in _in_batches(
        store,
        "SELECT file_id, key, qualified_name, meta FROM nodes WHERE file_id IN ({marks}) "
        "AND kind IN ('function', 'constant', 'class')",
        [file_id for file_id, *_ in files],
    ):
        alias = json.loads(meta).get("alias", "") if meta else ""
        symbols.setdefault(file_id, {})[str(qualified)] = (str(key), str(alias))
    return [
        nextjs.SourceFile(
            path=str(path),
            key=str(key),
            exports=(json.loads(meta).get("exports", {}) if meta else {}),
            symbols=symbols.get(file_id, {}),
        )
        for file_id, key, path, meta in files
    ]


def _calls(store: Store) -> list[http.Call]:
    return [
        http.Call(
            source=source,
            file_id=file_id,
            codebase=codebase,
            callee=callee,
            method=method,
            path=path,
            line=line,
            col=col,
        )
        for source, file_id, codebase, callee, method, path, line, col in store.execute(
            "SELECT h.source, h.file_id, f.codebase, h.callee, h.method, h.path, h.line, "
            "h.col FROM http_calls h JOIN files f ON f.id = h.file_id"
        )
    ]


# --- запись ---------------------------------------------------------------------------


def _write_routes(
    store: Store, specs: list[tuple[str, RouteSpec]]
) -> list[tuple[int, int, str, RouteSpec]]:
    """Записать узлы маршрутов; вернуть id узла, id файла, кодовую базу и маршрут."""
    owners = _owners(store, {spec.owner for _, spec in specs})
    written: list[tuple[int, int, str, RouteSpec]] = []
    used: set[str] = set()
    for base, spec in sorted(
        specs,
        key=lambda item: (item[1].owner, item[1].line, item[1].title, item[1].name),
    ):
        owner = owners.get(spec.owner)
        if owner is None:
            continue
        file_id, path, language = owner
        qualified = spec.name or spec.title
        key = f"{NodeKind.ROUTE}:{path}:{qualified}"
        suffix = 2
        while key in used:
            key = f"{NodeKind.ROUTE}:{path}:{qualified}#{suffix}"
            suffix += 1
        used.add(key)
        meta: dict[str, Any] = {
            "framework": spec.framework,
            "path": spec.path,
            "methods": list(spec.methods),
            **spec.meta,
        }
        if spec.name:
            meta["route_name"] = spec.name
        if spec.apps:
            meta["apps"] = sorted(spec.apps)
        cursor = store.execute(
            "INSERT INTO nodes (key, file_id, kind, name, qualified_name, path, codebase, "
            "language, start_line, end_line, flags, meta) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                key,
                file_id,
                NodeKind.ROUTE,
                spec.title,
                qualified,
                path,
                base,
                language,
                spec.line,
                spec.line,
                dumps(meta),
            ),
        )
        written.append((int(cursor.lastrowid or 0), file_id, base, spec))
    return written


def _owners(store: Store, keys: set[str]) -> dict[str, tuple[int, str, str]]:
    found: dict[str, tuple[int, str, str]] = {}
    for key, file_id, path, language in _in_batches(
        store,
        "SELECT key, file_id, path, language FROM nodes WHERE key IN ({marks})",
        sorted(keys),
    ):
        found[str(key)] = (int(file_id), str(path), str(language))
    return found


def _write_targets(
    store: Store, written: list[tuple[int, int, str, RouteSpec]]
) -> None:
    """Рёбра от маршрутов к обработчикам и классам; цель ищется по ключу, затем по имени."""
    keys = {
        key for *_, spec in written for target in spec.targets for key in target.keys
    }
    names = {
        name.lower()
        for *_, spec in written
        for target in spec.targets
        for name in target.names
    }
    by_key = _ids_by(store, "key", keys)
    by_name = _ids_by(store, "lower(qualified_name)", names)
    rows: list[tuple[Any, ...]] = []
    for node, file_id, base, spec in written:
        for target in spec.targets:
            found = next(
                (by_key[base, key] for key in target.keys if (base, key) in by_key),
                None,
            )
            if found is None:
                found = next(
                    (
                        by_name[base, name.lower()]
                        for name in target.names
                        if (base, name.lower()) in by_name
                    ),
                    None,
                )
            if found is None:
                continue
            rows.append(
                (
                    node,
                    found,
                    target.edge,
                    spec.line,
                    0,
                    Provenance.FRAMEWORK,
                    1.0,
                    target.via,
                    file_id,
                )
            )
    store.insert_edge_rows(rows)


def _ids_by(store: Store, column: str, values: set[str]) -> dict[tuple[str, str], int]:
    found: dict[tuple[str, str], int] = {}
    template = f"SELECT {column}, id, codebase FROM nodes WHERE {column} IN ({{marks}}) AND kind != 'route'"  # noqa: S608  # колонка — литерал вызывающего
    for value, node, base in _in_batches(store, template, sorted(values)):
        found.setdefault((base, str(value)), int(node))
    return found


def _in_batches(store: Store, template: str, values: list[Any]) -> Iterator[Any]:
    """Строки запроса с ``IN ({marks})`` по пачкам значений: у SQLite предел параметров."""
    for start in range(0, len(values), _SQL_BATCH):
        chunk = values[start : start + _SQL_BATCH]
        sql = template.format(marks=",".join("?" * len(chunk)))
        yield from store.execute(sql, chunk)
