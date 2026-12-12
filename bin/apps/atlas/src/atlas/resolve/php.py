"""Правила разрешения php; работают на снимке графа."""

from typing import TYPE_CHECKING

from atlas.model import Language, NodeKind, Provenance, RefStatus
from atlas.resolve.common import (
    _EXTERNAL,
    _MAX_HIERARCHY,
    _TYPE_KINDS,
    _UNRESOLVED,
    BaseResolver,
    Resolution,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from atlas.records import RefRow
    from atlas.resolve.index import NodeIndex


# У встроенных методов enum нет собственного узла.
_ENUM_BUILTINS = frozenset({"cases", "from", "tryfrom"})


class PhpResolver(BaseResolver):
    """Разрешение ссылок языка php."""

    def __init__(self, index: NodeIndex) -> None:
        super().__init__(index)
        self._file_id: int | None = None
        self._types: dict[str, Resolution] = {}

    def resolve(self, ref: RefRow) -> Resolution:
        """Разрешить ссылку PHP."""
        # WHY: разные методы обходят одних и тех же предков. При смене файла
        # нужно повторить выбор кодовой базы и собрать зависимости заново.
        if self._file_id != ref.file_id:
            self._file_id = ref.file_id
            self._types.clear()
        context = ref.context
        if "fqcn" in context:
            return self._php_type(str(context["fqcn"]), ref)
        if candidates := context.get("functions"):
            for candidate in candidates:
                found = [
                    n
                    for n in self._lower_qn(candidate)
                    if n.language == Language.PHP and n.kind == "function"
                ]
                if len(found) == 1:
                    return Resolution(
                        RefStatus.RESOLVED,
                        found[0],
                        Provenance.RESOLVED,
                        0.95,
                        "php.function",
                    )
                if found:
                    return self._ambiguous(found)
            # WHY: неполное имя функции PHP ищет сначала в namespace, потом глобально;
            # не найдена ни там, ни там — это встроенная функция или функция пакета.
            if any("\\" not in candidate for candidate in candidates):
                return _EXTERNAL
            return self._php_missing(candidates[0])
        receiver = context.get("recv")
        if receiver == "type":
            return self._php_method_on(str(context["type"]), ref, "php.receiver.type")
        if receiver == "prop":
            prop_type = self._php_property_type(
                str(context["type"]), str(context["prop"]), ref
            )
            if prop_type is not None:
                return self._php_method_on(prop_type, ref, "php.receiver.property")
        return self._by_unique_name(ref, NodeKind.METHOD, Language.PHP)

    def _php_type(self, fqcn: str, ref: RefRow) -> Resolution:
        if fqcn not in self._types:
            self._types[fqcn] = self._find_type(fqcn, ref)
        return self._types[fqcn]

    def _find_type(self, fqcn: str, ref: RefRow) -> Resolution:
        found = [
            n
            for n in self._lower_qn(fqcn)
            if n.language == Language.PHP and n.kind in _TYPE_KINDS
        ]
        if len(found) == 1:
            return Resolution(
                RefStatus.RESOLVED, found[0], Provenance.RESOLVED, 0.95, "php.fqcn"
            )
        if found:
            source_codebase = self._codebase_of(ref.path)
            same = [
                n
                for n in found
                if n.codebase == source_codebase and "/tests/" not in f"/{n.path}"
            ]
            if len(same) == 1:
                return Resolution(
                    RefStatus.RESOLVED,
                    same[0],
                    Provenance.RESOLVED,
                    0.9,
                    "php.fqcn.codebase",
                )
            return self._ambiguous(found)
        return self._php_missing(fqcn)

    def _php_missing(self, fqcn: str) -> Resolution:
        """Имени нет в индексе: внешний код, если namespace не проектный."""
        namespace = fqcn.split("\\", 1)[0].lower()
        return (
            _UNRESOLVED
            if "\\" in fqcn and self._index.has_php_namespace(namespace)
            else _EXTERNAL
        )

    def _php_hierarchy(
        self, fqcn: str, ref: RefRow
    ) -> Iterable[tuple[str, Resolution]]:
        """Тип и его предки с тем же выбором кодовой базы, что и у ссылки на тип."""
        stack = [fqcn]
        seen: set[str] = set()
        while stack and len(seen) < _MAX_HIERARCHY:
            current = stack.pop()
            key = current.lower()
            if key in seen:
                continue
            seen.add(key)
            resolved = self._php_type(current, ref)
            yield current, resolved
            node = resolved.target
            if node is None:
                continue
            # WHY: метод из вложенного трейта перекрывает метод родителя, а метод
            # предка важнее объявления в интерфейсе самого класса.
            for relation in ("implements", "extends", "traits"):
                stack.extend(reversed(node.meta.get(relation, ())))

    def _php_method_on(self, fqcn: str, ref: RefRow, via: str) -> Resolution:
        external_ancestor = False
        for current, resolved in self._php_hierarchy(fqcn, ref):
            node = resolved.target
            if node is None:
                if resolved.status == RefStatus.AMBIGUOUS:
                    return resolved
                external_ancestor |= resolved.status == RefStatus.EXTERNAL
                continue
            members = [
                n
                for n in self._lower_qn(f"{current}::{ref.name}")
                if n.kind == "method" and n.path == node.path
            ]
            if len(members) > 1:
                return self._ambiguous(members)
            if members:
                confidence = 0.95 if current == fqcn else 0.9
                return Resolution(
                    RefStatus.RESOLVED, members[0], Provenance.RESOLVED, confidence, via
                )
            if node.kind == "enum" and ref.name.lower() in _ENUM_BUILTINS:
                # WHY: у обычного enum from() может быть объявлен явно. Только
                # при отсутствии метода ведём вызов в сам enum для incoming/affected.
                return Resolution(
                    RefStatus.RESOLVED,
                    node,
                    Provenance.RESOLVED,
                    0.95,
                    "php.enum-builtin",
                )
        return _EXTERNAL if external_ancestor else _UNRESOLVED

    def _php_property_type(self, fqcn: str, prop: str, ref: RefRow) -> str | None:
        for _, resolved in self._php_hierarchy(fqcn, ref):
            node = resolved.target
            if node is None:
                continue
            props = node.meta.get("props", {})
            if prop in props:
                return str(props[prop])
        return None
