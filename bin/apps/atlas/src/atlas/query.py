"""Запросы к графу: поиск символа, карточка узла, обходы вызовов, состояние индекса."""

import fnmatch
import json
import re
from collections import deque
from typing import TYPE_CHECKING, Any

from atlas.errors import AtlasError, ExitCode
from atlas.frameworks import routes
from atlas.scan import read_source

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from atlas.store.db import NodeRow, Store

MAX_CODE_LINES = 400
MAX_INLINE_CANDIDATES = 5
# Узлы, которые читают как атрибут объекта: у них нет вызовов, и ``incoming`` на первом шаге
# показывает обращения ``attribute``.
ATTRIBUTE_KINDS = ("method", "property", "constant")
CALL_KINDS = ("calls", "instantiates", "renders", "routes_to", "requests")
# Заметка связана с заметками ссылками; вызовов у неё нет, обход идёт только по ним.
NOTE_KINDS = ("links",)
_ROUTE_QUERY = re.compile(r"(?:([A-Z]+)\s+)?(/\S*)")
_ROUTE_CARD_KEYS = (
    "framework",
    "path",
    "methods",
    "route_name",
    "path_inferred",
    "apps",
    "controller",
    "host",
    "condition",
    "operation",
    "origin",
)

# Доказательство ребра: строка, где оно записано, происхождение и уверенность.
type Evidence = tuple[int | None, str, float]


def find(store: Store, query: str) -> list[NodeRow]:
    r"""Узлы по запросу агента.

    Понимает идентификатор узла, ``путь``, ``путь:строка``, ``путь:начало-конец`` из поля
    ``file`` ответа, полное имя (``App\\Foo``,
    ``\\App\\Foo``), ``Класс::метод`` или ``Класс.метод`` с коротким именем класса и
    короткое имя.

    Returns:
        Все подходящие узлы в порядке поиска.

    """
    query = query.strip()
    if query.startswith("[[") and query.endswith("]]"):
        query = query[2:-2].partition("|")[0].partition("#")[0].strip()
    node = store.node_by_key(query)
    if node is not None:
        return [node]
    path, _, lines = query.rpartition(":")
    line_text = lines.partition("-")[0]
    if path and line_text.isdecimal() and (nodes := store.nodes_in_file(path)):
        if len(line_text) > 18:
            return []
        return _innermost(nodes, int(line_text))
    if files := [n for n in store.nodes_in_file(query) if n.kind == "file"]:
        return files

    by_url = _routes_by_url(store, query)
    if by_url:
        return by_url
    qualified = query.lstrip("\\")
    exact = [
        n
        for n in store.nodes_by_lower_qualified_name(qualified)
        if n.language == "php" or n.qualified_name == qualified
    ]
    if exact:
        return exact
    tail = qualified
    for separator in ("::", "\\", "."):
        tail = tail.rsplit(separator, 1)[-1]
    tail = tail.lstrip("$")
    candidates = store.nodes_by_name(tail)
    if tail != qualified:
        suffix = qualified.lower()
        return [
            n
            for n in candidates
            if (
                n.qualified_name.lower().endswith(suffix)
                if n.language == "php"
                else n.qualified_name.endswith(qualified)
            )
            and n.qualified_name[: len(n.qualified_name) - len(suffix)][-1:]
            in {"", "\\", "/", "."}
        ]
    symbols = [n for n in candidates if n.kind != "file"]
    # Имя заметки без пути: ``Планы`` или ``[[Планы]]`` находит ``docs/Планы.md``.
    return symbols or [
        n
        for n in store.nodes_by_name(f"{qualified.removesuffix('.md')}.md")
        if n.language == "markdown"
    ]


