"""Правила разрешения Ansible: роль, файл, handler, группа; работают на снимке графа."""

from typing import TYPE_CHECKING

from atlas.model import NodeKind, Provenance, RefStatus
from atlas.resolve.common import _EXTERNAL, _UNRESOLVED, BaseResolver, Resolution
lazy from atlas.parse.ansible import layout

if TYPE_CHECKING:
    from atlas.records import NodeRow, RefRow
    from atlas.resolve.index import NodeIndex

_MEMBER_KINDS = {
    "member-role": NodeKind.ROLE,
    "member-group": NodeKind.GROUP,
    "member-host": NodeKind.HOST,
}
_INVENTORY_KINDS = frozenset({NodeKind.GROUP, NodeKind.HOST})


class AnsibleResolver(BaseResolver):
    """Разрешение ссылок языка ansible по ключу ``ansible`` в контексте ссылки."""

    def __init__(self, index: NodeIndex) -> None:
        super().__init__(index)
        self._ranked: dict[tuple[str, str, str], list[NodeRow]] = {}

    def resolve(self, ref: RefRow) -> Resolution:
        """Разрешить ссылку Ansible."""
        rule = str(ref.context.get("ansible", ""))
        root = str(ref.context.get("root", ""))
        match rule:
            case "file":
                return self._file(ref)
            case "role":
                return self._by_name(ref.name, {NodeKind.ROLE}, root, "ansible.role")
            case "hosts":
                return self._by_name(
                    ref.name, _INVENTORY_KINDS, root, "ansible.inventory"
                )
            case "var":
                return self._variable(ref, str(ref.context.get("scope", "")))
            case "override":
                return self._override(ref)
            case "handler":
                return self._handler(ref, str(ref.context.get("scope", "")), root)
            case _ if rule in _MEMBER_KINDS:
                return self._by_name(
                    ref.name, {_MEMBER_KINDS[rule]}, root, f"ansible.{rule}"
                )
        return _UNRESOLVED

    def _file(self, ref: RefRow) -> Resolution:
        """Первый существующий путь из кандидатов: относительно файла, затем роли."""
        for candidate in ref.context.get("names", [ref.name]):
            node = self._file_node(candidate)
            if node is not None:
                return Resolution(
                    RefStatus.RESOLVED, node, Provenance.RESOLVED, 0.95, "ansible.file"
                )
        return _UNRESOLVED

    def _by_name(
        self, name: str, kinds: set[NodeKind] | frozenset[NodeKind], root: str, via: str
    ) -> Resolution:
        """Узел по имени; при нескольких побеждает тот, что в той же корневой папке Ansible."""
        found = [
            n
            for n in self._lower_qn(name)
            if n.language == "ansible" and n.kind in kinds and n.name == name
        ]
        if not found:
            # WHY: имя с точкой — роль коллекции (`community.general.x`), её нет в репозитории.
            return _EXTERNAL if "." in name else _UNRESOLVED
        return self._pick(found, root, via)

    def _handler(self, ref: RefRow, scope: str, root: str) -> Resolution:
        """Handler по имени в круге роли или плея; затем единственный с таким именем в корне."""
        qualified = f"{scope}: {ref.name}"
        same_scope = [
            n
            for n in self._lower_qn(qualified)
            if n.kind == NodeKind.HANDLER and n.qualified_name == qualified
        ]
        if same_scope:
            return self._pick(same_scope, root, "ansible.handler")
        found = [
            n
            for n in super()._named(ref.name, self._codebase_of(ref.path))
            if n.kind == NodeKind.HANDLER
        ]
        if not found:
            return _UNRESOLVED
        return self._pick(found, root, "ansible.handler.name")

    def _definitions(self, ref: RefRow) -> list[NodeRow]:
        codebase = self._codebase_of(ref.path)
        # WHY: _named регистрирует зависимость для каждого файла, а сортировка
        # определений в сотнях host_vars нужна один раз на снимок.
        named = self._named(ref.name, codebase)
        root = str(ref.context.get("root", ""))
        key = codebase, root, ref.name
        if key in self._ranked:
            return self._ranked[key]
        found = [
            n for n in named if n.kind == NodeKind.VARIABLE and n.language == "ansible"
        ]
        if len(found) > 1:
            found = _prefer_root(found, root)
            found.sort(key=lambda n: (_rank(n), n.path, n.start_line))
            self._ranked[key] = found
        return found

    def _variable(self, ref: RefRow, role: str) -> Resolution:
        # WHY: имени без определения в проекте нет (факт Ansible, `register`, цикл), такая
        # ссылка внешняя и в `unresolved` не попадает; своя роль идёт раньше чужих.
        found = self._definitions(ref)
        if not found:
            return _EXTERNAL
        own = None
        if role:
            prefix = f"role:{role}:"
            own = next(
                (n for n in found if n.meta.get("scope", "").startswith(prefix)), None
            )
        target = own or found[0]
        return Resolution(
            RefStatus.RESOLVED,
            target,
            Provenance.RESOLVED,
            0.9 if own or len(found) == 1 else 0.7,
            "ansible.variable",
        )

    def _override(self, ref: RefRow) -> Resolution:
        # WHY: основное определение — объявление переменной (defaults роли), остальные её
        # переопределяют: группа, хост, play. Так `incoming` объявления показывает и чтения,
        # и переопределения.
        found = self._definitions(ref)
        if len(found) < 2 or found[0].id == ref.source:
            return _EXTERNAL
        return Resolution(
            RefStatus.RESOLVED,
            found[0],
            Provenance.RESOLVED,
            0.9,
            "ansible.override",
        )

    def _pick(self, found: list[NodeRow], root: str, via: str) -> Resolution:
        found = _prefer_root(found, root)
        if len(found) == 1:
            return Resolution(
                RefStatus.RESOLVED, found[0], Provenance.RESOLVED, 0.95, via
            )
        return self._ambiguous(found)


def _prefer_root(found: list[NodeRow], root: str) -> list[NodeRow]:
    # WHY: в meta корень записан только у роли. У handlers, переменных и
    # инвентаря его можно восстановить по пути, если есть тёзки.
    if len(found) < 2:
        return found
    return [node for node in found if layout(node.path).root == root] or found


def _rank(node: NodeRow) -> int:
    """Старшинство определения как «основного»: ниже число, ближе к объявлению переменной."""
    scope = str(node.meta.get("scope", ""))
    if scope.startswith("role:") and scope.endswith(":defaults"):
        return 0
    if scope.startswith("role:"):
        return 1
    if scope.startswith("play:"):
        return 2
    if scope == "group:all":
        return 3
    if scope.startswith("group:"):
        return 4
    return 5
