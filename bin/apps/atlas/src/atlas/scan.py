"""Список файлов проекта, которые анализирует Atlas, и поиск изменений в нём.

Анализируется только то, что перечислено в ``paths``; поверх всегда действуют встроенные
исключения и ``.gitignore``. Каждый файл получает язык, кодовую базу и область поиска.

Изменения ищутся двумя способами. Полный обход проверяет ``stat`` каждого файла. Быстрый
спрашивает git об отслеживаемых файлах и проверяет mtime каталогов, чтобы найти новые
неотслеживаемые файлы: на catalog это 0,1 с вместо 0,4 с при той же полноте.
"""

import glob
import os
import re
import shutil
import stat as stat_mode
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from atlas.model import Language

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from atlas.config import Config

MAX_FILE_SIZE = 1_000_000


def is_project_path(root: Path, path: Path) -> bool:
    """Путь внутри выбранного корня без переходов через симлинки."""
    if not path.is_relative_to(root):
        return False
    while path != root:
        if path.name == ".." or path.is_symlink():
            return False
        path = path.parent
    return True


def read_source(root: Path, path: str) -> bytes:
    """Перепроверить путь при чтении, в том числе при ответе по старому индексу."""
    relative = Path(path)
    if relative.anchor or ".." in relative.parts or not relative.name:
        raise OSError(f"Invalid project file: {path}")
    if os.open in os.supports_dir_fd:
        fd = _open_relative(root, relative)
    else:
        target = root / relative
        if not is_project_path(root, target) or not target.is_file():
            raise OSError(f"Not a regular project file: {path}")
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        info = os.fstat(fd)
        if not stat_mode.S_ISREG(info.st_mode):
            raise OSError(f"Not a regular project file: {path}")
        if info.st_size > MAX_FILE_SIZE:
            raise OSError(f"File too large: {path}")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(info.st_size + 1)
    finally:
        os.close(fd)
    if len(data) != info.st_size:
        raise OSError(f"File changed while reading: {path}")
    return data


def _open_relative(root: Path, relative: Path) -> int:
    # WHY: между обходом и чтением каталог могут заменить симлинком.
    # Открытый дескриптор закрепляет родителя до открытия дочернего пути.
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if hasattr(os, "O_NOFOLLOW_ANY"):
            return os.open(
                relative, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW_ANY, dir_fd=parent
            )
        for part in relative.parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        return os.open(relative.name, flags, dir_fd=parent)
    finally:
        os.close(parent)


_EXCLUDED_SEGMENTS = frozenset(
    {
        ".git",
        ".venv",
        ".next",
        ".turbo",
        "node_modules",
        "vendor",
        "var",
        "dist",
        "build",
        "coverage",
        "secrets",
        "__pycache__",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        "site-packages",
    }
)
_EXTENSIONS: dict[str, Language] = {
    ".php": Language.PHP,
    ".ts": Language.TYPESCRIPT,
    ".mts": Language.TYPESCRIPT,
    ".cts": Language.TYPESCRIPT,
    ".tsx": Language.TSX,
    ".js": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".py": Language.PYTHON,
    ".pyi": Language.PYTHON,
    ".go": Language.GO,
    ".yml": Language.ANSIBLE,
    ".yaml": Language.ANSIBLE,
    ".j2": Language.ANSIBLE,
    ".md": Language.MARKDOWN,
}
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_ROLE_ASSET = re.compile(r"(?:^|/)roles/[^/]+/(?:templates|files)/")
_CODEBASE_MARKERS = ("composer.json", "package.json", "pyproject.toml", "go.mod")
_TEST_FILE = re.compile(
    r"\.(test|spec)\.[cm]?[jt]sx?$|Test\.php$|(?:^|/)(?:test_[^/]*|[^/]*_test|conftest)\.py$|_test\.go$"
)


@dataclass(frozen=True, slots=True)
class ScannedFile:
    """Файл, попавший в анализ, с данными ``stat`` на момент обхода."""

    path: str
    language: Language
    size: int
    mtime_ns: int
    codebase: str
    scope: str


class PathMatcher:
    """Проверка пути по списку записей ``paths``: каталог, файл или глоб."""

    def __init__(self, patterns: Iterable[str]) -> None:
        self._prefixes: list[str] = []
        regexes: list[str] = []
        for pattern in patterns:
            if glob.has_magic(pattern):
                regexes.append(
                    glob.translate(pattern, recursive=True, include_hidden=True)
                )
            else:
                self._prefixes.append(pattern)
        self._regex = re.compile("|".join(regexes)) if regexes else None

    def matches(self, path: str) -> bool:
        """Путь совпадает с записью или лежит внутри перечисленного каталога."""
        for prefix in self._prefixes:
            if prefix in {".", ""} or path == prefix or path.startswith(prefix + "/"):
                return True
        return self._regex is not None and self._regex.match(path) is not None