def _routes_by_url(store: Store, query: str) -> list[NodeRow]:
    """Маршруты, которые обслуживают URL: ``/api/v1/x``, ``POST /api/v1/x``; лучшие по специфичности."""
    found = _ROUTE_QUERY.fullmatch(query)
    if found is None:
        return []
    method, path = found.group(1) or "", found.group(2)
    exact = [n for n in store.nodes_by_name(query) if n.kind == "route"]
    if exact:
        return exact
    best: list[NodeRow] = []
    best_score = -1
    for node in store.nodes_by_kind("route"):
        methods = tuple(str(m) for m in node.meta.get("methods", []))
        if not routes.allows(methods, method):
            continue
        matched = routes.match(
            routes.compile_path(str(node.meta.get("path", ""))), path
        )
        if matched is None or matched.score < best_score:
            continue
        if matched.score > best_score:
            best, best_score = [], matched.score
        best.append(node)
    return best


def find_one(store: Store, query: str) -> NodeRow:
    """Ровно один узел по запросу. Ошибки поиска возвращает require_one."""
    return require_one(store, query, find(store, query))


def require_one(store: Store, query: str, found: list[NodeRow]) -> NodeRow:
    """Выбрать единственный узел из уже найденных или сообщить о неоднозначности."""
    if not found:
        raise AtlasError(f"Symbol not found: {query}", ExitCode.NOT_FOUND)
    if len(found) > 1:
        raise AtlasError(
            f"Ambiguous name: {query}. Narrow it down as Class::method, full name or path:line",
            ExitCode.AMBIGUOUS,
            candidates=[_with_scope(store, summary(n), n) for n in found[:50]],
        )
    return found[0]


def location(path: str, start: int, end: int | None = None) -> str:
    """Место в файле одной строкой: ``путь:строка`` или ``путь:начало-конец``.

    >>> location("src/Acl.php", 1, 23), location("src/Acl.php", 7, 7)
    ('src/Acl.php:1-23', 'src/Acl.php:7')

    Returns:
        Путь с номером строки или диапазоном строк.
    """
    # WHY: ответ читает только агент; одна строка вместо трёх полей экономит токены,
    # а дефис не спутать с записью «строка:колонка», которую понимают редакторы.
    return f"{path}:{start}" if end is None or end == start else f"{path}:{start}-{end}"


def summary(node: NodeRow) -> dict[str, Any]:
    """Краткая карточка узла для списков: вид, имя, место; кодовая база, если не корневая."""
    result: dict[str, Any] = {
        "kind": node.kind,
        # WHY: у маршрута агенту нужен метод и путь, а не внутреннее имя фреймворка.
        "name": node.name if node.kind == "route" else node.qualified_name,
        "file": location(node.path, node.start_line, node.end_line),
    }
    if node.codebase != ".":
        result["codebase"] = node.codebase
    return result


def _with_scope(store: Store, card: dict[str, Any], node: NodeRow) -> dict[str, Any]:
    """Добавить область файла, если она не ``source``, и пометку сгенерированного файла."""
    row = store.execute(
        "SELECT scope, generated FROM files WHERE id = ?", (node.file_id,)
    ).fetchone()
    if row is not None and row[0] != "source":
        card["scope"] = str(row[0])
    if row is not None and row[1]:
        card["generated"] = True
    return card


