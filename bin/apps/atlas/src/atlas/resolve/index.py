"""Снимок символов в памяти и зависимости разрешения исходных файлов."""

import posixpath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from atlas.records import NodeRow, SymbolLookup


def node_keys(node: NodeRow) -> set[str]:
    """Ключи поиска, на которые влияет изменение узла."""
    keys = {f"file:{node.path}"}
    # Только эти разрешатели ищут символы по полному имени во всём проекте.
    # Иначе count в TS заставляет перепроверять вызовы встроенной count в PHP.
    if node.language in {"php", "go", "ansible"}:
        keys.add(f"qualified:{node.qualified_name.lower()}")
    if node.kind == "method" or node.language in {
        "typescript",
        "tsx",
        "javascript",
        "ansible",
    }:
        keys.add(f"name:{node.codebase}:{node.name}")
    if (
        node.language == "php"
        and node.kind in {"class", "interface", "trait", "enum"}
        and "\\" in node.qualified_name
    ):
        keys.add(f"php-namespace:{node.qualified_name.split('\\', 1)[0].lower()}")
    if _is_note(node):
        keys.update(f"note:{name}" for name in note_names(node))
        directory = posixpath.dirname(node.path)
        keys.add(f"note-dir:{directory}")
        keys.add(f"note-dir-tail:{posixpath.basename(directory).lower()}")
    return keys


def _is_note(node: NodeRow) -> bool:
    return node.kind == "file" and node.language == "markdown"


def note_names(node: NodeRow) -> list[str]:
    """Имена, по которым заметку находит вики-ссылка: имя файла без ``.md`` и псевдонимы.

    Returns:
        Имена строчными буквами, имя файла первым.
    """
    stem = node.name.lower().removesuffix(".md")
    aliases = (str(alias).lower() for alias in node.meta.get("aliases", ()))
    return list(dict.fromkeys((stem, *aliases)))


class NodeIndex:
    """Индексы снимка; чтение не обращается к SQLite или диску.

    Зависимости объединяются по исходному файлу: при его инвалидации разрешаются
    все его ссылки, поэтому не нужны миллионы повторяющихся строк на каждую ссылку.
    """

    def __init__(self, nodes: Iterable[NodeRow]) -> None:
        self._qualified: dict[str, list[NodeRow]] = {}
        self._named: dict[tuple[str, str], list[NodeRow]] = {}
        self._files: dict[str, list[NodeRow]] = {}
        self._members: dict[str, dict[str, NodeRow]] = {}
        self._namespaces: set[str] = set()
        self._notes: dict[str, list[NodeRow]] = {}
        self._note_dirs: set[str] = set()
        self._note_tails: dict[str, set[str]] = {}
        self.dependencies: dict[int, set[str]] = {}
        # Отдельно от зависимостей: пробный проход запрашивает конкретные узлы,
        # а для инвалидации бывает достаточно пути или имени каталога.
        self.lookups: set[SymbolLookup] | None = None
        self._source: int | None = None
        self._keys: set[str] = set()
        for node in nodes:
            self._qualified.setdefault(node.qualified_name.lower(), []).append(node)
            self._named.setdefault((node.codebase, node.name), []).append(node)
            self._files.setdefault(node.path, []).append(node)
            if _is_note(node):
                for name in note_names(node):
                    self._notes.setdefault(name, []).append(node)
                directory = posixpath.dirname(node.path)
                self._note_dirs.add(directory)
                tail = posixpath.basename(directory).lower()
                self._note_tails.setdefault(tail, set()).add(directory.lower())
            if (
                node.language == "php"
                and node.kind in {"class", "interface", "trait", "enum"}
                and "\\" in node.qualified_name
            ):
                self._namespaces.add(node.qualified_name.split("\\", 1)[0].lower())

    def start(self, file_id: int) -> None:
        """Начать сбор зависимостей следующей ссылки файла."""
        if self._source != file_id:
            self._source = file_id
            self._keys = self.dependencies.setdefault(file_id, set())

    def track(self, key: str) -> None:
        """Учесть прочитанный ключ, в том числе отсутствующий символ."""
        self._keys.add(key)

    def qualified(self, name: str) -> list[NodeRow]:
        """Найти полное имя без учёта регистра."""
        folded = name.lower()
        self.track(f"qualified:{folded}")
        if self.lookups is not None:
            self.lookups.add(("qualified", folded, ""))
        return self._qualified.get(folded, [])

    def named(self, name: str, codebase: str) -> list[NodeRow]:
        """Найти короткое имя внутри кодовой базы."""
        self.track(f"name:{codebase}:{name}")
        if self.lookups is not None:
            self.lookups.add(("name", name, codebase))
        return self._named.get((codebase, name), [])

    def in_file(self, path: str) -> list[NodeRow]:
        """Узлы файла; фиксирует также промежуточные реэкспорты и типы."""
        self.track(f"file:{path}")
        if self.lookups is not None:
            self.lookups.add(("file", path, ""))
        return self._files.get(path, [])

    def member(self, path: str, qualified: str) -> NodeRow | None:
        """Первый узел с точным полным именем в файле, в порядке исходного снимка."""
        self.track(f"file:{path}")
        if self.lookups is not None:
            self.lookups.add(("member", path, qualified))
        if path not in self._members:
            members: dict[str, NodeRow] = {}
            for node in self._files.get(path, ()):
                members.setdefault(node.qualified_name, node)
            self._members[path] = members
        return self._members[path].get(qualified)

    def has_php_namespace(self, namespace: str) -> bool:
        """Есть ли пространство в проекте; зависит только от этого пространства."""
        self.track(f"php-namespace:{namespace}")
        if self.lookups is not None and namespace not in self._namespaces:
            self.lookups.add(("namespace", namespace, ""))
        return namespace in self._namespaces

    def notes(self, name: str) -> list[NodeRow]:
        """Заметки с таким именем файла или псевдонимом без учёта регистра."""
        self.track(f"note:{name}")
        if self.lookups is not None:
            self.lookups.add(("note", name, ""))
        return self._notes.get(name, [])

    def has_notes_in(self, directory: str) -> bool:
        """Есть ли в каталоге проиндексированные заметки; зависит только от этого каталога."""
        self.track(f"note-dir:{directory}")
        if self.lookups is not None:
            self.lookups.add(("directory", directory, ""))
        return directory in self._note_dirs

    def has_notes_under(self, folder: str) -> bool:
        """Есть ли каталог заметок, чей путь кончается на ``folder`` (без учёта регистра).

        Для имени с папкой в хранилище, лежащем не в корне проекта: ``journal/Заметка`` ищется
        в ``vault/journal``. Зависит от каталогов с тем же последним сегментом.

        Returns:
            Есть ли такой каталог с проиндексированными заметками.
        """
        wanted = folder.lower().strip("/")
        tail = posixpath.basename(wanted)
        self.track(f"note-dir-tail:{tail}")
        if self.lookups is not None:
            self.lookups.add(("folder", wanted, ""))
        return any(
            directory == wanted or directory.endswith(f"/{wanted}")
            for directory in self._note_tails.get(tail, ())
        )
