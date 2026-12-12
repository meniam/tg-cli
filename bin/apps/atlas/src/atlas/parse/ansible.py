"""Извлекатель Ansible: плейбуки, роли, задачи, handlers, переменные и инвентарь.

YAML разбирается PyYAML до дерева узлов (`yaml.compose`): оно даёт строки и колонки, а
значения не превращаются в объекты Python. Что за файл перед нами, говорит его путь:
`roles/<роль>/tasks/`, `playbooks/`, `group_vars/<группа>/`, `inventory/`. Узлы и ссылки
этого файла не зависят от других файлов; связи между файлами восстанавливает разрешатель
`atlas.resolve.ansible` по ключу `ansible` в контексте ссылки.

Значения переменных в граф не попадают: у переменной записан только тип значения.
Зашифрованный `ansible-vault` файл читается как файл без содержимого.
"""

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

import yaml

from atlas.bindings import Binding
from atlas.model import (
    Edge,
    EdgeKind,
    FileExtract,
    Language,
    Node,
    NodeKind,
    Provenance,
    Ref,
    node_id,
)
from atlas.parse import jinja
from atlas.parse.common import MAX_DOCBLOCK

if TYPE_CHECKING:
    from collections.abc import Iterator

_LOADER: Final = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_VAULT_HEADER: Final = b"$ANSIBLE_VAULT;"
_ROLE_FILE: Final = re.compile(
    r"^(?P<root>(?:.*/)?)roles/(?P<role>[^/]+)/"
    r"(?P<part>tasks|handlers|defaults|vars|meta|templates|files)/(?P<rest>.+)$"
)
_VARS_FILE: Final = re.compile(
    r"(?:^|/)(?P<kind>group|host)_vars/(?P<owner>[^/]+)(?:\.ya?ml$|/)"
)
_INVENTORY_FILE: Final = re.compile(
    r"(?:^|/)inventor(?:y|ies)/(?:[^/]+/)*[^/]+\.ya?ml$"
)
_PLAYBOOK_DIR: Final = re.compile(r"^(?P<root>(?:.*/)?)playbooks/")
_TEMPLATED: Final = re.compile(r"\{\{|\{%")
_KEY_VALUE: Final = re.compile(r"(?<!\S)(\w+)=(\S+)")

# Ключи задачи, которые не являются модулем.
_TASK_KEYWORDS: Final = frozenset(
    {
        "name",
        "when",
        "tags",
        "become",
        "become_user",
        "become_method",
        "vars",
        "loop",
        "loop_control",
        "register",
        "notify",
        "listen",
        "block",
        "rescue",
        "always",
        "args",
        "delegate_to",
        "delegate_facts",
        "run_once",
        "ignore_errors",
        "ignore_unreachable",
        "changed_when",
        "failed_when",
        "check_mode",
        "diff",
        "no_log",
        "environment",
        "until",
        "retries",
        "delay",
        "async",
        "poll",
        "throttle",
        "any_errors_fatal",
        "connection",
        "port",
        "remote_user",
        "module_defaults",
        "collections",
        "debugger",
        "timeout",
        "action",
        "local_action",
    }
)
_PLAY_TASK_LISTS: Final = (
    ("pre_tasks", NodeKind.TASK),
    ("tasks", NodeKind.TASK),
    ("post_tasks", NodeKind.TASK),
    ("handlers", NodeKind.HANDLER),
)
_BUILTIN: Final = frozenset({"ansible.builtin", "ansible.legacy", ""})
_MAX_WHEN: Final = 200
# Ключи задачи, чьё значение — выражение Jinja без скобок `{{ }}`.
_EXPRESSION_KEYS: Final = frozenset(
    {"when", "changed_when", "failed_when", "until", "that"}
)
# Ключи, значения которых переменных не читают или вложены в другие задачи.
_NO_USES: Final = frozenset(
    {"block", "rescue", "always", "register", "notify", "listen", "tags"}
)


@dataclass(frozen=True, slots=True)
class Layout:
    """Что за файл по его пути."""

    kind: str  # role | group_vars | host_vars | inventory | playbook | other
    root: str = ""
    role: str = ""
    part: str = ""
    rest: str = ""
    owner: str = ""