def node_card(
    store: Store, root: Path, node: NodeRow, *, code: bool, limit: int
) -> dict[str, Any]:
    """Всё о символе за один вызов: где он, что внутри, кто его вызывает и что вызывает он."""
    card: dict[str, Any] = _with_scope(store, summary(node), node)
    if node.signature:
        card["signature"] = node.signature
    for key in (
        "extends",
        "implements",
        "traits",
        "returns",
        "directives",
        "wrapped_by",
    ):
        if key in node.meta:
            card[key] = node.meta[key]
    if node.kind == "route":
        card["route"] = {k: node.meta[k] for k in _ROUTE_CARD_KEYS if node.meta.get(k)}
    parent = store.execute(
        "SELECT source FROM edges WHERE target = ? AND kind = 'contains' LIMIT 1",
        (node.id,),
    ).fetchone()
    parent_node = store.node(int(parent[0])) if parent is not None else None
    # WHY: файл-родитель повторяет путь из ``file``; осмыслен только объемлющий символ.
    if parent_node is not None and parent_node.kind != "file":
        card["parent"] = {
            "name": parent_node.qualified_name,
            "file": location(
                parent_node.path, parent_node.start_line, parent_node.end_line
            ),
        }
    members = store.execute(
        "SELECT target FROM edges WHERE source = ? AND kind = 'contains' ORDER BY line",
        (node.id,),
    ).fetchall()
    if members:
        member_nodes = store.nodes_by_ids(member_id for (member_id,) in members)
        by_kind: dict[str, dict[str, int]] = {}
        for (member_id,) in members:
            member = member_nodes.get(int(member_id))
            if member is not None:
                by_kind.setdefault(member.kind, {}).setdefault(
                    member.name, member.start_line
                )
        card["members"] = by_kind
    if node.kind in {"host", "group"}:
        card.update(_inventory_card(store, node, limit=limit))
    for key, incoming in (("incoming", True), ("outgoing", False)):
        edges = _edges(store, node.id, incoming=incoming, limit=limit)
        if edges:
            card[key] = edges
    unresolved_refs = _unresolved_from(store, node.id)
    if unresolved_refs:
        card["unresolved"] = unresolved_refs
    if code:
        card["code"] = read_lines(root, node.path, node.start_line, node.end_line)
    return card


def _inventory_card(store: Store, node: NodeRow, *, limit: int) -> dict[str, Any]:
    """Группы выше хоста или группы и плеи, которые на них идут: «что заденет эту машину».

    ``member_of`` — все объемлющие группы, ``plays`` — плеи с ``hosts:`` на сам узел или на
    любую из этих групп. Исключение ``!группа`` ребра не даёт: оно записано в ``meta.exclude``
    плея, и плей с исключением одной из групп узла в ответ не попадает.

    Returns:
        Поля карточки ``member_of`` и ``plays``; пустой словарь, если их нет.
    """
    groups = [
        (int(row[0]), str(row[1]))
        for row in store.execute(
            """
            WITH RECURSIVE up(id) AS (
                SELECT ?
                UNION
                SELECT e.source FROM edges e JOIN up ON e.target = up.id
                WHERE e.kind = 'contains'
            )
            SELECT n.id, n.qualified_name FROM up JOIN nodes n ON n.id = up.id
            WHERE n.kind = 'group' AND n.id != ? ORDER BY n.qualified_name
            """,
            (node.id, node.id),
        )
    ]
    ids = [node.id, *(group_id for group_id, _ in groups)]
    marks = ", ".join("?" for _ in ids)
    plays = store.execute(
        f"SELECT DISTINCT e.source FROM edges e JOIN nodes p ON p.id = e.source "  # noqa: S608  # метки — литералы
        f"WHERE e.target IN ({marks}) AND e.kind = 'references' AND p.kind = 'play' "
        "ORDER BY p.path, p.start_line LIMIT ?",
        (*ids, limit),
    ).fetchall()
    result: dict[str, Any] = {}
    if groups:
        result["member_of"] = [name for _, name in groups]
    play_nodes = store.nodes_by_ids(int(row[0]) for row in plays)
    own = {name for _, name in groups} | {node.name}
    entries = [
        {
            "name": play.qualified_name,
            "file": location(play.path, play.start_line, play.end_line),
        }
        for row in plays
        if (play := play_nodes.get(int(row[0]))) is not None
        and not own & set(play.meta.get("exclude", []))
    ]
    if entries:
        result["plays"] = entries
    return result


