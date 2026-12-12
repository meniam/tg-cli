"""Сверка индекса с рабочей копией перед каждой командой.

Файл перечитывается, только если изменились размер или mtime, и переразбирается, только
если изменился хеш. Переразрешаются все ссылки файлов, чьи зависимости изменились:
имена, типы, импорты и промежуточные реэкспорты. Запись идёт одной транзакцией под блокировкой.
"""

import hashlib
import json
import os
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass, field, replace
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any
lazy from concurrent.futures import ProcessPoolExecutor

from atlas.model import FileExtract, Language, Node, NodeKind, RefStatus, node_id
from atlas.progress import Progress
from atlas.records import NodeRow
from atlas.scan import (
    Classifier,
    ScannedFile,
    directories,
    git_changed_between,
    git_state,
    git_untracked,
    read_source,
    scan,
)
from atlas.store.db import FileRow, RefRow, Store, dumps
lazy from atlas.frameworks import layer, nextjs
lazy from atlas.generated import is_generated
lazy from atlas.parse import ansible, chunks, ecmascript, go, php, python
lazy from atlas.resolve import go_implements, implementations
lazy from atlas.resolve.common import MAX_CANDIDATES
lazy from atlas.resolve.index import node_keys
lazy from atlas.resolve.inputs import ResolutionInputs, read_inputs
lazy from atlas.resolve.modules import module_keys
lazy from atlas.resolve.resolver import Resolver
lazy from atlas.store.symbols import SymbolSelection

if TYPE_CHECKING:
    from atlas.config import Config
    from atlas.model import Ref
    from atlas.resolve.common import Resolution

type ResolverFactory = Callable[
    [Iterable[NodeRow], set[str], ResolutionInputs], Resolver
]