class Classifier:
    """Решает, анализируется ли путь, и собирает о нём ``ScannedFile``.

    Фильтры работают со строками; объект Path создаётся только для файловой операции.
    """

    def __init__(self, config: Config) -> None:
        self._code = PathMatcher(config.code)
        self._docs = PathMatcher(config.docs)
        self._exclude = PathMatcher(config.exclude)
        self._ansible = PathMatcher(config.ansible_roots)
        self._scopes = {
            name: PathMatcher(patterns) for name, patterns in config.scopes.items()
        }
        self._root_path = config.root
        self._prefix = str(config.root) + os.sep
        self._codebases: dict[str, str] = {"": ".", ".": "."}
        self._directories: dict[str, int | None] = {}
        self.pathspecs = [
            *config.code,
            *config.docs,
            *config.ansible_roots,
            *(p for ps in config.scopes.values() for p in ps),
        ]

    def classify(self, path: str) -> ScannedFile | None:
        """Файл для анализа или ``None``: путь вне ``paths``, исключён, удалён или велик."""
        dot = path.rfind(".")
        language = (
            _EXTENSIONS.get(path[dot:].lower()) if dot > path.rfind("/") else None
        )
        if language is None and _ROLE_ASSET.search(path):
            # WHY: шаблоны и файлы ролей бывают любого расширения (`.conf`, `.asc`, `.toml`);
            # без узла файла ребро `renders` от задачи некуда вести.
            language = Language.ANSIBLE
        if language is None or _builtin_excluded(path) or self._exclude.matches(path):
            return None
        scope = next(
            (name for name, matcher in self._scopes.items() if matcher.matches(path)),
            None,
        )
        if language is Language.MARKDOWN:
            if scope is None and not self._docs.matches(path):
                return None
        elif language is Language.ANSIBLE:
            # WHY: YAML бывает конфигом чего угодно; Ansible-файлом он считается только
            # внутри каталогов из `ansible.roots`, иначе в граф попал бы весь YAML проекта.
            if not self._ansible.matches(path):
                return None
        elif scope is None and not self._code.matches(path):
            return None
        directory = path.rpartition("/")[0]
        if (
            _SURROGATE.search(path)
            or path.startswith("/")
            or (os.name == "nt" and ("\\" in path or ":" in path))
        ):
            return None
        if directory and self.dir_mtime(directory) is None:
            return None
        try:
            stat = (self._root_path / path).lstat()
        except FileNotFoundError, NotADirectoryError:
            return None
        if not stat_mode.S_ISREG(stat.st_mode) or stat.st_size > MAX_FILE_SIZE:
            return None
        return ScannedFile(
            path=path,
            language=language,
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            codebase=self._codebase_of(directory),
            scope=scope or _default_scope(path, language),
        )

    def _codebase_of(self, directory: str) -> str:
        if directory not in self._codebases:
            base = self._root_path / directory
            marked = any(
                (base / marker).is_file(follow_symlinks=False)
                for marker in _CODEBASE_MARKERS
            )
            self._codebases[directory] = (
                directory if marked else self._codebase_of(directory.rpartition("/")[0])
            )
        return self._codebases[directory]

    def dir_mtime(self, directory: str) -> int | None:
        """Mtime каталога в наносекундах или ``None``, если его нет."""
        if directory in self._directories:
            return self._directories[directory]
        if directory:
            parent, _, name = directory.rpartition("/")
            if (
                name == ".."
                or directory.startswith("/")
                or (os.name == "nt" and ("\\" in directory or ":" in directory))
                or (parent and self.dir_mtime(parent) is None)
            ):
                return None
        try:
            # WHY: на каждом запросе проверяем тысячи каталогов. Один lstat даёт
            # и тип, и время каталога, а его родителей проверяем один раз за обход.
            info = os.lstat(self._prefix + directory)
            mtime = info.st_mtime_ns if stat_mode.S_ISDIR(info.st_mode) else None
        except FileNotFoundError, NotADirectoryError:
            mtime = None
        self._directories[directory] = mtime
        return mtime


def scan(config: Config, classifier: Classifier | None = None) -> list[ScannedFile]:
    """Полный обход: все анализируемые файлы проекта, отсортированные по пути."""
    classifier = classifier or Classifier(config)
    result = [
        item
        for path in _candidate_paths(config.root, classifier.pathspecs)
        if (item := classifier.classify(path)) is not None
    ]
    result.sort(key=lambda item: item.path)
    return result


def directories(paths: Iterable[str]) -> set[str]:
    """Все каталоги-предки путей, включая корень (``""``)."""
    result: set[str] = {""}
    for path in paths:
        directory = path.rpartition("/")[0]
        while directory and directory not in result:
            result.add(directory)
            directory = directory.rpartition("/")[0]
    return result