def traverse(
    store: Store, node: NodeRow, *, incoming: bool, depth: int, limit: int
) -> list[dict[str, Any]]:
    """Обход вызовов вширь: кто вызывает узел (``incoming``) или кого вызывает он.

    Запись — символ на пути обхода, его место и строки вызова ``at``. ``depth`` выводится с
    второго уровня, вид связи ``edge`` — если это не ``calls``.

    Returns:
        Символы на пути обхода в порядке обхода вширь.
    """
    # WHY: у переменной Ansible нет вызовов, её читают и переопределяют через `references`;
    # без них `incoming` переменной был бы пуст. Дальше по цепочке идут только вызовы.
    walk_kinds: tuple[str, ...] = CALL_KINDS
    first_kinds: tuple[str, ...] = CALL_KINDS
    if node.kind == "file" and node.language == "markdown":
        walk_kinds = first_kinds = NOTE_KINDS
    elif node.kind == "variable":
        first_kinds = (*CALL_KINDS, "references")
    elif node.kind in ATTRIBUTE_KINDS:
        first_kinds = (*CALL_KINDS, "attribute")
    near, far = ("target", "source") if incoming else ("source", "target")

    def edges_sql(kinds: tuple[str, ...]) -> str:
        placeholders = ", ".join("?" for _ in kinds)
        return (
            f"SELECT {far}, kind, line, provenance, confidence FROM edges "  # noqa: S608  # имена колонок — литералы
            f"WHERE {near} = ? AND kind IN ({placeholders}) ORDER BY {far}, line"
        )

    sql, first_sql = edges_sql(walk_kinds), edges_sql(first_kinds)
    result: list[dict[str, Any]] = []
    seen = {node.id}
    queue: deque[tuple[int, int]] = deque([(node.id, 0)])
    while queue and len(result) < limit:
        current, level = queue.popleft()
        if level >= depth:
            continue
        evidence: dict[int, list[Evidence]] = {}
        kinds: dict[int, str] = {}
        for other_id, kind, line, provenance, confidence in store.execute(
            first_sql if current == node.id else sql,
            (current, *(first_kinds if current == node.id else walk_kinds)),
        ):
            if int(other_id) in seen:
                continue
            evidence.setdefault(int(other_id), []).append(
                (line, str(provenance), float(confidence))
            )
            kinds.setdefault(int(other_id), str(kind))
        neighbors = store.nodes_by_ids(evidence)
        for other_id, proofs in evidence.items():
            seen.add(other_id)
            other = neighbors.get(other_id)
            if other is None:
                continue
            entry = _linked(other, proofs)
            if level > 0:
                entry["depth"] = level + 1
            if kinds[other_id] != walk_kinds[0]:
                entry["edge"] = kinds[other_id]
            result.append(entry)
            queue.append((other_id, level + 1))
            if len(result) >= limit:
                break
    return result


def unresolved(
    store: Store, *, path: str | None, statuses: list[str], limit: int
) -> dict[str, Any]:
    """Нерешённые и неоднозначные ссылки: сводка по видам и первые записи."""
    placeholders = ", ".join("?" for _ in statuses)
    where = f"r.status IN ({placeholders})"
    params: list[Any] = list(statuses)
    if path:
        where += " AND (f.path = ? OR instr(f.path, ?) = 1)"
        params += [path, path.rstrip("/") + "/"]
    base = "FROM refs r JOIN files f ON f.id = r.file_id"
    counts = store.execute(
        f"SELECT r.status, r.kind, count(*) {base} WHERE {where} GROUP BY 1, 2 ORDER BY 3 DESC",  # фрагменты из литералов
        params,
    ).fetchall()
    rows = store.execute(
        f"SELECT f.path, r.line, r.kind, r.name, r.status, r.candidates {base} WHERE {where} "  # фрагменты из литералов
        "ORDER BY f.path, r.line LIMIT ?",
        [*params, limit],
    ).fetchall()
    candidates = candidate_groups(store, (row[5] for row in rows if row[5]))
    return {
        "counts": [{"status": s, "kind": k, "count": c} for s, k, c in counts],
        "refs": [
            {
                "file": location(p, ln),
                "kind": k,
                "name": n,
                "status": s,
                **({"candidates": candidates[c]} if c else {}),
            }
            for p, ln, k, n, s, c in rows
        ],
    }