def layout(path: str) -> Layout:
    """Определить назначение файла по пути."""
    role = _ROLE_FILE.match(path)
    if role is not None:
        return Layout(
            "role",
            role["root"].rstrip("/"),
            role["role"],
            role["part"],
            role["rest"],
        )
    inventory = _INVENTORY_FILE.search(path)
    variables = _VARS_FILE.search(path)
    if variables is not None:
        return Layout(
            f"{variables['kind']}_vars",
            root=path[: (inventory or variables).start()],
            owner=variables["owner"],
        )
    if inventory:
        return Layout("inventory", root=path[: inventory.start()])
    playbook = _PLAYBOOK_DIR.match(path)
    root = playbook["root"].rstrip("/") if playbook else posixpath.dirname(path)
    return Layout("playbook", root)


def extract(path: str, source: bytes) -> FileExtract:
    """Разобрать файл Ansible в узлы, рёбра и ссылки."""
    lines = source.decode("utf-8", errors="replace").splitlines()
    file_node = _file_node(path, len(lines))
    if source.startswith(_VAULT_HEADER):
        return FileExtract(
            path,
            Language.ANSIBLE,
            (_with_meta(file_node, {"vault": True}),),
            (),
            (),
        )
    where = layout(path)
    if where.part == "files":
        return FileExtract(path, Language.ANSIBLE, (file_node,), (), ())
    if PurePosixPath(path).suffix == ".j2" or where.part == "templates":
        template = _Extractor(path, where, lines, file_node)
        template.nodes.append(file_node)
        template.template_uses("\n".join(lines))
        return FileExtract(
            path, Language.ANSIBLE, tuple(template.nodes), tuple(template.refs), ()
        )
    try:
        document = yaml.compose(source.decode("utf-8"), Loader=_LOADER)
    except yaml.YAMLError as error:
        # WHY: в тексте ошибки PyYAML бывает строка с паролем из group_vars.
        mark = getattr(error, "problem_mark", None)
        location = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ValueError(f"invalid YAML{location}") from None
    if document is not None and (
        (b"&" in source and b"*" in source) or b"\\u" in source or b"\\U" in source
    ):
        _check_yaml(document)
    extractor = _Extractor(path, where, lines, file_node)
    extractor.run(document)
    return FileExtract(
        path=path,
        language=Language.ANSIBLE,
        nodes=tuple(extractor.nodes),
        refs=tuple(extractor.refs),
        edges=tuple(extractor.edges),
    )


def _check_yaml(document: yaml.Node) -> None:
    """Проверить граф до обхода задач, переменных и инвентаря."""
    # WHY: compose возвращает один узел для всех ссылок на якорь. Считаем
    # стоимость повторных обходов без разворачивания ссылок. Учитываем и
    # пустые узлы, и длинные строки, которые придётся разбирать как Jinja.
    sizes: dict[yaml.Node, int | None] = {}
    remaining = 4 * 1024 * 1024

    def visit(node: yaml.Node) -> int:
        nonlocal remaining
        if node in sizes:
            cached = sizes[node]
            if cached is None:
                raise ValueError("cyclic YAML alias")
            remaining -= cached
            if remaining < 0:
                raise ValueError("YAML alias expansion limit exceeded")
            return cached
        sizes[node] = None
        size = 64
        if isinstance(node, yaml.ScalarNode):
            # WHY: PyYAML допускает одиночный суррогат в escape-последовательности.
            # SQLite не сможет записать такое имя в UTF-8.
            size += len(node.value.encode("utf-8"))
        elif isinstance(node, yaml.SequenceNode):
            for child in node.value:
                size += visit(child)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                size += visit(key) + visit(value)
        sizes[node] = size
        return size

    visit(document)


def _file_node(path: str, line_count: int) -> Node:
    return Node(
        id=node_id(NodeKind.FILE, path, path),
        kind=NodeKind.FILE,
        name=PurePosixPath(path).name,
        qualified_name=path,
        path=path,
        language=Language.ANSIBLE,
        start_line=1,
        end_line=max(line_count, 1),
    )


def _with_meta(node: Node, meta: dict[str, object]) -> Node:
    return Node(
        id=node.id,
        kind=node.kind,
        name=node.name,
        qualified_name=node.qualified_name,
        path=node.path,
        language=node.language,
        start_line=node.start_line,
        end_line=node.end_line,
        meta={**node.meta, **meta},
    )


@dataclass(slots=True)
class _Scope:
    """Откуда задача берёт относительные пути и в каком круге живут её handlers."""

    owner: str  # метка для qualified_name: `роль/файл` или `плейбук/плей`
    role: str = ""
    directory: str = ""  # каталог файла: от него считаются `import_tasks` и `src`
    role_dir: str = ""  # `<root>/roles/<роль>` или пусто вне роли
    handlers_owner: str = (
        ""  # метка handlers этого круга: их имя в qualified_name и scope notify
    )