# --- git ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GitState:
    """Состояние рабочей копии, которое быстрый поиск изменений сравнивает с прошлым."""

    head: str
    dirty: frozenset[str]


def git_state(root: Path) -> GitState | None:
    """Текущий коммит и изменённые отслеживаемые файлы; ``None``, если корень не в git."""
    # WHY: три независимых вызова идут параллельно: каждый запрос платит за самый долгий
    # из них (diff-files, stat всех отслеживаемых файлов), а не за сумму.
    head, worktree, staged = _git_parallel(
        root,
        ("rev-parse", "HEAD"),
        ("diff-files", "--no-renames", "--name-only", "-z", "--relative"),
        (
            "diff-index",
            "--cached",
            "--no-renames",
            "--name-only",
            "-z",
            "--relative",
            "HEAD",
        ),
    )
    if head is None or worktree is None or staged is None:
        return None
    return GitState(
        head=head.decode().strip(),
        dirty=frozenset(_split_z(worktree) | _split_z(staged)),
    )


def git_changed_between(root: Path, old: str, new: str) -> set[str] | None:
    """Файлы, изменённые коммитами между ``old`` и ``new``; ``None``, если ``old`` пропал."""
    if old == new:
        return set()
    if not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", rev) for rev in (old, new)):
        return None
    return _git_paths_z(
        root, "diff", "--name-only", "-z", "--relative", "--no-renames", old, new
    )


def git_untracked(root: Path, pathspecs: Iterable[str]) -> set[str] | None:
    """Неотслеживаемые неигнорируемые файлы под ``pathspecs``."""
    specs = [_pathspec(spec) for spec in pathspecs]
    if not specs:
        return set()
    return _git_paths_z(
        root, "ls-files", "-z", "--others", "--exclude-standard", "--", *specs
    )


def _git(root: Path, *args: str) -> bytes | None:
    git = shutil.which("git")
    if git is None:
        return None
    completed = subprocess.run(  # noqa: S603  # аргументы — литералы и пути из конфигурации
        [git, "-C", str(root), *args], capture_output=True, check=False
    )
    return completed.stdout if completed.returncode == 0 else None


def _git_parallel(root: Path, *commands: tuple[str, ...]) -> list[bytes | None]:
    git = shutil.which("git")
    if git is None:
        return [None] * len(commands)
    processes = [
        subprocess.Popen(  # noqa: S603  # аргументы — литералы и пути из конфигурации
            [git, "-C", str(root), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        for args in commands
    ]
    # Процессы читаются по очереди: заполненный канал только приостановит git до чтения.
    outputs = [process.communicate()[0] for process in processes]
    return [
        output if process.returncode == 0 else None
        for process, output in zip(processes, outputs, strict=True)
    ]


def _git_paths_z(root: Path, *args: str) -> set[str] | None:
    output = _git(root, *args)
    return None if output is None else _split_z(output)


def _split_z(output: bytes) -> set[str]:
    # SQLite не хранит имена с некорректными байтами UTF-8. Подмена байтов
    # символом замены могла бы указать на другой файл.
    return {
        name
        for name in output.decode(errors="surrogateescape").split("\0")
        if name and not _SURROGATE.search(name)
    }


def _pathspec(spec: str) -> str:
    return f":(glob){spec}" if glob.has_magic(spec) else f":(literal){spec}"


def _candidate_paths(root: Path, pathspecs: list[str]) -> Iterator[str]:
    # WHY: git сам применяет все .gitignore, включая вложенные и глобальный; повторять
    # его правила вручную — значит расходиться с ним на краевых случаях. Пути из
    # .atlas.json передаются ему же: фильтр на C вдвое быстрее, чем по всему дереву в Python.
    listed = _git_paths_z(
        root,
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        *(_pathspec(spec) for spec in pathspecs),
    )
    if listed is not None:
        yield from listed
        return
    yield from _walk_paths(root)


def _walk_paths(root: Path) -> Iterator[str]:
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in _EXCLUDED_SEGMENTS and not _SURROGATE.search(name)
        )
        relative = Path(directory).relative_to(root).as_posix()
        prefix = "" if relative == "." else relative + "/"
        for filename in filenames:
            yield prefix + filename


def _builtin_excluded(path: str) -> bool:
    parts = path.split("/")
    if any(part in _EXCLUDED_SEGMENTS for part in parts[:-1]):
        return True
    name = parts[-1]
    return name.startswith(".env") or name.endswith((".min.js", ".min.mjs"))


def _default_scope(path: str, language: Language) -> str:
    if language is Language.MARKDOWN:
        name = path.rsplit("/", 1)[-1]
        agent = name in {"AGENTS.md", "CLAUDE.md"} or path.startswith(".agents/")
        return "agent" if agent else "documentation"
    parts = path.split("/")
    if "tests" in parts[:-1] or "__tests__" in parts[:-1] or _TEST_FILE.search(path):
        return "test"
    return "source"