def status(store: Store) -> dict[str, Any]:
    """Состояние индекса по группам: файлы, граф, ссылки, поиск, фреймворки."""
    # WHY: группы и разбивки в единственном числе — ключ называет измерение (``file.scope``,
    # ``search.kind``). Группу ``index`` добавляет CLI: это синхронизация, а не содержимое базы.

    def grouped(sql: str) -> dict[str, int]:
        return {str(key): int(count) for key, count in store.execute(sql)}

    def count(sql: str) -> int:
        return int(store.execute(sql).fetchone()[0])

    graph: dict[str, Any] = {
        "node": grouped("SELECT kind, count(*) FROM nodes GROUP BY kind"),
        "edge": grouped("SELECT kind, count(*) FROM edges GROUP BY kind"),
        "provenance": grouped(
            "SELECT provenance, count(*) FROM edges GROUP BY provenance"
        ),
    }
    if covered := coverage(store):
        graph["coverage"] = covered
    statuses = grouped("SELECT status, count(*) FROM refs GROUP BY status")
    refs: dict[str, Any] = {"status": statuses}
    if total := sum(statuses.values()):
        refs["resolved_share"] = round(statuses.get("resolved", 0) / total, 3)
    return {
        "file": {
            "language": grouped(
                "SELECT language, count(*) FROM files GROUP BY language"
            ),
            "codebase": grouped(
                "SELECT codebase, count(*) FROM files GROUP BY codebase"
            ),
            "scope": grouped("SELECT scope, count(*) FROM files GROUP BY scope"),
            "generated": count("SELECT count(*) FROM files WHERE generated"),
            "parse_errors": count(
                "SELECT count(*) FROM files WHERE parse_errors IS NOT NULL"
            ),
        },
        "graph": graph,
        "ref": refs,
        "search": {
            "records": count("SELECT count(*) FROM chunks"),
            "kind": grouped("SELECT kind, count(*) FROM chunks GROUP BY kind"),
        },
        "framework": json.loads(store.get_meta("frameworks") or "{}"),
    }


# Атрибуты PHP, по которым фреймворк сам вызывает класс: маршрут, консольная команда,
# обработчик шины, слушатель события. Имя сверяется по последнему сегменту.
ENTRY_ATTRIBUTES = (
    "Route",
    "AsController",
    "AsCommand",
    "AsMessageHandler",
    "AsEventListener",
    "ApiResource",
)

# Базы фреймворков и пакетов, чьих наследников вызывает сам фреймворк через контейнер:
# формы, расширения Twig, подписчики событий, валидаторы, избиратели, правила phpstan.
# Полное имя без учёта регистра; наследник через проектный класс тоже считается.
ENTRY_BASES = frozenset(
    name.lower()
    for name in (
        "Symfony\\Component\\Form\\AbstractType",
        "Symfony\\Component\\Form\\FormTypeInterface",
        "Symfony\\Component\\Form\\AbstractTypeExtension",
        "Symfony\\Component\\Form\\FormTypeExtensionInterface",
        "Twig\\Extension\\AbstractExtension",
        "Twig\\Extension\\ExtensionInterface",
        "Doctrine\\ORM\\Query\\AST\\Functions\\FunctionNode",
        "Doctrine\\DBAL\\Types\\Type",
        "Symfony\\Component\\EventDispatcher\\EventSubscriberInterface",
        "Symfony\\Component\\Validator\\ConstraintValidator",
        "Symfony\\Component\\Validator\\ConstraintValidatorInterface",
        "Symfony\\Component\\Security\\Core\\Authorization\\Voter\\Voter",
        "Symfony\\Component\\Security\\Core\\Authorization\\Voter\\VoterInterface",
        "Symfony\\Component\\Security\\Core\\User\\UserProviderInterface",
        "Symfony\\Component\\Security\\Http\\Authenticator\\AbstractAuthenticator",
        "Symfony\\Component\\Security\\Http\\Authenticator\\AuthenticatorInterface",
        "Symfony\\Component\\Security\\Http\\EntryPoint\\AuthenticationEntryPointInterface",
        "Symfony\\Component\\Serializer\\Normalizer\\NormalizerInterface",
        "Symfony\\Component\\Console\\Command\\Command",
        "Symfony\\Component\\Messenger\\Middleware\\MiddlewareInterface",
        "ApiPlatform\\State\\ProviderInterface",
        "ApiPlatform\\State\\ProcessorInterface",
        "ApiPlatform\\OpenApi\\Factory\\OpenApiFactoryInterface",
        "Monolog\\Handler\\AbstractProcessingHandler",
        "PHPStan\\Rules\\Rule",
    )
)


