"""Чтение конфигурационных входов на границе файловой системы."""

import hashlib
import json
import os
import posixpath
import re
from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict

from atlas.scan import is_project_path, read_source

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_STRING = r'("(?:\\.|[^"\\])*")'
_COMMENT = re.compile(_STRING + r"|//[^\r\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)
_TRAILING_COMMA = re.compile(_STRING + r"|,(?=\s*[}\]])")
_MARKERS = frozenset({"composer.json", "package.json", "pyproject.toml", "go.mod"})
_CONFIGS = frozenset({"tsconfig.json", "jsconfig.json"})
_INPUTS = _MARKERS | _CONFIGS
_PACKAGE_FIELDS = ("name", "workspaces", "source", "module", "main", "exports")


class DirectoryInputs(TypedDict):
    """Кэш имён конфигурационных входов по mtime каталога."""

    mtime: int | None
    names: list[str]


@dataclass(frozen=True, slots=True)
class ResolutionInputs:
    """Снимок конфигов и границ кодовых баз."""

    configs: dict[str, dict[str, Any]]
    digest: str
    markers: tuple[str, ...]
    directories: dict[str, DirectoryInputs]

    def changed_modules(self, previous: str | None) -> set[str]:
        """Какие разрешатели зависят от изменившихся конфигов."""
        # WHY: на старом индексе общий хеш. За один проход обновляем ключи
        # зависимостей JS/TS и Go, не разбирая исходники заново.
        old = json.loads(previous) if previous and previous.startswith("{") else {}
        return {
            key
            for key, value in json.loads(self.digest).items()
            if old.get(key) != value
        }


def read_inputs(
    root: Path,
    directories: Mapping[str, int | None],
    previous: Mapping[str, DirectoryInputs],
) -> ResolutionInputs:
    """Прочитать конфиги, их extends и маркеры в каталогах анализируемого дерева."""
    configs: dict[str, dict[str, Any]] = {}
    workspace_roots: list[str] = []
    markers: list[str] = []
    current: dict[str, DirectoryInputs] = {}

    def read_config(path: str, depth: int = 0) -> None:
        if path in configs or depth > 5:
            return
        if not is_project_path(root, root / path) or not (root / path).is_file():
            return
        raw = read_jsonc(root / path)
        data: dict[str, Any] = {}
        options = raw.get("compilerOptions")
        if isinstance(options, dict):
            data["compilerOptions"] = {
                key: options[key] for key in ("baseUrl", "paths") if key in options
            }
        configs[path] = data
        parent = raw.get("extends")
        if isinstance(parent, str) and parent.startswith(".") and "\x00" not in parent:
            data["extends"] = parent
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), parent))
            if not target.endswith(".json"):
                target += ".json"
            read_config(target, depth + 1)

    for directory, mtime in sorted(directories.items()):
        cached = previous.get(directory)
        if cached is not None and mtime is not None and cached["mtime"] == mtime:
            names = set(cached["names"]) & _INPUTS
        else:
            if not is_project_path(root, root / directory):
                continue
            try:
                with os.scandir(root / directory) as entries:
                    names = {entry.name for entry in entries if entry.name in _INPUTS}
            except OSError:
                continue
        current[directory] = {"mtime": mtime, "names": sorted(names)}
        for name in current[directory]["names"]:
            path = posixpath.join(directory, name) if directory else name
            if name in _CONFIGS:
                read_config(path)
                continue
            if not is_project_path(root, root / path) or not (root / path).is_file():
                continue
            markers.append(path)
            if name == "go.mod":
                configs[path] = read_go_mod(root / path)
            elif name == "package.json":
                package = read_jsonc(root / path)
                # WHY: каталоги отсортированы от родителя к потомкам. Одиночные пакеты
                # задают границы кодовых баз, но их имя не влияет на разрешение импортов.
                if "workspaces" in package:
                    workspace_roots.append(directory + "/" if directory else "")
                elif "name" not in package or not any(
                    directory.startswith(prefix) for prefix in workspace_roots
                ):
                    continue
                configs[path] = {
                    key: package[key] for key in _PACKAGE_FIELDS if key in package
                }
    groups: dict[str, dict[str, object]] = {"modules:go": {}, "modules:ecmascript": {}}
    for path, data in configs.items():
        key = (
            "modules:go"
            if posixpath.basename(path) == "go.mod"
            else "modules:ecmascript"
        )
        groups[key][path] = data
    digest = json.dumps(
        {
            key: hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()
            for key, group in groups.items()
        }
    )
    return ResolutionInputs(configs, digest, tuple(sorted(markers)), current)


_GO_MODULE = re.compile(r'^[ \t]*module[ \t]+"?([^\s"]+)"?', re.MULTILINE)
_GO_REPLACE = re.compile(
    r'^[ \t]*(?:replace[ \t]+)?"?([^\s"=]+)"?(?:[ \t]+v\S+)?[ \t]*=>[ \t]*"?([^\s"]+)"?',
    re.MULTILINE,
)


def _read_text(path: Path) -> str:
    try:
        data = read_source(path.parent, path.name)
        if data.startswith((BOM_UTF16_LE, BOM_UTF16_BE)):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except OSError, ValueError:
        return ""


def read_go_mod(path: Path) -> dict[str, Any]:
    """Путь модуля и локальные ``replace`` из ``go.mod``; остальное разрешателю не нужно."""
    raw = _read_text(path)
    raw = re.sub(r"//[^\n]*", "", raw)
    data: dict[str, Any] = {}
    module = _GO_MODULE.search(raw)
    if module is not None:
        data["module"] = module.group(1)
    replaced = {
        match.group(1): match.group(2)
        for match in _GO_REPLACE.finditer(raw)
        if match.group(2).startswith((".", "/"))
    }
    if replaced:
        data["replace"] = replaced
    return data


def read_jsonc(path: Path) -> dict[str, Any]:
    """Прочитать JSON с комментариями и висячими запятыми, как пишут tsconfig."""
    raw = _read_text(path)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        stripped = _COMMENT.sub(lambda match: match.group(1) or " ", raw)
        stripped = _TRAILING_COMMA.sub(r"\1", stripped)
        try:
            data = json.loads(stripped)
        except ValueError, RecursionError:
            return {}
    except ValueError, RecursionError:
        return {}
    return data if isinstance(data, dict) else {}
