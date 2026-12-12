"""Пакетный подбор узлов для небольшого изменения внутри транзакции синхронизации."""

import json
from collections import defaultdict
from functools import cached_property
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from atlas.records import NodeRow, SymbolLookup
    from atlas.store.db import Store


class SymbolSelection:
    """Запрошенные узлы и уже проверенные ключи, в том числе с пустым ответом."""

    def __init__(self, store: Store, languages: set[str]) -> None:
        self._store = store
        self._languages = languages
        self._seen: set[SymbolLookup] = set()
        self.nodes: dict[int, NodeRow] = {}

    def extend(self, requests: set[SymbolLookup]) -> bool:
        """Добрать узлы по новым ключам. Вернуть True, если нужен ещё один проход."""
        fresh = requests - self._seen
        if not fresh:
            return False
        # WHY: на неполном снимке тип получателя может быть ещё неизвестен.
        # Не грузим все одноимённые методы, пока можно уточнить тип.
        fallback = {q for q in fresh if q[0] in {"name", "namespace"}}
        return self._load(fresh - fallback) or self._load(fallback)

    def _load(self, fresh: set[SymbolLookup]) -> bool:
        if not fresh:
            return False
        self._seen.update(fresh)
        groups: dict[str, set[str]] = defaultdict(set)
        pairs: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for kind, value, detail in fresh:
            if kind in {"name", "member"}:
                pairs[kind].append((value, detail))
            else:
                groups[kind].add(value)
        ids: set[int] = set()
        if paths := groups["file"]:
            ids.update(
                self._ids(
                    "SELECT id FROM nodes WHERE kind='file' AND path IN (SELECT value FROM json_each(?))",
                    list(paths),
                )
            )
        if pairs["member"]:
            ids.update(
                self._ids(
                    "SELECT n.id FROM json_each(?) j CROSS JOIN nodes n "
                    "WHERE n.path=json_extract(j.value,'$[0]') AND n.qualified_name=json_extract(j.value,'$[1]')",
                    pairs["member"],
                )
            )
        if pairs["name"]:
            ids.update(
                self._ids(
                    "SELECT n.id FROM json_each(?) j CROSS JOIN nodes n "
                    "WHERE n.name=json_extract(j.value,'$[0]') AND n.codebase=json_extract(j.value,'$[1]')",
                    pairs["name"],
                )
            )
        if groups["qualified"] or groups["namespace"]:
            ids.update(self._qualified(groups["qualified"], groups["namespace"]))
        if groups["note"] or groups["directory"] or groups["folder"]:
            ids.update(
                self._notes(groups["note"], groups["directory"], groups["folder"])
            )
        before = len(self.nodes)
        for node in self._store.nodes_by_ids(ids - self.nodes.keys()).values():
            if node.language in self._languages or node.kind == "file":
                self.nodes[node.id] = node
        return len(self.nodes) > before

    def _ids(self, sql: str, values: object) -> set[int]:
        return {
            ident
            for (ident,) in self._store.execute(sql, (json.dumps(values),))
            if ident is not None
        }

    def _qualified(self, names: set[str], namespaces: set[str]) -> set[int]:
        ids = self._ids(
            "SELECT id FROM nodes WHERE lower(qualified_name) IN (SELECT value FROM json_each(?))",
            list(names),
        )
        if namespaces:
            # WHY: для решения external/unresolved достаточно одного типа с данным
            # префиксом. Диапазон от обратной косой черты до следующего символа
            # использует индекс lower(qualified_name), даже если в имени есть '_'.
            ids.update(
                self._ids(
                    "SELECT (SELECT id FROM nodes WHERE lower(qualified_name) >= j.value || char(92) "
                    "AND lower(qualified_name) < j.value || char(93) AND language='php' "
                    "AND kind IN ('class','interface','trait','enum') LIMIT 1) FROM json_each(?) j",
                    list(namespaces),
                )
            )
        # SQLite lower меняет регистр только в ASCII. Остальные имена сравниваем
        # так же, как NodeIndex, включая символы, переходящие при lower в ASCII.
        for ident, folded in self._unicode_names:
            if folded in names or (
                namespaces
                and "\\" in folded
                and folded.partition("\\")[0] in namespaces
            ):
                ids.add(ident)
        return ids

    @cached_property
    def _unicode_names(self) -> list[tuple[int, str]]:
        return [
            (ident, name.lower())
            for ident, name in self._store.execute(
                "SELECT id, qualified_name FROM nodes WHERE length(qualified_name) != length(CAST(qualified_name AS BLOB))"
            )
        ]

    def _notes(
        self, names: set[str], directories: set[str], folders: set[str]
    ) -> set[int]:
        ids: set[int] = set()
        for ident, path, aliases in self._store.execute(
            "SELECT n.id, f.path, json_extract(n.meta, '$.aliases') FROM files f "
            "CROSS JOIN nodes n ON n.file_id=f.id WHERE f.language='markdown' AND n.kind='file'"
        ):
            directory, _, filename = path.rpartition("/")
            if filename.lower().removesuffix(".md") in names or (
                names
                and aliases
                and any(str(alias).lower() in names for alias in json.loads(aliases))
            ):
                ids.add(ident)
            if directory in directories:
                directories.remove(directory)
                ids.add(ident)
            if folders:
                current = directory.lower()
                while current:
                    if current in folders:
                        folders.remove(current)
                        ids.add(ident)
                    current = current.partition("/")[2]
            if not names and not directories and not folders:
                break
        return ids