@dataclass(slots=True)
class _Extractor:
    path: str
    where: Layout
    lines: list[str]
    file_node: Node
    nodes: list[Node] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    _ids: set[str] = field(default_factory=set)
    _duplicates: dict[str, int] = field(default_factory=dict)

    def run(self, document: yaml.Node | None) -> None:
        self.nodes.append(self.file_node)
        if document is None:
            return
        match self.where.kind:
            case "role":
                self._role_file(document)
            case "group_vars" | "host_vars":
                self._vars_file(document)
            case "inventory":
                self._inventory(document)
            case _:
                self._playbook(document)

    # --- роли ------------------------------------------------------------------

    def _role_file(self, document: yaml.Node) -> None:
        where = self.where
        handlers = f"{where.role}/handlers"
        scope = _Scope(
            owner=handlers
            if where.part == "handlers"
            else f"{where.role}/{PurePosixPath(where.rest).with_suffix('')}",
            role=where.role,
            directory=posixpath.dirname(self.path),
            role_dir=f"{where.root}/roles/{where.role}".lstrip("/"),
            handlers_owner=handlers,
        )
        self._member(self.file_node.id, "role", where.role, 1)
        if where.part == "tasks" and where.rest in {"main.yml", "main.yaml"}:
            self._role_node(document)
        match where.part:
            case "tasks" | "handlers":
                kind = NodeKind.HANDLER if where.part == "handlers" else NodeKind.TASK
                if isinstance(document, yaml.SequenceNode):
                    self._tasks(document, self.file_node.id, scope, kind)
            case "defaults" | "vars":
                if isinstance(document, yaml.MappingNode):
                    self._variables(document, f"role:{where.role}:{where.part}")
            case "meta":
                self._dependencies(document)

    def _role_node(self, document: yaml.Node) -> None:
        where = self.where
        role_id = node_id(NodeKind.ROLE, self.path, where.role)
        self._add(
            Node(
                id=role_id,
                kind=NodeKind.ROLE,
                name=where.role,
                qualified_name=where.role,
                path=self.path,
                language=Language.ANSIBLE,
                start_line=1,
                end_line=_end(document),
                docblock=self._leading_comment(_line(document)),
                meta={"root": where.root},
            )
        )
        self._contains(self.file_node.id, role_id, 1)
        # WHY: роль «вызывает» свой `tasks/main.yml`: так обход доходит от роли до её задач.
        self._edge(EdgeKind.CALLS, role_id, self.file_node.id, 1, "ansible.role-entry")

    def _dependencies(self, document: yaml.Node) -> None:
        if not isinstance(document, yaml.MappingNode):
            return
        for key, _, value in _items(document):
            if key != "dependencies" or not isinstance(value, yaml.SequenceNode):
                continue
            for entry in value.value:
                name = _role_name(entry)
                if name is not None:
                    self._role_ref(self.file_node.id, name, entry)

    # --- переменные ------------------------------------------------------------

    def _variables(self, mapping: yaml.MappingNode, scope_label: str) -> None:
        for key, key_node, value in _items(mapping):
            self._add_variable(key, key_node, value, scope_label)

    def _add_variable(
        self,
        name: str,
        key_node: yaml.Node,
        value: yaml.Node,
        scope_label: str,
    ) -> None:
        variable_id = self._unique(
            node_id(NodeKind.VARIABLE, self.path, f"{scope_label}:{name}"),
            _line(key_node),
        )
        self.nodes.append(
            Node(
                id=variable_id,
                kind=NodeKind.VARIABLE,
                name=name,
                qualified_name=variable_id.removeprefix(
                    f"{NodeKind.VARIABLE}:{self.path}:"
                ),
                path=self.path,
                language=Language.ANSIBLE,
                start_line=_line(key_node),
                end_line=max(_line(key_node), _end(value)),
                docblock=self._leading_comment(_line(key_node)),
                meta={"scope": scope_label, "type": _value_type(value)},
            )
        )
        self._contains(self.file_node.id, variable_id, _line(key_node))
        context = Binding(ansible="override", root=self.where.root, scope=scope_label)
        self._ref(variable_id, name, EdgeKind.REFERENCES, key_node, context)
        self._uses(variable_id, _scan(value), self.where.role)

    def _vars_file(self, document: yaml.Node) -> None:
        where = self.where
        group = where.kind == "group_vars"
        label = f"{'group' if group else 'host'}:{where.owner}"
        self._member(
            self.file_node.id,
            "group" if group else "host",
            where.owner,
            1,
        )
        if isinstance(document, yaml.MappingNode):
            self._variables(document, label)

    # --- инвентарь -------------------------------------------------------------

    def _inventory(self, document: yaml.Node) -> None:
        if not isinstance(document, yaml.MappingNode):
            return
        self._inventory_groups(document, parent=None)

    def _inventory_groups(self, groups: yaml.MappingNode, parent: str | None) -> None:
        for name, key_node, body in _items(groups):
            group_id = node_id(NodeKind.GROUP, self.path, name)
            if group_id in self._ids:
                self._contain_group(parent, group_id, key_node)
                if not isinstance(body, yaml.MappingNode):
                    continue
            else:
                self._add(
                    Node(
                        id=group_id,
                        kind=NodeKind.GROUP,
                        name=name,
                        qualified_name=name,
                        path=self.path,
                        language=Language.ANSIBLE,
                        start_line=_line(key_node),
                        end_line=max(_line(key_node), _end(body)),
                        docblock=self._leading_comment(_line(key_node)),
                    )
                )
                self._contains(self.file_node.id, group_id, _line(key_node))
                self._contain_group(parent, group_id, key_node)
            if not isinstance(body, yaml.MappingNode):
                continue
            for section, _, value in _items(body):
                if not isinstance(value, yaml.MappingNode):
                    continue
                if section == "children":
                    self._inventory_groups(value, group_id)
                elif section == "hosts":
                    self._inventory_hosts(value, group_id)
                elif section == "vars":
                    self._variables(value, f"group:{name}")

    def _inventory_hosts(self, hosts: yaml.MappingNode, group_id: str) -> None:
        for name, key_node, body in _items(hosts):
            host_id = node_id(NodeKind.HOST, self.path, name)
            if host_id not in self._ids:
                address = _inline_address(body)
                self._add(
                    Node(
                        id=host_id,
                        kind=NodeKind.HOST,
                        name=name,
                        qualified_name=name,
                        path=self.path,
                        language=Language.ANSIBLE,
                        start_line=_line(key_node),
                        end_line=max(_line(key_node), _end(body)),
                        meta={"address": address} if address else {},
                    )
                )
            self._contains(group_id, host_id, _line(key_node))

    def _contain_group(
        self, parent: str | None, group_id: str, key_node: yaml.Node
    ) -> None:
        if parent is not None:
            self._contains(parent, group_id, _line(key_node))

    # --- плейбуки --------------------------------------------------------------

    def _playbook(self, document: yaml.Node) -> None:
        if not isinstance(document, yaml.SequenceNode):
            return
        directory = posixpath.dirname(self.path)
        for entry in document.value:
            if not isinstance(entry, yaml.MappingNode):
                continue
            items = {key: (key_node, value) for key, key_node, value in _items(entry)}
            imported = _module_arg(entry, "import_playbook")
            if imported is None and not ("hosts" in items or "tasks" in items):
                continue
            title = _scalar(items["name"][1]) if "name" in items else None
            line = _line(entry)
            label = title or (imported[0] if imported else f"play#{line}")
            qualified = f"{PurePosixPath(self.path).stem}: {label}"
            play_id = self._unique(node_id(NodeKind.PLAY, self.path, qualified), line)
            meta: dict[str, object] = {}
            if "hosts" in items:
                pattern = _scalar(items["hosts"][1]) or ""
                meta["hosts"] = pattern
                excluded = [
                    part.strip().lstrip("!")
                    for part in re.split(r"[:,]", pattern)
                    if part.strip().startswith("!")
                ]
                if excluded:
                    meta["exclude"] = excluded
            if imported:
                meta["import_playbook"] = imported[0]
            self.nodes.append(
                Node(
                    id=play_id,
                    kind=NodeKind.PLAY,
                    name=label,
                    qualified_name=play_id.removeprefix(
                        f"{NodeKind.PLAY}:{self.path}:"
                    ),
                    path=self.path,
                    language=Language.ANSIBLE,
                    start_line=line,
                    end_line=_end(entry),
                    docblock=self._leading_comment(line),
                    meta=meta,
                )
            )
            self._contains(self.file_node.id, play_id, line)
            owner = f"{PurePosixPath(self.path).stem}/{label}"
            scope = _Scope(owner=owner, directory=directory, handlers_owner=owner)
            if imported:
                self._file_ref(play_id, imported[0], entry, scope, ("",))
            if "hosts" in items:
                self._hosts_refs(play_id, items["hosts"][1])
            if "roles" in items and isinstance(items["roles"][1], yaml.SequenceNode):
                for role in items["roles"][1].value:
                    name = _role_name(role)
                    if name is not None:
                        self._role_ref(play_id, name, role)
            if "vars" in items and isinstance(items["vars"][1], yaml.MappingNode):
                self._variables(items["vars"][1], f"play:{self.path}:{label}")
            if "vars_files" in items and isinstance(
                items["vars_files"][1], yaml.SequenceNode
            ):
                for item in items["vars_files"][1].value:
                    text = _scalar(item)
                    if text and not _TEMPLATED.search(text):
                        self._file_ref(play_id, text, item, scope, ("",), "vars")
            for section, kind in _PLAY_TASK_LISTS:
                listed = items[section][1] if section in items else None
                if isinstance(listed, yaml.SequenceNode):
                    self._tasks(listed, play_id, scope, kind)

    def _hosts_refs(self, play_id: str, hosts: yaml.Node) -> None:
        text = _scalar(hosts)
        if not text or _TEMPLATED.search(text):
            return
        for pattern in re.split(r"[:,]", text):
            # WHY: `!группа` исключает машины, плей на них не идёт; в `meta.hosts` исключение
            # остаётся строкой, ребра к исключённой группе нет.
            name = pattern.strip().lstrip("&")
            if not name or name.startswith("!") or re.search(r"[*?\[~]", name):
                continue
            self._ref(
                play_id,
                name,
                EdgeKind.REFERENCES,
                hosts,
                {"ansible": "hosts", "root": self.where.root},
            )

    # --- задачи ----------------------------------------------------------------

    def _tasks(
        self,
        sequence: yaml.SequenceNode,
        parent_id: str,
        scope: _Scope,
        kind: NodeKind,
    ) -> None:
        for entry in sequence.value:
            if isinstance(entry, yaml.MappingNode):
                self._task(entry, parent_id, scope, kind)

    def _task(
        self,
        entry: yaml.MappingNode,
        parent_id: str,
        scope: _Scope,
        kind: NodeKind,
    ) -> None:
        items = {key: (key_node, value) for key, key_node, value in _items(entry)}
        module = _module_of(items)
        block = "block" in items
        if module is None and not block:
            return
        line = _line(entry)
        name = _scalar(items["name"][1]) if "name" in items else None
        label = name or (f"block#{line}" if block else f"{module}#{line}")
        prefix = scope.handlers_owner if kind is NodeKind.HANDLER else scope.owner
        qualified_label = f"{prefix}: {label}"
        task_id = self._unique(node_id(kind, self.path, qualified_label), line)
        meta: dict[str, object] = {}
        if module:
            meta["module"] = module
        for key in ("register", "tags", "when", "notify", "listen"):
            if key in items:
                value = _text_or_list(items[key][1])
                if key == "when" and isinstance(value, str):
                    value = value[:_MAX_WHEN]
                if value:
                    meta[key] = value
        if "loop" in items or any(key.startswith("with_") for key in items):
            meta["loop"] = True
        self.nodes.append(
            Node(
                id=task_id,
                kind=kind,
                name=label,
                qualified_name=task_id.removeprefix(f"{kind}:{self.path}:"),
                path=self.path,
                language=Language.ANSIBLE,
                start_line=line,
                end_line=_end(entry),
                signature=module,
                docblock=self._leading_comment(line),
                meta=meta,
            )
        )
        self._contains(parent_id, task_id, line)
        if block:
            for section in ("block", "rescue", "always"):
                nested = items[section][1] if section in items else None
                if isinstance(nested, yaml.SequenceNode):
                    self._tasks(nested, task_id, scope, kind)
        if module is not None:
            self._module_refs(task_id, entry, module, scope)
        self._notify_refs(task_id, items, scope)
        self._uses(
            task_id,
            (
                found
                for key, key_node, value in _items(entry)
                if key not in _NO_USES
                for found in _scan(value, expression=key in _EXPRESSION_KEYS)
            ),
            scope.role,
        )

    def _module_refs(
        self,
        task_id: str,
        entry: yaml.MappingNode,
        module: str,
        scope: _Scope,
    ) -> None:
        short = _short_module(module)
        if short in {"import_tasks", "include_tasks"}:
            target = _module_arg(entry, short, module)
            if target is not None and not _TEMPLATED.search(target[0]):
                self._file_ref(task_id, target[0], target[1], scope, ("", "tasks/"))
        elif short in {"import_role", "include_role"}:
            args = _module_mapping(entry, module)
            name = _scalar(args.get("name")) if args else None
            if name and not _TEMPLATED.search(name):
                self._role_ref(task_id, name, args["name"])
                tasks_from = _scalar(args.get("tasks_from"))
                if tasks_from and not _TEMPLATED.search(tasks_from):
                    suffix = tasks_from if "." in tasks_from else f"{tasks_from}.yml"
                    tasks_path = posixpath.normpath(
                        posixpath.join(self.where.root, "roles", name, "tasks", suffix)
                    )
                    self._ref(
                        task_id,
                        tasks_path,
                        EdgeKind.CALLS,
                        args["tasks_from"],
                        {"ansible": "file", "names": [tasks_path]},
                    )
        elif short in {"template", "copy"}:
            source = _module_args(entry, module).get("src")
            if (
                source is not None
                and not _TEMPLATED.search(source[0])
                and not source[0].startswith("/")
                and _scalar(_module_mapping(entry, module).get("remote_src"))
                not in {"true", "yes", "True"}
            ):
                self._template_ref(task_id, source, short, scope)
        elif short == "include_vars":
            target = _module_arg(entry, short, module)
            if target is not None and not _TEMPLATED.search(target[0]):
                self._file_ref(
                    task_id, target[0], target[1], scope, ("", "vars/"), "vars"
                )

    def _notify_refs(
        self,
        task_id: str,
        items: dict[str, tuple[yaml.Node, yaml.Node]],
        scope: _Scope,
    ) -> None:
        if "notify" not in items:
            return
        value = items["notify"][1]
        nodes = value.value if isinstance(value, yaml.SequenceNode) else [value]
        for item in nodes:
            text = _scalar(item)
            if text and not _TEMPLATED.search(text):
                self._ref(
                    task_id,
                    text,
                    EdgeKind.CALLS,
                    item,
                    {
                        "ansible": "handler",
                        "scope": scope.handlers_owner,
                        "root": self.where.root,
                    },
                )

    # --- ссылки ----------------------------------------------------------------

    def _role_ref(self, source: str, name: str, at: yaml.Node) -> None:
        self._ref(
            source,
            name,
            EdgeKind.CALLS,
            at,
            {"ansible": "role", "root": self.where.root},
        )

    def _file_ref(
        self,
        source: str,
        target: str,
        at: yaml.Node,
        scope: _Scope,
        prefixes: tuple[str, ...],
        kind: str = "tasks",
    ) -> None:
        """Ссылка на файл: путь считается от каталога файла, затем от `tasks/` или `vars/` роли."""
        candidates = [
            posixpath.normpath(posixpath.join(scope.directory, prefix, target))
            for prefix in prefixes
        ]
        if scope.role_dir and kind == "tasks":
            candidates.append(
                posixpath.normpath(posixpath.join(scope.role_dir, "tasks", target))
            )
        if scope.role_dir and kind == "vars":
            candidates.append(
                posixpath.normpath(posixpath.join(scope.role_dir, "vars", target))
            )
        edge = EdgeKind.CALLS if kind == "tasks" else EdgeKind.REFERENCES
        self._ref(
            source,
            candidates[0],
            edge,
            at,
            {"ansible": "file", "names": list(dict.fromkeys(candidates))},
        )

    def _template_ref(
        self,
        task_id: str,
        source: tuple[str, yaml.Node],
        module: str,
        scope: _Scope,
    ) -> None:
        folders = (
            ("templates", "files") if module == "template" else ("files", "templates")
        )
        base = scope.role_dir or scope.directory
        candidates = [
            posixpath.normpath(posixpath.join(base, folder, source[0]))
            for folder in folders
        ]
        # WHY: Ansible ищет `src` и от каталога файла задач, и в `templates/`, `files/` роли
        # или плейбука; плейбук часто пишет `templates/x.j2` относительно своего каталога.
        candidates.append(
            posixpath.normpath(posixpath.join(scope.directory, source[0]))
        )
        self._ref(
            task_id,
            candidates[0],
            EdgeKind.RENDERS,
            source[1],
            {"ansible": "file", "names": candidates},
        )

    def _uses(
        self,
        source: str,
        scanned: Iterator[tuple[str, int, bool]],
        role: str,
    ) -> None:
        """Ссылки на переменные из скалярных значений: по одной на имя в источнике."""
        seen: set[str] = set()
        for text, line, expression in scanned:
            for name, offset in jinja.uses(text, expression=expression):
                if name not in seen:
                    seen.add(name)
                    self._variable_ref(source, name, line + offset, role)

    def template_uses(self, text: str) -> None:
        """Переменные шаблона `.j2`: ссылки от узла файла."""
        role = self.where.role
        for name, line in jinja.uses(text):
            self._variable_ref(self.file_node.id, name, line + 1, role)

    def _variable_ref(self, source: str, name: str, line: int, role: str) -> None:
        self.refs.append(
            Ref(
                source=source,
                name=name,
                kind=EdgeKind.REFERENCES,
                line=line,
                col=0,
                context=Binding(ansible="var", root=self.where.root, scope=role),
            )
        )

    def _member(self, source: str, rule: str, name: str, line: int) -> None:
        """Файл принадлежит роли, группе или хосту: ребро ``references`` к её узлу."""
        self.refs.append(
            Ref(
                source=source,
                name=name,
                kind=EdgeKind.REFERENCES,
                line=line,
                col=0,
                context=Binding(ansible=f"member-{rule}", root=self.where.root),
            )
        )

    def _ref(
        self,
        source: str,
        name: str,
        kind: EdgeKind,
        at: yaml.Node,
        context: Binding,
    ) -> None:
        self.refs.append(
            Ref(
                source=source,
                name=name,
                kind=kind,
                line=_line(at),
                col=at.start_mark.column,
                context=context,
            )
        )

    # --- узлы и рёбра ----------------------------------------------------------

    def _add(self, node: Node) -> None:
        self._ids.add(node.id)
        self.nodes.append(node)

    def _unique(self, identifier: str, line: int) -> str:
        """Одинаковые имена в одном файле различаются суффиксом строки."""
        if identifier in self._ids:
            identifier = f"{identifier}#{line}"
            # WHY: псевдонимы YAML и задачи в одну строку делят номер строки.
            if identifier in self._ids:
                base = identifier
                index = self._duplicates.get(base, 1)
                while identifier in self._ids:
                    index += 1
                    identifier = f"{base}#{index}"
                self._duplicates[base] = index
        self._ids.add(identifier)
        return identifier

    def _contains(self, source: str, target: str, line: int) -> None:
        if target.startswith(f"{NodeKind.TASK}:") or (
            source == self.file_node.id and target.startswith(f"{NodeKind.PLAY}:")
        ):
            # WHY: обход `outgoing` идёт по вызовам; файл, плей и блок «вызывают» свои
            # задачи, иначе цепочка плейбук → роль → `import_tasks` → файл обрывается.
            self._edge(EdgeKind.CALLS, source, target, line, "ansible.entry")
        self._edge(EdgeKind.CONTAINS, source, target, line, "ansible.declaration")

    def _edge(
        self, kind: EdgeKind, source: str, target: str, line: int, via: str
    ) -> None:
        self.edges.append(
            Edge(
                source=source,
                target=target,
                kind=kind,
                line=line,
                col=0,
                provenance=Provenance.SYNTAX,
                confidence=1.0,
                via=via,
                origin_path=self.path,
            )
        )

    def _leading_comment(self, line: int) -> str | None:
        """Сплошной блок `#`-комментариев над строкой: пояснение к задаче, роли, группе."""
        collected: list[str] = []
        index = line - 2
        while index >= 0 and self.lines[index].lstrip().startswith("#"):
            collected.append(self.lines[index].lstrip().lstrip("#").strip())
            index -= 1
        if not collected:
            return None
        return "\n".join(reversed(collected))[:MAX_DOCBLOCK]


