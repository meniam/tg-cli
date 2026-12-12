"""Рёбра от вызова метода интерфейса к его единственной реализации.

Вызов через интерфейс статически ведёт только на объявление. Если в проекте ровно
один класс реализует интерфейс и определяет метод, добавляется догадка ``calls`` на
реализацию: она помечена ``heuristic`` и пересчитывается для затронутых языков.
"""

import json
import posixpath
from typing import TYPE_CHECKING, Any

from atlas.model import FLAG_ABSTRACT, EdgeKind, Provenance

if TYPE_CHECKING:
    from atlas.store.db import Store

VIA = "names.single-implementation"


def rebuild(store: Store, languages: set[str]) -> int:
    """Пересчитать догадки для затронутых языков и вернуть их число."""
    selected = json.dumps(sorted(languages))
    store.execute(
        "DELETE FROM edges WHERE provenance = 'heuristic' AND via = ? "
        "AND origin_file IN (SELECT id FROM files WHERE language IN (SELECT value FROM json_each(?)))",
        (VIA, selected),
    )
    rows = store.execute(
        """
        SELECT e.source, e.line, e.col, e.origin_file, m.name, i.id, i.language
        FROM edges e
        JOIN nodes m ON m.id = e.target AND m.kind = 'method'
        JOIN edges c ON c.target = m.id AND c.kind = 'contains'
        JOIN nodes i ON i.id = c.source AND i.kind = 'interface'
        WHERE e.kind = 'calls' AND i.language IN (SELECT value FROM json_each(?))
        """,
        (selected,),
    ).fetchall()
    implementations: dict[tuple[int, str], int | None] = {}
    edges: list[tuple[object, ...]] = []
    for source, line, col, origin_file, method, interface_id, language in rows:
        key = (int(interface_id), str(method))
        if key not in implementations:
            implementations[key] = _single_implementation(
                store, key[0], key[1], str(language)
            )
        target = implementations[key]
        if target is None:
            continue
        edges.append(
            (
                source,
                target,
                EdgeKind.CALLS,
                line,
                col,
                Provenance.HEURISTIC,
                0.6,
                VIA,
                origin_file,
            )
        )
    store.insert_edge_rows(edges)
    return len(edges)


def _single_implementation(
    store: Store, interface_id: int, method: str, language: str
) -> int | None:
    found = implementing_methods(store, interface_id, method, language)
    return found[0][0] if len(found) == 1 else None


def implementing_methods(
    store: Store, interface_id: int, method: str, language: str
) -> list[tuple[int, str, int, int]]:
    """Методы ``method`` у классов, реализующих интерфейс.

    Returns:
        Кортежи ``(id, путь, первая строка, последняя строка)`` по пути и строке.
    """
    if language == "php":
        # WHY: абстрактное объявление в базовом классе не даёт реализации.
        # Владелец метода известен из contains, один запрос на все классы.
        return [
            (int(row[0]), str(row[1]), int(row[2]), int(row[3]))
            for row in store.execute(
                """
                SELECT m.id, m.path, m.start_line, m.end_line
                FROM edges e
                JOIN nodes n ON n.id = e.source AND n.kind IN ('class', 'enum')
                JOIN edges c ON c.source = n.id AND c.kind = 'contains'
                JOIN nodes m ON m.id = c.target AND m.kind = 'method'
                WHERE e.target = ? AND e.kind = 'implements'
                  AND m.name = ? COLLATE NOCASE AND (m.flags & ?) = 0
                ORDER BY m.path, m.start_line
                """,
                (interface_id, method, FLAG_ABSTRACT),
            )
        ]
    classes = store.execute(
        "SELECT n.id, n.qualified_name, n.path, n.codebase FROM edges e "
        "JOIN nodes n ON n.id = e.source "
        "WHERE e.target = ? AND e.kind = 'implements' AND n.kind = 'class'",
        (interface_id,),
    ).fetchall()
    found: list[tuple[int, str, int, int]] = []
    for class_id, qualified_name, path, codebase in classes:
        qualified = f"{qualified_name}.{method}"
        if language == "go":
            row = _go_method(store, qualified, path, codebase)
        else:
            row = store.execute(
                "SELECT n.id, n.path, n.start_line, n.end_line FROM edges e "
                "JOIN nodes n ON n.id = e.target "
                "WHERE e.source = ? AND e.kind = 'contains' AND n.kind = 'method' "
                "AND lower(n.qualified_name) = lower(?)",
                (class_id, qualified),
            ).fetchone()
        if row is not None:
            found.append((int(row[0]), str(row[1]), int(row[2]), int(row[3])))
    return sorted(found, key=lambda item: (item[1], item[2]))


def _go_method(
    store: Store, qualified: str, class_path: str, codebase: str
) -> tuple[Any, ...] | None:
    """Метод Go лежит в любом файле пакета типа, а не только в файле типа."""
    directory = posixpath.dirname(class_path)
    for row in store.execute(
        "SELECT id, path, start_line, end_line FROM nodes "
        "WHERE kind = 'method' AND language = 'go' AND codebase = ? "
        "AND lower(qualified_name) = lower(?)",
        (codebase, qualified),
    ):
        if posixpath.dirname(row[1]) == directory:
            return tuple(row)
    return None
