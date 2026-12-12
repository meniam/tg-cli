"""Правила разрешения ссылок между заметками Markdown: вики-ссылки, пути и якоря."""

import posixpath
import re
from bisect import bisect_left
from typing import TYPE_CHECKING

from atlas.model import Provenance, RefStatus
from atlas.parse.markdown import heading_key
from atlas.resolve.common import _EXTERNAL, _UNRESOLVED, BaseResolver, Resolution

if TYPE_CHECKING:
    from atlas.records import NodeRow, RefRow

# Вложение изображения или файла (``![[схема.png]]``): такие файлы в граф не входят.
_EXTENSION = re.compile(r"\.(?=[A-Za-z0-9]{1,5}$)(?!\d+$)")


class MarkdownResolver(BaseResolver):
    """Разрешение ссылок языка markdown; вид ссылки задают ``wiki`` и ``anchor`` контекста."""

    def resolve(self, ref: RefRow) -> Resolution:
        """Найти заметку или файл, на который ведёт ссылка, и проверить якорь в ней."""
        anchor = str(ref.context.get("anchor", ""))
        target = ref.name.removesuffix(f"#{anchor}") if anchor else ref.name
        if not target:
            # Якорь в самой заметке попадает сюда, только если он битый.
            return _UNRESOLVED
        if ref.context.get("wiki"):
            found = self._wikilink(ref, target)
        else:
            found = self._path(ref, target, str(ref.context.get("alt", "")))
        if found.target is None or not anchor:
            return found
        return found if _has_anchor(found.target, anchor) else _UNRESOLVED

    def _path(
        self, ref: RefRow, path: str, alt: str = "", how: str = "link"
    ) -> Resolution:
        # WHY: путь в ссылке читается и от папки файла, и от корня проекта: так ищет и сам
        # редактор заметок, а авторы пишут оба вида.
        for candidate in (path, alt):
            node = self._file_node(candidate) if candidate else None
            if node is not None:
                return Resolution(
                    RefStatus.RESOLVED,
                    node,
                    Provenance.RESOLVED,
                    0.95,
                    _via(ref, how),
                )
        # WHY: файла нет в индексе, но на диске он может быть (исключённая папка, документ вне
        # `paths.docs`). Битой ссылку называем, только если рядом с целью заметки индексируются:
        # так видно настоящие опечатки в путях и нет ложных `unresolved` на исключённое.
        # Картинка или архив без узла всегда внешний файл.
        if any(
            c.lower().endswith(".md") and self._index.has_notes_in(posixpath.dirname(c))
            for c in (path, alt)
            if c
        ):
            return _UNRESOLVED
        return _EXTERNAL

    def _wikilink(self, ref: RefRow, name: str) -> Resolution:
        name = name.strip()
        if name.endswith("/"):
            return _EXTERNAL
        if name.startswith(("./", "../")):
            relative = posixpath.normpath(
                posixpath.join(posixpath.dirname(ref.path), name)
            )
            if "." not in posixpath.basename(relative):
                relative += ".md"
            return self._path(ref, relative, how="wikilink")
        name = name.lower()
        folder_path, _, stem = name.removesuffix(".md").rpartition("/")
        found = self._index.notes(stem)
        if folder_path:
            wanted = f"{folder_path}/{stem}.md"
            found = [
                n
                for n in found
                if n.path.lower() == wanted or n.path.lower().endswith(f"/{wanted}")
            ]
        # WHY: имя файла сильнее псевдонима: ``[[План]]`` ведёт в ``План.md``, даже если
        # у другой заметки есть псевдоним «План».
        by_file = [n for n in found if n.name.lower() == f"{stem}.md"]
        via = "wikilink" if by_file or folder_path else "alias"
        found = by_file or found
        if len(found) == 1:
            return Resolution(
                RefStatus.RESOLVED,
                found[0],
                Provenance.RESOLVED,
                0.95,
                _via(ref, via),
            )
        if not found:
            # WHY: ``Встреча 2024.Q1`` бывает именем заметки, поэтому расширение смотрится
            # после поиска: нет заметки и есть расширение, значит это вложение.
            if not name.endswith(".md") and _EXTENSION.search(name):
                return _EXTERNAL
            # Папка, где заметки не индексируются (исключённый архив), не доказывает
            # опечатку: файл может лежать на диске.
            if folder_path and not self._index.has_notes_under(folder_path):
                return _EXTERNAL
            return _UNRESOLVED
        directory = posixpath.dirname(ref.path)
        nearby = [n for n in found if posixpath.dirname(n.path) == directory]
        if len(nearby) == 1:
            return Resolution(
                RefStatus.RESOLVED,
                nearby[0],
                Provenance.HEURISTIC,
                0.7,
                _via(ref, "same-folder"),
            )
        return self._ambiguous(found)


def _via(ref: RefRow, how: str) -> str:
    return f"markdown.{'embed' if ref.context.get('embed') else how}"


def _has_anchor(target: NodeRow, anchor: str) -> bool:
    """Есть ли в заметке заголовок или блок, на который указывает якорь.

    Якорь в файле не Markdown не проверяется: ``[текст](src/a.py#L10)`` остаётся ссылкой.

    Returns:
        Верно ли, что якорь есть в цели.
    """
    if target.language != "markdown":
        return True
    if anchor.startswith("^"):
        return anchor[1:].lower() in target.meta.get("blocks", ())
    # WHY: markdown_extract сортирует ключи. Для длинного оглавления полный просмотр
    # заголовков на каждую ссылку даёт квадратичное время.
    headings: list[str] = target.meta.get("headings", [])
    key = heading_key(anchor)
    index = bisect_left(headings, key)
    return index < len(headings) and headings[index] == key