# --- функции над деревом YAML ---------------------------------------------------


def _scan(
    node: yaml.Node, *, expression: bool = False
) -> Iterator[tuple[str, int, bool]]:
    """Скалярные значения поддерева: текст, строка, выражение ли это без `{{ }}`.

    Значение ключа из ``_EXPRESSION_KEYS`` на любой глубине выражение: так читаются
    `when:` задачи и `that:` у `assert`.

    Yields:
        Тройки «текст, строка, выражение».
    """
    if isinstance(node, yaml.ScalarNode):
        if node.tag not in {"!vault", "!unsafe"}:
            yield str(node.value), _line(node), expression
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _scan(item, expression=expression)
    elif isinstance(node, yaml.MappingNode):
        for key, _, value in _items(node):
            yield from _scan(value, expression=expression or key in _EXPRESSION_KEYS)


def _items(mapping: yaml.MappingNode) -> Iterator[tuple[str, yaml.Node, yaml.Node]]:
    for key_node, value in mapping.value:
        if isinstance(key_node, yaml.ScalarNode):
            yield str(key_node.value), key_node, value


def _line(node: yaml.Node) -> int:
    return int(node.start_mark.line) + 1


def _end(node: yaml.Node) -> int:
    """Последняя строка узла: конец блока в PyYAML стоит в начале следующей строки."""
    mark = node.end_mark
    last = int(mark.line) + (0 if mark.column == 0 else 1)
    return max(last, _line(node))


