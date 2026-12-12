"""Разрешение спецификаторов ES-модулей в файлы проекта.

Порядок как у TypeScript: относительный путь, ``paths`` и ``baseUrl`` из ближайшего
``tsconfig.json`` с учётом ``extends``, workspace-пакет, иначе внешний пакет.
"""

import posixpath
from dataclasses import dataclass
from functools import cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Mapping

EXTERNAL = "external"
_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".d.ts", ".js", ".jsx", ".mjs", ".cjs")
_JS_TO_TS = {
    ".js": (".ts", ".tsx"),
    ".jsx": (".tsx",),
    ".mjs": (".mts",),
    ".cjs": (".cts",),
}
# Ресурсы, которые импортирует сборщик (Vite, webpack): это не код, в индексе файла для них нет.
_ASSET_EXTENSIONS = frozenset(
    (
        ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".bmp",
        ".css", ".scss", ".sass", ".less",
        ".woff", ".woff2", ".ttf", ".otf", ".eot",
        ".mp3", ".mp4", ".webm", ".ogg", ".wav",
    )
)  # fmt: skip
_CONFIG_NAMES = ("tsconfig.json", "jsconfig.json")


@dataclass(frozen=True, slots=True)
class _TsConfig:
    paths_dir: str
    base_url: str | None
    paths: tuple[tuple[str, tuple[str, ...]], ...]


class ModuleResolver:
    """Находит файл модуля по спецификатору импорта из файла ``from_path``."""

    def __init__(
        self,
        files: Collection[str],
        configs: Mapping[str, dict[str, Any]],
        *,
        track: Callable[[str], None] | None = None,
    ) -> None:
        self._track = track
        self._configs = configs
        self._files = files
        self._config_for_dir = cache(self._config_for_dir_uncached)
        self._resolve = cache(self._resolve_uncached)
        self._workspaces = _workspaces(configs)

    def resolve(self, specifier: str, from_path: str) -> str | None:
        """Путь файла, ``EXTERNAL`` для пакета или ресурса, ``None``, если файл не найден."""
        result, probes = self._resolve(specifier, posixpath.dirname(from_path))
        # WHY: кэш общий для каталога, зависимости нужны каждому файлу.
        # Более приоритетный файл может появиться и перед уже найденным.
        if self._track is not None:
            for base in probes:
                self._track(f"js-probe:{base}")
        return result

    def _resolve_uncached(
        self, specifier: str, directory: str
    ) -> tuple[str | None, tuple[str, ...]]:
        probes: list[str] = []
        found = self._locate(specifier, directory, probes)
        if found is None and _is_asset(specifier):
            # WHY: ресурс (svg, css, шрифт) не код и в индекс не попадает; «не найден» тут
            # не дыра графа, поэтому статус external, а не unresolved.
            found = EXTERNAL
        return found, tuple(probes)

    def _locate(self, specifier: str, directory: str, probes: list[str]) -> str | None:
        if specifier.startswith((".", "/")):
            base = posixpath.normpath(posixpath.join(directory, specifier))
            return self._probe(base, probes)
        config = self._config_for_dir(directory)
        if config is not None:
            for pattern, targets in config.paths:
                captured = _match(pattern, specifier)
                if captured is None:
                    continue
                base_dir = (
                    config.base_url if config.base_url is not None else config.paths_dir
                )
                for target in targets:
                    candidate = posixpath.normpath(
                        posixpath.join(base_dir, target.replace("*", captured, 1))
                    )
                    found = self._probe(candidate, probes)
                    if found is not None:
                        return found
                return None
            if config.base_url is not None:
                found = self._probe(
                    posixpath.normpath(posixpath.join(config.base_url, specifier)),
                    probes,
                )
                if found is not None:
                    return found
        return self._workspace(specifier, directory, probes)

    def _workspace(
        self, specifier: str, directory: str, probes: list[str]
    ) -> str | None:
        if not self._workspaces:
            return EXTERNAL
        name, _, subpath = specifier.partition("/")
        if name.startswith("@"):
            package, _, subpath = subpath.partition("/")
            name += "/" + package
        for root, packages in self._workspaces.items():
            if root and directory != root and not directory.startswith(root + "/"):
                continue
            if name not in packages:
                continue
            base = packages[name]
            if base is None or ".." in subpath.split("/"):
                return None
            manifest = self._configs[base + "/package.json"]
            for entry in _entries(manifest, subpath):
                path = posixpath.normpath(posixpath.join(base, entry))
                if path.startswith(base + "/") and (found := self._probe(path, probes)):
                    return found
            return None
        return EXTERNAL

    def _probe(self, base: str, probes: list[str]) -> str | None:
        if base.startswith("../") or base == "..":
            return None
        probes.append(base)
        if base == ".":
            return self._index_file("")
        if base in self._files:
            return base
        suffix = posixpath.splitext(base)[1]
        if suffix in _JS_TO_TS:
            stem = base[: -len(suffix)]
            for replacement in _JS_TO_TS[suffix]:
                if stem + replacement in self._files:
                    return stem + replacement
        for extension in _EXTENSIONS:
            if base + extension in self._files:
                return base + extension
        return self._index_file(base + "/")

    def _index_file(self, prefix: str) -> str | None:
        for extension in _EXTENSIONS:
            index = f"{prefix}index{extension}"
            if index in self._files:
                return index
        return None

    def _config_for_dir_uncached(self, directory: str) -> _TsConfig | None:
        while True:
            for name in _CONFIG_NAMES:
                candidate = posixpath.join(directory, name)
                if candidate in self._configs:
                    return self._load_config(candidate)
            parent = posixpath.dirname(directory)
            if directory == parent:
                return None
            directory = parent

    def _load_config(self, path: str, depth: int = 0) -> _TsConfig | None:
        data = self._configs.get(path, {})
        directory = posixpath.dirname(path) or "."
        paths_dir = directory
        base_url: str | None = None
        paths: tuple[tuple[str, tuple[str, ...]], ...] = ()
        extends = data.get("extends")
        if isinstance(extends, str) and extends.startswith(".") and depth < 5:
            parent_path = posixpath.normpath(posixpath.join(directory, extends))
            if not parent_path.endswith(".json"):
                parent_path += ".json"
            parent = (
                self._load_config(parent_path, depth + 1)
                if parent_path in self._configs
                else None
            )
            if parent is not None:
                base_url, paths, paths_dir = (
                    parent.base_url,
                    parent.paths,
                    parent.paths_dir,
                )
        options = data.get("compilerOptions")
        if isinstance(options, dict):
            if isinstance(options.get("baseUrl"), str):
                base_url = posixpath.normpath(
                    posixpath.join(directory, options["baseUrl"])
                )
            raw_paths = options.get("paths")
            if isinstance(raw_paths, dict):
                paths_dir = directory
                aliases = [
                    (pattern, tuple(t for t in targets if isinstance(t, str)))
                    for pattern, targets in raw_paths.items()
                    if isinstance(targets, list) and pattern.count("*") <= 1
                ]
                aliases.sort(key=lambda item: _pattern_order(item[0]))
                paths = tuple(aliases)
        return _TsConfig(paths_dir=paths_dir, base_url=base_url, paths=paths)