def _entry_files_by_base(store: Store) -> list[int]:
    """Файлы PHP-классов, которые наследуют базу из ``ENTRY_BASES`` прямо или через проект."""
    parents: dict[str, list[str]] = {}
    owners: dict[str, list[int]] = {}
    for file_id, name, meta in store.execute(
        "SELECT file_id, qualified_name, meta FROM nodes WHERE language = 'php' "
        "AND kind = 'class' AND (meta LIKE '%\"extends\"%' OR meta LIKE '%\"implements\"%')"
    ):
        data = json.loads(meta) if meta else {}
        bases: list[str] = []
        for key in ("extends", "implements"):
            value = data.get(key) or []
            bases += [value] if isinstance(value, str) else [str(v) for v in value]
        key_name = str(name).lower()
        parents[key_name] = [base.lower().lstrip("\\") for base in bases]
        owners.setdefault(key_name, []).append(int(file_id))
    memo: dict[str, bool] = {}

    def is_entry(name: str, trail: frozenset[str]) -> bool:
        if name in memo:
            return memo[name]
        found = False
        for base in parents.get(name, ()):
            if base in ENTRY_BASES or (
                base not in trail and is_entry(base, trail | {name})
            ):
                found = True
                break
        if not trail:
            memo[name] = found
        return found

    return sorted(
        {
            fid
            for name, ids in owners.items()
            if is_entry(name, frozenset())
            for fid in ids
        }
    )