def _scalar(node: yaml.Node | None) -> str | None:
    if isinstance(node, yaml.ScalarNode):
        return str(node.value)
    return None


def _text_or_list(node: yaml.Node) -> str | list[str] | None:
    if isinstance(node, yaml.ScalarNode):
        return str(node.value)
    if isinstance(node, yaml.SequenceNode):
        return [
            str(item.value) for item in node.value if isinstance(item, yaml.ScalarNode)
        ]
    return None


def _value_type(node: yaml.Node) -> str:
    if isinstance(node, yaml.MappingNode):
        return "dict"
    if isinstance(node, yaml.SequenceNode):
        return "list"
    if node.tag == "!vault":
        return "vault"
    value = str(getattr(node, "value", ""))
    if _TEMPLATED.search(value):
        return "templated"
    return {
        "tag:yaml.org,2002:bool": "bool",
        "tag:yaml.org,2002:int": "int",
        "tag:yaml.org,2002:float": "float",
        "tag:yaml.org,2002:null": "null",
    }.get(node.tag, "str")


def _inline_address(body: yaml.Node) -> str | None:
    if not isinstance(body, yaml.MappingNode):
        return None
    for key, _, value in _items(body):
        if key == "ansible_host":
            return _scalar(value)
    return None


def _role_name(entry: yaml.Node) -> str | None:
    """Имя роли из записи `roles:` или `dependencies:`: строка, `role:` или `name:`."""
    text: str | None
    if isinstance(entry, yaml.MappingNode):
        values = {key: value for key, _, value in _items(entry)}
        text = _scalar(values.get("role")) or _scalar(values.get("name"))
    else:
        text = _scalar(entry)
    if text is None or _TEMPLATED.search(text):
        return None
    return text