_SELECTIVE_LIMIT = 1024
_MAX_LOOKUP_ROUNDS = 12
_JS = frozenset({"typescript", "tsx", "javascript"})
_INTERFACES = _JS | {"go", "php"}
LOCK_TIMEOUT_SECONDS = 2.0
PARALLEL_THRESHOLD = 64
PROGRESS_THRESHOLD = 200
# Страховочный полный обход: быстрая проверка через git полна, но ошибка в ней не должна жить вечно.
FULL_SCAN_INTERVAL_SECONDS = 6 * 3600


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Что изменила синхронизация; попадает в поле ``index`` каждого ответа."""

    synced_files: int = 0
    removed_files: int = 0
    resolved_refs: int = 0
    duration_ms: int = 0
    full_rebuild: bool = False
    stale_files: tuple[str, ...] = field(default=())
    phases_ms: dict[str, int] = field(default_factory=dict)
    check: str = ""


if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle: IO[str]) -> bool:
        """Неблокирующая блокировка первого байта файла; ``False``, если байт занят."""
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(handle: IO[str]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(handle: IO[str]) -> bool:
        """Неблокирующая ``flock``; ``False``, если файл занят."""
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(handle: IO[str]) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def write_lock(config: Config, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[bool]:
    """Блокировка записи; ``False``, если её держит другой процесс дольше ``timeout``."""
    config.index_dir.mkdir(parents=True, exist_ok=True)
    _ensure_gitignore(config)
    if config.lock_path.is_symlink():
        raise OSError(f"Lock file must not be a symbolic link: {config.lock_path}")
    with config.lock_path.open("a+") as handle:
        deadline = time.monotonic() + timeout
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(0.05)
        try:
            yield True
        finally:
            _unlock(handle)


@dataclass(frozen=True, slots=True)
class _Parsed:
    item: ScannedFile
    sha: str
    extract: FileExtract


def synchronize(
    config: Config,
    store: Store,
    *,
    resolver_factory: ResolverFactory,
    full: bool = False,
) -> SyncReport:
    """Привести индекс в соответствие с диском.

    Изменения ищутся через git, если это возможно, иначе полным обходом (раздел про
    свежесть в ``scan``). Прогресс по этапам идёт в stderr, если работы много.

    Returns:
        Отчёт об изменениях и затраченном времени.

    """
    started = time.monotonic()
    rebuild = full or store.get_meta("paths_hash") != config.paths_hash
    progress = Progress(enabled=rebuild)
    classifier = Classifier(config)
    changes = None if rebuild else _git_changes(config, store, classifier)
    if changes is None:
        progress.start("scan", 0)
        changes = _full_changes(config, classifier, {} if rebuild else store.files())
        progress.advance(changes.scanned)
        progress.finish()
    candidates, removed, known = changes.candidates, changes.removed, changes.known
    input_dirs = changes.input_dirs
    input_dirs.update(changes.dirs)
    previous_inputs = json.loads(store.get_meta("input_directories") or "{}")
    inputs = read_inputs(config.root, input_dirs, previous_inputs)
    markers = json.dumps(inputs.markers)
    if not rebuild and store.get_meta("codebase_markers") != markers:
        return synchronize(config, store, resolver_factory=resolver_factory, full=True)
    module_changes = inputs.changed_modules(store.get_meta("resolution_inputs"))
    bases = layer.codebases(inputs.markers)
    php_inputs, js_inputs = layer.input_digests(config, bases, store)
    bridge_config = dumps(
        ([astuple(b) for b in config.http_bridges], config.http_wrappers)
    )
    php_changed = rebuild or store.get_meta("symfony_inputs") != php_inputs
    js_changed = rebuild or store.get_meta("nextjs_inputs") != js_inputs
    bridge_changed = store.get_meta("bridge_config") != bridge_config
    if (
        not candidates
        and not removed
        and not rebuild
        and not module_changes
        and not (php_changed or js_changed or bridge_changed)
    ):
        if changes.state_changed(store) or previous_inputs != inputs.directories:
            with store.transaction():
                changes.save(store)
                store.set_meta("input_directories", json.dumps(inputs.directories))
        return SyncReport(duration_ms=_elapsed(started), check=changes.check)
    if len(candidates) > PROGRESS_THRESHOLD:
        progress = _enable(progress)

    if rebuild:
        languages = {str(item.language) for item in candidates}
        synced_files = len(candidates)
    else:
        progress.start("parse", len(candidates))
        changed: list[_Parsed] = []
        touched: list[tuple[int, ScannedFile]] = []
        for item, (sha, extract) in zip(
            candidates, _parse_all(config.root, candidates, known), strict=True
        ):
            row = known.get(item.path)
            if row is not None and row.sha256 == sha:
                touched.append((row.id, item))
            elif extract is not None:
                changed.append(_Parsed(item, sha, extract))
            progress.advance()
        progress.finish()

        languages = {str(p.item.language) for p in changed} | {
            known[path].language for path in removed
        }
        synced_files = len(changed)
    affected = set(languages)
    with store.transaction():
        if rebuild:
            resolved = _write_full(
                store, config.root, candidates, progress, resolver_factory, inputs
            )
        else:
            old_ids = [known[p.item.path].id for p in changed if p.item.path in known]
            old_ids += [known[path].id for path in removed]
            if languages & _JS:
                js_changed |= any(
                    nextjs.is_route_source(p.item.codebase, p.item.path)
                    for p in changed
                    if p.item.language in _JS
                ) or any(
                    nextjs.is_route_source(known[path].codebase, path)
                    for path in removed
                    if known[path].language in _JS
                )
                # WHY: при удалении последнего вызова его уже нет в новом разборе.
                bridge_changed |= any(p.extract.http_calls for p in changed) or bool(
                    store.execute(
                        "SELECT 1 FROM http_calls WHERE file_id IN (SELECT value FROM json_each(?)) LIMIT 1",
                        (dumps(old_ids),),
                    ).fetchone()
                )
            moved = [
                *removed,
                *(p.item.path for p in changed if p.item.path not in known),
            ]
            resolved, resolved_languages = _write_incremental(
                store,
                changed,
                touched,
                old_ids,
                moved,
                progress,
                resolver_factory,
                inputs,
                module_changes,
            )
            affected.update(resolved_languages)
        if affected & _JS:
            affected.update(_JS)
        if affected & _INTERFACES:
            progress.start("implementations", 0)
            if "go" in affected:
                progress.advance(go_implements.rebuild(store))
            progress.advance(implementations.rebuild(store, affected & _INTERFACES))
            progress.finish()
        php_changed |= "php" in languages
        if php_changed or js_changed or bridge_changed:
            progress.start("frameworks", 0)
            built = layer.rebuild(store, config, bases, php=php_changed, js=js_changed)
            progress.advance(built.routes)
            progress.finish()
            store.set_meta("frameworks", built.as_meta())
            store.set_meta("nextjs_inputs", js_inputs)
            store.set_meta("bridge_config", bridge_config)
        changes.save(store)
        store.set_meta("input_directories", json.dumps(inputs.directories))
        store.set_meta("resolution_inputs", inputs.digest)
        store.set_meta("codebase_markers", markers)
        store.set_meta("paths_hash", config.paths_hash)
        store.set_meta("synced_at", str(int(time.time())))
    return SyncReport(
        synced_files=synced_files,
        removed_files=len(removed),
        resolved_refs=resolved,
        duration_ms=_elapsed(started),
        full_rebuild=rebuild,
        phases_ms=dict(progress.phases_ms),
        check=changes.check,
    )


def stale_files(config: Config, store: Store) -> tuple[str, ...]:
    """Файлы, изменённые после последней синхронизации; без записи в базу."""
    classifier = Classifier(config)
    changes = _git_changes(config, store, classifier) or _full_changes(
        config, classifier, store.files()
    )
    return tuple(
        sorted({item.path for item in changes.candidates} | set(changes.removed))
    )


@dataclass(slots=True)
class _Changes:
    """Что изменилось на диске и какое состояние сохранить для следующей быстрой проверки."""

    check: str
    candidates: list[ScannedFile]
    removed: list[str]
    scanned: int
    head: str | None
    dirty: set[str]
    untracked: set[str]
    dirs: dict[str, int | None]
    replace_dirs: bool
    # Строки индекса по путям из candidates и removed; быстрая проверка читает только их.
    known: dict[str, FileRow]
    input_dirs: dict[str, int | None] = field(default_factory=dict)

    def state_changed(self, store: Store) -> bool:
        """Нужно ли записать новое состояние, хотя индекс не изменился."""
        return (
            self.check == "full"
            or bool(self.dirs)
            or store.get_meta("git_head") != self.head
            or set(_json_list(store.get_meta("git_dirty"))) != self.dirty
            or set(_json_list(store.get_meta("git_untracked"))) != self.untracked
        )

    def save(self, store: Store) -> None:
        """Записать состояние в текущей транзакции."""
        if self.replace_dirs:
            store.replace_dirs(
                {path: mtime for path, mtime in self.dirs.items() if mtime is not None}
            )
        else:
            store.update_dirs(self.dirs)
        if self.check == "full":
            store.set_meta("full_scan_at", str(int(time.time())))
        if self.head is None:
            store.set_meta("git_head", "")
            return
        store.set_meta("git_head", self.head)
        store.set_meta("git_dirty", json.dumps(sorted(self.dirty), ensure_ascii=False))
        store.set_meta(
            "git_untracked", json.dumps(sorted(self.untracked), ensure_ascii=False)
        )


def _full_changes(
    config: Config, classifier: Classifier, known: dict[str, FileRow]
) -> _Changes:
    """Полный обход: ``stat`` каждого файла; заодно снимается состояние git для быстрых проверок."""
    scanned = {item.path: item for item in scan(config, classifier)}
    candidates = [
        item
        for path, item in scanned.items()
        if (row := known.get(path)) is None
        or (row.size, row.mtime_ns) != (item.size, item.mtime_ns)
    ]
    removed = sorted(set(known) - set(scanned))
    state = git_state(config.root)
    untracked: set[str] = set()
    if state is not None:
        found = git_untracked(config.root, classifier.pathspecs)
        untracked = (found or set()) & set(scanned)
    dirs: dict[str, int | None] = {
        path: classifier.dir_mtime(path) for path in directories(scanned)
    }
    return _Changes(
        check="full",
        candidates=candidates,
        removed=removed,
        scanned=len(scanned),
        head=state.head if state else None,
        dirty=set(state.dirty) if state else set(),
        untracked=untracked,
        dirs=dirs,
        replace_dirs=True,
        known=known,
    )


def _git_changes(
    config: Config, store: Store, classifier: Classifier
) -> _Changes | None:
    """Быстрая проверка через git; ``None``, если она невозможна и нужен полный обход.

    Проверяются только файлы, которые могли измениться: из коммитов после прошлой
    синхронизации, изменённые сейчас, изменённые в прошлый раз (их могли откатить),
    неотслеживаемые и лежащие в каталогах, чей mtime сдвинулся (создание и удаление файла).

    Returns:
        Набор изменений или None для полного обхода.

    """
    last_head = store.get_meta("git_head")
    full_at = store.get_meta("full_scan_at")
    if (
        not last_head
        or full_at is None
        or time.time() - int(full_at) > FULL_SCAN_INTERVAL_SECONDS
    ):
        return None
    state = git_state(config.root)
    if state is None:
        return None
    committed = git_changed_between(config.root, last_head, state.head)
    if committed is None:
        return None
    last_dirty = set(_json_list(store.get_meta("git_dirty")))
    last_untracked = set(_json_list(store.get_meta("git_untracked")))
    # WHY: правка правил меняет состав индекса даже без изменения mtime каталогов.
    if any(
        p.rpartition("/")[2] == ".gitignore"
        for p in committed | state.dirty | last_dirty
    ):
        return None

    stored_dirs = store.dirs()
    changed_dirs: dict[str, int | None] = {}
    for directory, mtime in stored_dirs.items():
        current = classifier.dir_mtime(directory)
        if current != mtime:
            changed_dirs[directory] = current
    # WHY: вся таблица файлов нужна, только когда сдвинулся mtime каталога, то есть файл
    # создан или удалён. В остальных запросах хватает строк проверяемых путей, а чтение
    # всех строк стоило ~40 мс на каждый запрос.
    known = store.files() if changed_dirs else {}
    fresh, new_dirs = _files_in_dirs(
        config.root, [d for d, m in changed_dirs.items() if m is not None], known
    )
    new_untracked: set[str] = set()
    if fresh or new_dirs:
        specs = [*fresh, *(f"{d}/" for d in new_dirs)]
        found = git_untracked(config.root, specs)
        if found is None or any(p.rpartition("/")[2] == ".gitignore" for p in found):
            return None
        new_untracked = found

    in_changed_dirs = {
        path for path in known if path.rpartition("/")[0] in changed_dirs
    }
    check = (
        committed
        | state.dirty
        | last_dirty
        | last_untracked
        | new_untracked
        | in_changed_dirs
    )
    if not changed_dirs:
        known = store.files_at(check)
    items = {path: classifier.classify(path) for path in check}
    candidates = [
        item
        for path, item in items.items()
        if item is not None
        and (
            (row := known.get(path)) is None
            or (row.size, row.mtime_ns) != (item.size, item.mtime_ns)
        )
    ]
    removed = sorted(
        path for path, item in items.items() if item is None and path in known
    )
    untracked = {
        path
        for path in (last_untracked | new_untracked) - committed
        if items.get(path) is not None or (path not in items and path in known)
    }
    for item in candidates:
        for directory in directories([item.path]):
            if directory not in changed_dirs and directory not in stored_dirs:
                changed_dirs[directory] = classifier.dir_mtime(directory)
    return _Changes(
        check="git",
        candidates=sorted(candidates, key=lambda item: item.path),
        removed=removed,
        scanned=len(items),
        head=state.head,
        dirty=set(state.dirty),
        untracked=untracked,
        dirs=changed_dirs,
        replace_dirs=False,
        known=known,
        input_dirs=dict(stored_dirs),
    )


def _files_in_dirs(
    root: Path, dirs: list[str], known: dict[str, FileRow]
) -> tuple[list[str], list[str]]:
    """Новые файлы и новые подкаталоги прямо внутри изменившихся каталогов."""
    known_dirs = directories(known)
    fresh: list[str] = []
    new_dirs: list[str] = []
    for directory in dirs:
        prefix = f"{directory}/" if directory else ""
        try:
            entries = list(os.scandir(root / directory if directory else root))
        except FileNotFoundError, NotADirectoryError:
            continue
        for entry in entries:
            path = prefix + entry.name
            if entry.is_dir(follow_symlinks=False):
                if path not in known_dirs and entry.name not in {
                    ".git",
                    "node_modules",
                    "vendor",
                    "var",
                }:
                    new_dirs.append(path)
            elif path not in known:
                fresh.append(path)
    return fresh, new_dirs


def _enable(progress: Progress) -> Progress:
    """Включить вывод посреди синхронизации, сохранив накопленное время этапов."""
    enabled = Progress()
    enabled.phases_ms.update(progress.phases_ms)
    return enabled


def _insert(
    store: Store, parsed: _Parsed, *, with_refs: bool
) -> tuple[int, dict[str, int]]:
    item = parsed.item
    file_id = store.insert_file(
        item.path,
        item.language,
        item.codebase,
        item.scope,
        (item.size, item.mtime_ns),
        parsed.sha,
        parsed.extract.errors,
        generated=parsed.extract.generated,
    )
    return file_id, store.insert_extract(
        parsed.extract, file_id, item.codebase, with_refs=with_refs
    )


def _write_full(
    store: Store,
    root: Path,
    candidates: list[ScannedFile],
    progress: Progress,
    resolver_factory: ResolverFactory,
    inputs: ResolutionInputs,
) -> int:
    """Полная пересборка: узлы пишутся первыми, ссылки разрешаются из памяти и пишутся один раз.

    Ссылка не проходит круг «вставить pending → прочитать → обновить», а индексы ссылок и
    рёбер строятся один раз в конце, а не поддерживаются на каждой вставке.

    Returns:
        Число записанных разрешённых рёбер.

    Raises:
        RuntimeError: Разбор пропустил файл без сохранённого хеша.
    """
    store.drop_bulk_indexes()
    store.delete_all()
    # WHY: хранение всех результатов разбора одновременно дублирует тексты,
    # узлы и рёбра в момент создания снимка. До разрешения доживают только ссылки.
    progress.start("parse", len(candidates))
    written: deque[tuple[ScannedFile, int, dict[str, int], tuple[Ref, ...]]] = deque()
    write_time = 0.0
    total_refs = 0
    for item, (sha, extract) in zip(
        candidates, _parse_all(root, candidates, {}), strict=True
    ):
        if extract is None:
            raise RuntimeError(f"No extract for {item.path} on full rebuild")
        start = time.monotonic()
        file_id, ids = _insert(store, _Parsed(item, sha, extract), with_refs=False)
        if extract.refs:
            written.append((item, file_id, ids, extract.refs))
            total_refs += len(extract.refs)
        write_time += time.monotonic() - start
        progress.advance()
    progress.finish(split=("write", write_time))

    paths = {item.path for item in candidates}
    resolver = resolver_factory(store.resolution_nodes(), paths, inputs)
    progress.start("resolve", total_refs)
    batch = _Batch(store, full=True)
    while written:
        item, file_id, ids, refs = written.popleft()
        for ref in refs:
            source = ids.get(ref.source)
            if source is None:
                continue
            row = RefRow(
                id=0,
                source=source,
                file_id=file_id,
                path=item.path,
                name=ref.name,
                kind=ref.kind,
                line=ref.line,
                col=ref.col,
                context=ref.context,
                status=RefStatus.PENDING,
                target=None,
            )
            batch.add(row, ref.name_tail, resolver.resolve(row, item.language))
        progress.advance(len(refs))
    batch.flush()
    store.save_dependencies(resolver.index.dependencies)
    progress.finish()

    progress.start("indexes", 0)
    store.create_bulk_indexes()
    progress.finish()
    return batch.edges


def _change_keys(store: Store, file_ids: list[int]) -> set[str]:
    """Какие запросы к символам могли изменить ответ до или после замены файлов."""
    keys: set[str] = set()
    methods: set[tuple[str, str, str, str]] = set()
    for node in store.nodes_in_files(file_ids):
        current = node_keys(node)
        if node.kind == "method" and node.language in {"php", "python", "go"}:
            current.remove(f"name:{node.codebase}:{node.name}")
            methods.add((node.name, node.codebase, node.language, node.path))
        keys.update(current)
    if methods:
        # WHY: если раньше по пути есть уже MAX_CANDIDATES методов, ответ
        # по короткому имени остаётся ambiguous с теми же первыми кандидатами.
        # Полное имя и путь всё равно проверяются. Оба снимка проверяем отдельно.
        rows = store.execute(
            "WITH methods AS (SELECT value->>0 AS name, value->>1 AS base, "
            "value->>2 AS lang, value->>3 AS path FROM json_each(?)) "
            "SELECT name, base FROM methods m WHERE NOT EXISTS ("
            "SELECT 1 FROM nodes n WHERE n.name=m.name AND n.codebase=m.base "
            "AND n.language=m.lang AND n.kind='method' AND n.path < m.path "
            "LIMIT 1 OFFSET ?)",
            (dumps(list(methods)), MAX_CANDIDATES - 1),
        )
        keys.update(f"name:{base}:{name}" for name, base in rows)
    return keys


def _write_incremental(
    store: Store,
    changed: list[_Parsed],
    touched: list[tuple[int, ScannedFile]],
    old_ids: list[int],
    moved: list[str],
    progress: Progress,
    resolver_factory: ResolverFactory,
    inputs: ResolutionInputs,
    module_changes: set[str],
) -> tuple[int, set[str]]:
    """Обычная синхронизация: заменить изменённые файлы и переразрешить затронутые ссылки."""
    progress.start("write", len(changed))

    changed_keys = _change_keys(store, old_ids)
    store.delete_files(old_ids)
    for file_id, item in touched:
        store.touch_file(file_id, item.size, item.mtime_ns)
    if not old_ids and not changed and not module_changes:
        progress.finish()
        return 0, set()
    new_ids: list[int] = []
    for parsed in changed:
        file_id, _ = _insert(store, parsed, with_refs=True)
        new_ids.append(file_id)
        progress.advance()
    changed.clear()
    changed_keys.update(_change_keys(store, new_ids))
    changed_keys.update(module_changes)
    for path in moved:
        changed_keys.update(module_keys(path))
        if path.endswith((".py", ".pyi")):
            changed_keys.add("modules:python")
        if path.endswith(".go"):
            changed_keys.add("modules:go")
    progress.finish()

    ref_ids, languages = store.ref_ids_to_resolve(changed_keys)
    progress.start("resolve", len(ref_ids))
    if not ref_ids:
        progress.finish()
        return 0, set()
    if languages & _JS:
        languages.update(_JS)
    # WHY: при смене конфигурации модулей затронуты тысячи файлов. Для них
    # один проход по языку дешевле повторных выборок по отдельным именам.
    batch = _Batch(store, full=False)
    if len(ref_ids) <= _SELECTIVE_LIMIT:
        refs = store.refs_by_id(ref_ids)
        files = _resolution_files(store, languages, refs)
        resolver = _selective_resolver(
            store, refs, languages, resolver_factory, inputs, files
        )
        _resolve_batch(store, resolver, refs, files, batch)
        progress.advance(len(refs))
    else:
        files = dict(store.execute("SELECT path, language FROM files"))
        resolver = resolver_factory(
            store.resolution_nodes(languages), set(files), inputs
        )
        for offset in range(0, len(ref_ids), _Batch.SIZE):
            refs = store.refs_by_id(ref_ids[offset : offset + _Batch.SIZE])
            _resolve_batch(store, resolver, refs, files, batch)
            progress.advance(len(refs))
    store.save_dependencies(resolver.index.dependencies)
    progress.finish()
    return batch.edges, languages


def _resolution_files(
    store: Store, languages: set[str], refs: list[RefRow]
) -> dict[str, str]:
    # WHY: только разрешателям модулей нужен список путей. PHP, Ansible и
    # Markdown читают цели из снимка по имени или точному пути.
    if len(languages) == 1 and languages <= {"php", "markdown", "ansible"}:
        return dict.fromkeys((ref.path for ref in refs), next(iter(languages)))
    return dict(store.execute("SELECT path, language FROM files"))


def _selective_resolver(
    store: Store,
    refs: list[RefRow],
    languages: set[str],
    resolver_factory: ResolverFactory,
    inputs: ResolutionInputs,
    files: dict[str, str],
) -> Resolver:
    """Уточнять снимок, пока для всех обращений известен полный набор кандидатов.

    Returns:
        Разрешатель на достаточном снимке или на всём языке для длинных цепочек.
    """
    selection = SymbolSelection(store, languages)
    paths = set(files)
    for _ in range(_MAX_LOOKUP_ROUNDS):
        # WHY: первый проход может не знать предка или реэкспорт. После добора
        # строим чистый разрешатель, чтобы сбросить догадки и кэш промахов.
        ordered = sorted(
            selection.nodes.values(), key=lambda n: (n.path, n.start_line, n.id)
        )
        resolver = resolver_factory(ordered, paths, inputs)
        resolver.index.lookups = set()
        for ref in refs:
            resolver.resolve(ref, files[ref.path])
        if not selection.extend(resolver.index.lookups):
            resolver.index.lookups = None
            return resolver
    return resolver_factory(store.resolution_nodes(languages), paths, inputs)


def _resolve_batch(
    store: Store,
    resolver: Resolver,
    refs: list[RefRow],
    files: dict[str, str],
    batch: _Batch,
) -> None:
    store.delete_ref_edges(_previous_edges(refs))
    for ref in refs:
        batch.add(ref, "", resolver.resolve(ref, files[ref.path]))
    batch.flush()


def _previous_edges(refs: Iterable[RefRow]) -> Iterator[RefRow]:
    # WHY: в Go преобразование T(x) хранится как ссылка calls, но разрешатель
    # мог записать ребро references. После смены цели надо убрать и его.
    for ref in refs:
        yield ref
        if ref.target is not None and ref.kind == "calls" and ref.path.endswith(".go"):
            yield replace(ref, kind="references")


class _Batch:
    """Копит итоги разрешения и пишет их пачками: одиночные запросы — половина времени этапа.

    Внешние ссылки сохраняются для повторного разрешения при появлении модулей.
    """

    SIZE = 20_000

    def __init__(self, store: Store, *, full: bool) -> None:
        self._store = store
        self._full = full
        self._refs: list[tuple[Any, ...]] = []
        self._edges: list[tuple[Any, ...]] = []
        self.edges = 0

    def add(self, ref: RefRow, name_tail: str, result: Resolution) -> None:
        target = result.target
        target_id = target.id if target is not None else None
        target_file = target.file_id if target is not None else None
        candidates = (
            dumps([node.id for node in result.candidates])
            if result.candidates
            else None
        )
        if self._full:
            self._refs.append(
                (
                    ref.source,
                    ref.file_id,
                    ref.name,
                    name_tail,
                    ref.kind,
                    ref.line,
                    ref.col,
                    dumps(ref.context),
                    result.status,
                    target_id,
                    target_file,
                    candidates,
                )
            )
        else:
            self._refs.append(
                (result.status, target_id, target_file, candidates, ref.id)
            )
        if (
            result.status is RefStatus.RESOLVED
            and target is not None
            and target.id != ref.source
        ):
            self._edges.append(
                (
                    ref.source,
                    target.id,
                    result.kind or ref.kind,
                    ref.line,
                    ref.col,
                    result.provenance,
                    result.confidence,
                    result.via,
                    ref.file_id,
                )
            )
            self.edges += 1
        if len(self._refs) >= self.SIZE:
            self.flush()

    def flush(self) -> None:
        if self._full:
            self._store.insert_resolved_refs(self._refs)
        else:
            self._store.set_ref_results(self._refs)
        self._store.insert_edge_rows(self._edges)
        self._refs.clear()
        self._edges.clear()


def _parse_all(
    root: Path, items: list[ScannedFile], known: dict[str, FileRow]
) -> Iterator[tuple[str, FileExtract | None]]:
    """Результаты разбора в порядке ``items``, по мере готовности."""
    jobs = [
        (
            str(root),
            item.path,
            item.language,
            known[item.path].sha256 if item.path in known else None,
        )
        for item in items
    ]
    if len(jobs) < PARALLEL_THRESHOLD:
        yield from map(_parse_job, jobs)
        return
    workers = max(1, min(os.cpu_count() or 1, 8))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        yield from pool.map(_parse_job, jobs, chunksize=16, buffersize=2 * workers)


def _parse_job(
    job: tuple[str, str, Language, str | None],
) -> tuple[str, FileExtract | None]:
    root, path, language, previous_hash = job
    source = read_source(Path(root), path)
    sha = hashlib.sha256(source).hexdigest()
    return sha, None if sha == previous_hash else parse_source(path, source, language)


def parse_source(path: str, source: bytes, language: Language) -> FileExtract:
    """Извлечь граф и записи поиска одного файла; ошибка разбора не роняет синхронизацию."""
    generated = is_generated(path, source)
    try:
        match language:
            case Language.MARKDOWN:
                return replace(
                    chunks.markdown_extract(path, source), generated=generated
                )
            case Language.PHP:
                extract = php.extract(path, source)
            case Language.TYPESCRIPT | Language.TSX | Language.JAVASCRIPT:
                extract = ecmascript.extract(path, source, language)
            case Language.PYTHON:
                extract = python.extract(path, source)
            case Language.GO:
                extract = go.extract(path, source)
            case Language.ANSIBLE:
                extract = ansible.extract(path, source)
                if extract.nodes and extract.nodes[0].meta.get("vault"):
                    return replace(extract, generated=generated)
    except (ValueError, RecursionError, UnicodeError) as error:
        extract = _file_only(path, language, source)
        return replace(extract, errors=(f"parse error: {error}",), generated=generated)
    text = source.decode("utf-8", errors="replace")
    return replace(
        extract, chunks=chunks.code_chunks(extract, text), generated=generated
    )


def _file_only(path: str, language: Language, source: bytes) -> FileExtract:
    node = Node(
        id=node_id(NodeKind.FILE, path, path),
        kind=NodeKind.FILE,
        name=Path(path).name,
        qualified_name=path,
        path=path,
        language=language,
        start_line=1,
        end_line=source.count(b"\n") + 1,
    )
    return FileExtract(path, language, (node,), (), ())


def _ensure_gitignore(config: Config) -> None:
    """Каталог индекса вне ``var/`` не должен попасть в git."""
    gitignore = config.index_dir / ".gitignore"
    if not gitignore.exists():
        try:
            with gitignore.open("x", encoding="utf-8") as handle:
                handle.write("*\n")
        except FileExistsError:
            if gitignore.is_symlink():
                raise


def _json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    value = json.loads(raw)
    return [str(item) for item in value] if isinstance(value, list) else []


def _elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
