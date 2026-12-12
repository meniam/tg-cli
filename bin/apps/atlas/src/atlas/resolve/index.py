"""Снимок символов в памяти и зависимости разрешения исходных файлов."""

import posixpath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from atlas.records import NodeRow


def node_keys(node: NodeRow) -> set[str]:
    """Ключи поиска, на которые влияет изменение узла."""
    keys = {
        f"file:{node.path}",
        f"qualified:{node.qualified_name.lower()}",
        f"name:{node.codebase}:{node.name}",
    }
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
    stem = node.name.removesuffix(".md").lower()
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
        self._namespaces: set[str] = set()
        self._notes: dict[str, list[NodeRow]] = {}
        self._note_dirs: set[str] = set()
        self.dependencies: dict[int, set[str]] = {}
        self._source = 0
        for node in nodes:
            self._qualified.setdefault(node.qualified_name.lower(), []).append(node)
            self._named.setdefault((node.codebase, node.name), []).append(node)
            self._files.setdefault(node.path, []).append(node)
            if _is_note(node):
                for name in note_names(node):
                    self._notes.setdefault(name, []).append(node)
                self._note_dirs.add(posixpath.dirname(node.path))
            if (
                node.language == "php"
                and node.kind in {"class", "interface", "trait", "enum"}
                and "\\" in node.qualified_name
            ):
                self._namespaces.add(node.qualified_name.split("\\", 1)[0].lower())

    def start(self, file_id: int) -> None:
        """Начать сбор зависимостей следующей ссылки файла."""
        self._source = file_id
        self.dependencies.setdefault(file_id, set())

    def track(self, key: str) -> None:
        """Учесть прочитанный ключ, в том числе отсутствующий символ."""
        self.dependencies[self._source].add(key)

    def qualified(self, name: str) -> list[NodeRow]:
        """Найти полное имя без учёта регистра."""
        self.track(f"qualified:{name.lower()}")
        return self._qualified.get(name.lower(), [])

    def named(self, name: str, codebase: str) -> list[NodeRow]:
        """Найти короткое имя внутри кодовой базы."""
        self.track(f"name:{codebase}:{name}")
        return self._named.get((codebase, name), [])

    def in_file(self, path: str) -> list[NodeRow]:
        """Узлы файла; фиксирует также промежуточные реэкспорты и типы."""
        self.track(f"file:{path}")
        return self._files.get(path, [])

    def has_php_namespace(self, namespace: str) -> bool:
        """Есть ли пространство в проекте; зависит только от этого пространства."""
        self.track(f"php-namespace:{namespace}")
        return namespace in self._namespaces

    def notes(self, name: str) -> list[NodeRow]:
        """Заметки с таким именем файла или псевдонимом без учёта регистра."""
        self.track(f"note:{name}")
        return self._notes.get(name, [])

    def has_notes_in(self, directory: str) -> bool:
        """Есть ли в каталоге проиндексированные заметки; зависит только от этого каталога."""
        self.track(f"note-dir:{directory}")
        return directory in self._note_dirs

    def has_notes_under(self, folder: str) -> bool:
        """Есть ли каталог заметок, чей путь кончается на ``folder`` (без учёта регистра).

        Для имени с папкой в хранилище, лежащем не в корне проекта: ``journal/Заметка`` ищется
        в ``vault/journal``. Зависит от каталогов с тем же последним сегментом.

        Returns:
            Есть ли такой каталог с проиндексированными заметками.
        """
        wanted = folder.lower().strip("/")
        self.track(f"note-dir-tail:{posixpath.basename(wanted)}")
        return any(
            directory.lower() == wanted or directory.lower().endswith(f"/{wanted}")
            for directory in self._note_dirs
        )