def _short_module(module: str) -> str:
    namespace, _, short = module.rpartition(".")
    return short if namespace in _BUILTIN else module


def _module_of(items: dict[str, tuple[yaml.Node, yaml.Node]]) -> str | None:
    """Модуль задачи: первый ключ вне ключевых слов; `action:` разворачивается."""
    for key in items:
        if key in {"action", "local_action"}:
            value = items[key][1]
            if isinstance(value, yaml.MappingNode):
                inner = {k: v for k, _, v in _items(value)}
                return _scalar(inner.get("module"))
            text = _scalar(value)
            return text.split(maxsplit=1)[0] if text and not text.isspace() else None
        if key not in _TASK_KEYWORDS and not key.startswith("with_"):
            return key
    return None


def _module_mapping(entry: yaml.MappingNode, module: str) -> dict[str, yaml.Node]:
    """Аргументы модуля-словаря плюс `args:` задачи."""
    result: dict[str, yaml.Node] = {}
    for key, _, value in _items(entry):
        if key in {module, "args"} and isinstance(value, yaml.MappingNode):
            result.update({k: v for k, _, v in _items(value)})
    return result


def _module_args(
    entry: yaml.MappingNode, module: str
) -> dict[str, tuple[str, yaml.Node]]:
    """Скалярные аргументы модуля: из словаря или из строки `src=x dest=y`."""
    result: dict[str, tuple[str, yaml.Node]] = {}
    for key, key_node, value in _items(entry):
        if key != module:
            continue
        if isinstance(value, yaml.MappingNode):
            for name, _, argument in _items(value):
                text = _scalar(argument)
                if text is not None:
                    result[name] = (text, argument)
        elif isinstance(value, yaml.ScalarNode):
            for name, text in _KEY_VALUE.findall(str(value.value)):
                result[name] = (text, key_node)
    return result


def _module_arg(
    entry: yaml.MappingNode, short: str, module: str | None = None
) -> tuple[str, yaml.Node] | None:
    """Единственный путь модуля `import_*`: строка или `file:` словаря."""
    for key, _, value in _items(entry):
        if _short_module(key) != short or (module is not None and key != module):
            continue
        text = _scalar(value)
        if text is not None:
            return text.strip(), value
        if isinstance(value, yaml.MappingNode):
            inner = {k: v for k, _, v in _items(value)}
            for field_name in ("file", "_raw_params"):
                text = _scalar(inner.get(field_name))
                if text is not None:
                    return text.strip(), inner[field_name]
    return None