def coverage(store: Store) -> dict[str, dict[str, Any]]:
    """Покрытие графа по языкам: доля файлов с символами, от которых зависит другой файл.

    Файл покрыт, если хотя бы одно доказанное ребро из другого файла ведёт в его символ:
    его вызывают, создают, наследуют или импортируют. Непокрытый файл — либо точка входа,
    либо место, где граф потерял связи. Точку входа вызывает фреймворк, и ребра к ней в коде
    нет, поэтому такие файлы считаются отдельно (``entry_points``) и в знаменатель доли
    (``share``) не входят: доля показывает полноту графа, а не число контроллеров.

    Точка входа — файл, символ которого: цель маршрута (ребро от узла-маршрута) или
    помечен атрибутом из ``ENTRY_ATTRIBUTES`` или класс наследует базу из ``ENTRY_BASES``
    (прямо или через проектный класс): подписчик, форма, расширение Twig. Догадки не засчитываются, тесты и документы
    не считаются.

    Returns:
        По языку: число файлов с символами без точек входа, число покрытых и их доля; если
        у языка есть точки входа, то и их число с числом покрытых.
    """
    patterns = [f'%\\\\{name}"%' for name in ENTRY_ATTRIBUTES]
    patterns += [f'%"{name}"%' for name in ENTRY_ATTRIBUTES]
    marks = " OR ".join("attributes LIKE ?" for _ in patterns)
    rows = store.execute(
        f"""
        WITH entry(file_id) AS (
            SELECT file_id FROM nodes WHERE attributes IS NOT NULL AND ({marks})
            UNION
            SELECT value FROM json_each(?)
            UNION
            SELECT t.file_id FROM edges e
            JOIN nodes s ON s.id = e.source AND s.kind = 'route'
            JOIN nodes t ON t.id = e.target
        ), cov AS (
            SELECT f.language AS language,
                   f.id IN (SELECT file_id FROM entry) AS is_entry,
                   EXISTS (
                       SELECT 1 FROM nodes t
                       JOIN edges e ON e.target = t.id
                       JOIN nodes s ON s.id = e.source
                       WHERE t.file_id = f.id AND s.file_id != f.id
                         AND e.kind != 'contains' AND e.provenance != 'heuristic'
                   ) AS is_covered
            FROM files f
            WHERE f.scope = 'source' AND f.language != 'markdown' AND NOT f.generated
              AND EXISTS (SELECT 1 FROM nodes n WHERE n.file_id = f.id AND n.kind != 'file')
        )
        SELECT language,
               sum(NOT is_entry), sum(NOT is_entry AND is_covered),
               sum(is_entry), sum(is_entry AND is_covered)
        FROM cov GROUP BY language ORDER BY language
        """,  # noqa: S608  # marks — одни "attributes LIKE ?", значения идут параметрами
        [*patterns, json.dumps(_entry_files_by_base(store))],
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for language, files, covered, entries, entries_covered in rows:
        item: dict[str, Any] = {"files": int(files), "covered": int(covered or 0)}
        if files:
            item["share"] = round(int(covered or 0) / int(files), 3)
        if entries:
            item["entry_points"] = {
                "files": int(entries),
                "covered": int(entries_covered or 0),
            }
        result[str(language)] = item
    return result


def affected(
    store: Store, paths: Sequence[str], *, depth: int, pattern: str | None
) -> dict[str, Any]:
    """Тесты, которых касаются изменённые файлы: обход обратных рёбер по файлам.

    Файл зависит от изменённого, если любое его ребро, кроме ``contains``, ведёт в символ
    изменённого файла. Догадки тоже засчитываются: лишний прогон теста дешевле
    пропущенного. Тестом считается файл области ``test`` или, с ``pattern``, файл,
    чей путь подходит под маску.

    Returns:
        Затронутые тесты по близости к изменениям и пути, которых нет в индексе.
    """
    known = {
        str(path): int(file_id)
        for path, file_id in store.execute("SELECT path, id FROM files")
    }
    unknown = [path for path in paths if path not in known]
    frontier = {known[path] for path in paths if path in known}
    distance = dict.fromkeys(frontier, 0)
    for level in range(1, depth + 1):
        if not frontier:
            break
        found: set[int] = set()
        batch = sorted(frontier)
        for offset in range(0, len(batch), 500):
            part = batch[offset : offset + 500]
            placeholders = ",".join("?" for _ in part)
            found.update(
                int(file_id)
                for (file_id,) in store.execute(
                    "SELECT DISTINCT s.file_id FROM nodes t "  # noqa: S608  # подставляются только знаки ?
                    "JOIN edges e ON e.target = t.id AND e.kind != 'contains' "
                    f"JOIN nodes s ON s.id = e.source WHERE t.file_id IN ({placeholders})",
                    part,
                )
            )
        frontier = found - set(distance)
        distance.update(dict.fromkeys(frontier, level))
    files = {
        int(file_id): (str(path), str(scope))
        for file_id, path, scope in store.execute("SELECT id, path, scope FROM files")
    }
    tests = sorted(
        (level, files[file_id][0])
        for file_id, level in distance.items()
        if file_id in files and _is_test(*files[file_id], pattern)
    )
    result: dict[str, Any] = {"files": [path for _, path in tests]}
    if unknown:
        result["unknown"] = unknown
    return result


def _is_test(path: str, scope: str, pattern: str | None) -> bool:
    if pattern is None:
        return scope == "test"
    return fnmatch.fnmatchcase(path, pattern)


def read_lines(root: Path, path: str, start: int, end: int) -> str:
    """Строки файла с номерами, как их показывает чтение файла; прямо с диска."""
    try:
        lines = read_source(root, path).decode("utf-8", errors="replace").splitlines()
    except OSError as error:
        return f"<cannot read file: {error}>"
    end = min(end, len(lines))
    last = min(end, start + MAX_CODE_LINES - 1)
    numbered = [f"{number}\t{lines[number - 1]}" for number in range(start, last + 1)]
    if end > last:
        numbered.append(f"... truncated: {end - last} more lines")
    return "\n".join(numbered)


def _innermost(nodes: list[NodeRow], line: int) -> list[NodeRow]:
    containing = [n for n in nodes if n.start_line <= line <= n.end_line]
    return (
        [min(containing, key=lambda n: (n.end_line - n.start_line, n.kind == "file"))]
        if containing
        else []
    )


def _edges(store: Store, node_id: int, *, incoming: bool, limit: int) -> dict[str, Any]:
    """Связи узла по видам: символ на том конце, строки связи ``at``, пометка догадки.

    Вызовы из одного символа в нескольких строках — одна запись. ``limit`` считает символы;
    не показанные сверх него — в ``more`` по видам.

    Returns:
        Связи по видам и число не показанных; пустой словарь, если связей нет.
    """
    near, far = ("target", "source") if incoming else ("source", "target")
    rows = store.execute(
        f"SELECT {far}, kind, line, provenance, confidence FROM edges "  # noqa: S608  # имена колонок — литералы
        f"WHERE {near} = ? AND kind != 'contains' ORDER BY kind, line",
        (node_id,),
    ).fetchall()
    grouped: dict[str, dict[int, list[Evidence]]] = {}
    for other_id, kind, line, provenance, confidence in rows:
        grouped.setdefault(str(kind), {}).setdefault(int(other_id), []).append(
            (line, str(provenance), float(confidence))
        )
    shown = {kind: list(others.items())[:limit] for kind, others in grouped.items()}
    nodes = store.nodes_by_ids(other for items in shown.values() for other, _ in items)
    result: dict[str, Any] = {}
    for kind, items in shown.items():
        linked = [
            _linked(nodes[other], proofs) for other, proofs in items if other in nodes
        ]
        if linked:
            result[kind] = linked
    more = {
        kind: len(others) - limit
        for kind, others in grouped.items()
        if len(others) > limit
    }
    if more:
        result["more"] = more
    return result


def _linked(node: NodeRow, proofs: list[Evidence]) -> dict[str, Any]:
    """Символ на том конце связи; ``guess`` — только если все его связи угаданы по имени."""
    entry = summary(node)
    lines = sorted({line for line, _, _ in proofs if line is not None})
    if lines:
        entry["at"] = lines
    # WHY: агенту важно одно — можно ли верить ребру. Доказанная связь идёт без пометки,
    # догадка несёт свою уверенность, чтобы её проверили чтением кода.
    if all(provenance == "heuristic" for _, provenance, _ in proofs):
        entry["guess"] = max(confidence for _, _, confidence in proofs)
    return entry


def candidate_files(store: Store, raw: str) -> list[str]:
    """Места кандидатов неоднозначной ссылки: их можно сразу передать в ``atlas node``."""
    return candidate_groups(store, (raw,))[raw]


def candidate_groups(store: Store, groups: Iterable[str]) -> dict[str, list[str]]:
    """Места узлов по спискам кандидатов в порядке, который сохранил разрешатель."""
    # WHY: сотни вызовов одного метода могут иметь один набор кандидатов.
    # На весь ответ достаточно прочитать координаты каждого узла один раз.
    parsed = {
        raw: [int(node_id) for node_id in _json_list(raw)]
        for raw in dict.fromkeys(groups)
    }
    ids = {node_id for group in parsed.values() for node_id in group}
    if not ids:
        return {raw: [] for raw in parsed}
    places = {
        node_id: location(path, start, end)
        for node_id, path, start, end in store.execute(
            "SELECT id, path, start_line, end_line FROM nodes "
            "WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),),
        )
    }
    return {
        raw: [places[node_id] for node_id in group if node_id in places]
        for raw, group in parsed.items()
    }


def _unresolved_from(store: Store, node_id: int) -> list[dict[str, Any]]:
    rows = store.execute(
        "SELECT line, kind, name, status, candidates FROM refs "
        "WHERE source = ? AND status IN ('unresolved', 'ambiguous') ORDER BY line LIMIT 30",
        (node_id,),
    ).fetchall()
    candidates = candidate_groups(store, (row[4] for row in rows if row[4]))
    return [
        {
            "line": ln,
            "kind": k,
            "name": n,
            "status": s,
            **({"candidates": candidates[c]} if c else {}),
        }
        for ln, k, n, s, c in rows
    ]


def _json_list(raw: str) -> list[Any]:
    value = json.loads(raw)
    return value if isinstance(value, list) else []