def module_keys(path: str) -> set[str]:
    """Какие проверки импорта JS/TS меняет появление или удаление этого файла."""
    bases = {path}
    for extension in _EXTENSIONS:
        if not path.endswith(extension):
            continue
        stem = path.removesuffix(extension)
        bases.add(stem)
        if posixpath.basename(stem) == "index":
            bases.add(posixpath.dirname(stem) or ".")
        for js, replacements in _JS_TO_TS.items():
            if extension in replacements:
                bases.add(stem + js)
    return {f"js-probe:{base}" for base in bases}


def _workspaces(
    configs: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, str | None]]:
    """Каталоги пакетов по имени, отдельно для каждого корня монорепозитория."""
    manifests = {
        posixpath.dirname(path): data
        for path, data in configs.items()
        if posixpath.basename(path) == "package.json"
    }
    roots: dict[str, dict[str, str | None]] = {}
    for root in sorted(manifests, key=len, reverse=True):
        patterns = manifests[root].get("workspaces")
        if isinstance(patterns, dict):
            patterns = patterns.get("packages")
        if not isinstance(patterns, list):
            continue
        packages: dict[str, str | None] = {}
        for directory, data in manifests.items():
            name = data.get("name")
            if not isinstance(name, str) or not name or root == directory:
                continue
            if root and not directory.startswith(root + "/"):
                continue
            relative = PurePosixPath(directory).relative_to(root)
            if any(
                relative.full_match(p) for p in patterns if isinstance(p, str) and p
            ):
                # WHY: два одноимённых пакета не дают однозначной цели импорта.
                packages[name] = directory if name not in packages else None
        roots[root] = packages
    return roots


def _entries(package: Mapping[str, Any], subpath: str) -> Iterator[str]:
    """Точки входа пакета, включая исходники без собранного dist."""
    exports = package.get("exports")
    key = f"./{subpath}" if subpath else "."
    captured = ""
    if isinstance(exports, dict) and any(k.startswith(".") for k in exports):
        if key in exports:
            exports = exports[key]
        else:
            for pattern in sorted(exports, key=_pattern_order):
                match = _match(pattern, key)
                if match is not None:
                    captured = match
                    exports = exports[pattern]
                    break
            else:
                return
        if exports is None:
            return
    elif exports is not None and subpath:
        return
    if isinstance(exports, str):
        yield exports.replace("*", captured, 1)
    elif isinstance(exports, dict):
        for condition in ("source", "import", "default", "require", "types"):
            target = exports.get(condition)
            if isinstance(target, str):
                yield target.replace("*", captured, 1)
    if subpath:
        if exports is None:
            yield subpath
            yield "src/" + subpath
        return
    for field in ("source", "module", "main"):
        target = package.get(field)
        if isinstance(target, str):
            yield target
    yield "src/index"
    yield "index"


def _is_asset(specifier: str) -> bool:
    """Спецификатор указывает на ресурс: расширение из списка, суффикс ``?query`` не считается."""
    return (
        PurePosixPath(specifier.partition("?")[0]).suffix.lower() in _ASSET_EXTENSIONS
    )


def _pattern_order(pattern: str) -> tuple[bool, int]:
    """Сначала точные имена, затем шаблоны с самым длинным префиксом."""
    return "*" in pattern, -len(pattern.partition("*")[0])


def _match(pattern: str, specifier: str) -> str | None:
    """Часть спецификатора, попавшая под ``*`` шаблона, или ``None``."""
    if "*" not in pattern:
        return "" if pattern == specifier else None
    prefix, _, suffix = pattern.partition("*")
    if (
        specifier.startswith(prefix)
        and specifier.endswith(suffix)
        and len(specifier) >= len(prefix) + len(suffix)
    ):
        return specifier[len(prefix) : len(specifier) - len(suffix)]
    return None
