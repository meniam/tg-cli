"""Нарезка файла на записи полнотекстового поиска.

Якоря — начало файла, классы и функции с методами (для Markdown — заголовки). Запись
покрывает строки от своего якоря до следующего; длинный участок режется кусками по
``CHUNK_LINES`` строк, чтобы поиск попадал в нужное место длинного метода.
"""

import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from atlas.model import Chunk, EdgeKind, FileExtract, Language, Node, NodeKind, Ref
from atlas.parse import markdown
from atlas.text import frontmatter, normalize

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from atlas.bindings import Binding

CHUNK_LINES = 120
# Вид записи раздела Markdown; документ это или правило агента, говорит область файла.
SECTION = "section"

_ANCHOR_KINDS = frozenset(
    {
        NodeKind.CLASS,
        NodeKind.INTERFACE,
        NodeKind.TRAIT,
        NodeKind.ENUM,
        NodeKind.FUNCTION,
        NodeKind.METHOD,
        NodeKind.TYPE,
        NodeKind.PLAY,
        NodeKind.ROLE,
        NodeKind.TASK,
        NodeKind.HANDLER,
        NodeKind.GROUP,
        NodeKind.HOST,
        NodeKind.VARIABLE,
    }
)
# Поля шапки, которые называют документ: карточка хоста начинается с ``host: stat``.
_TITLE_KEYS = ("title", "name", "host")
_LINK = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)]*)?\)")


@dataclass(frozen=True, slots=True)
class _Anchor:
    line: int
    kind: str
    title: str
    symbols: tuple[str, ...]
    node_key: str | None


def code_chunks(extract: FileExtract, source: str) -> tuple[Chunk, ...]:
    """Записи поиска для файла кода по узлам, которые нашёл извлекатель.

    Вид записи — вид узла графа, как в ``node``: язык виден по расширению, тест — по
    области файла.

    Returns:
        Записи поиска файла.
    """
    file_node = next((n for n in extract.nodes if n.kind is NodeKind.FILE), None)
    relations = _relations(file_node)
    anchors = [
        _Anchor(1, NodeKind.FILE, extract.path, (), file_node.id if file_node else None)
    ]
    lines = source.splitlines()
    anchors.extend(
        _Anchor(
            _with_comment(lines, node.start_line)
            if node.kind is NodeKind.VARIABLE
            else node.start_line,
            node.kind,
            node.qualified_name,
            tuple(dict.fromkeys((node.name, node.qualified_name))),
            node.id,
        )
        for node in sorted(
            (n for n in extract.nodes if n.kind in _ANCHOR_KINDS),
            key=lambda n: (n.start_line, n.id),
        )
    )
    return _chunks(extract.path, lines, anchors, relations)


def _with_comment(lines: Sequence[str], start: int) -> int:
    """Первая строка комментария над переменной: он объясняет её и идёт в ту же запись.

    Returns:
        Номер первой строки подряд идущих комментариев над ``start`` или сам ``start``.
    """
    first = start
    while first > 1 and lines[first - 2].lstrip().startswith("#"):
        first -= 1
    return first


def markdown_extract(path: str, source: bytes) -> FileExtract:
    """Файловый узел, ссылки между заметками и записи поиска по заголовкам Markdown.

    Узел файла несёт в ``meta`` то, по чему разрешатель находит заметку и проверяет якорь:
    ``aliases``, ``headings`` (ключи заголовков), ``blocks``, ``tags``.

    Returns:
        Узел файла, ссылки заметки (``links``), записи поиска и поля шапки.
    """
    text = source.decode("utf-8", errors="replace")
    lines = text.splitlines()
    found = markdown.scan(path, text)
    anchors = [_Anchor(1, SECTION, path, (), None)]
    fields = frontmatter(text)
    for key in _TITLE_KEYS:
        if title := fields.get(key):
            anchors[0] = _Anchor(1, SECTION, title, (title,), None)
            break
    for number, heading in found.headings:
        if number > 1:
            anchors.append(_Anchor(number, SECTION, heading, (heading,), None))
        else:
            anchors[0] = _Anchor(1, SECTION, heading, (heading,), None)
    relations = tuple(sorted(set(_LINK.findall(text))))
    file_id = f"{NodeKind.FILE}:{path}:{path}"
    meta: dict[str, Any] = {}
    if found.aliases:
        meta["aliases"] = list(found.aliases)
    if found.tags:
        meta["tags"] = list(found.tags)
    if found.headings:
        meta["headings"] = sorted({markdown.heading_key(h) for _, h in found.headings})
    if found.blocks:
        meta["blocks"] = list(found.blocks)
    node = Node(
        id=file_id,
        kind=NodeKind.FILE,
        name=PurePosixPath(path).name,
        qualified_name=path,
        path=path,
        language=Language.MARKDOWN,
        start_line=1,
        end_line=max(len(lines), 1),
        meta=meta,
    )
    chunks = tuple(
        replace(chunk, node_key=None)
        for chunk in _chunks(
            path, lines, anchors, relations, search_lines=found.search_lines
        )
    )
    if found.tags:
        # WHY: ``query --where tags~план``: значение скалярное, теги через пробел, как слова.
        fields["tags"] = " ".join(found.tags)
    return FileExtract(
        path,
        Language.MARKDOWN,
        (node,),
        tuple(_refs(file_id, found)),
        (),
        (),
        chunks,
        fields=tuple(fields.items()),
    )


def _refs(source: str, found: markdown.Scan) -> Iterator[Ref]:
    """Ссылки заметки: вики-ссылки и пути; якорь в самой заметке — только если он битый."""
    own = {markdown.heading_key(h) for _, h in found.headings}
    own_blocks = set(found.blocks)
    for link in found.links:
        if not link.target:
            key = link.anchor.lower() if link.anchor.startswith("^") else None
            if key is not None and key[1:] in own_blocks:
                continue
            if key is None and markdown.heading_key(link.anchor) in own:
                continue
        name = f"{link.target}#{link.anchor}" if link.anchor else link.target
        context: Binding = {"wiki": link.wiki}
        if link.anchor:
            context["anchor"] = link.anchor
        if link.alt:
            context["alt"] = link.alt
        if link.embed:
            context["embed"] = True
        yield Ref(
            source,
            name or f"#{link.anchor}",
            EdgeKind.LINKS,
            link.line,
            link.col,
            context,
        )


def _relations(file_node: Node | None) -> tuple[str, ...]:
    if file_node is None:
        return ()
    uses = file_node.meta.get("uses", [])
    imports = {
        entry["from"]
        for entry in file_node.meta.get("imports", {}).values()
        if "from" in entry
    }
    return tuple(sorted({*uses, *imports}))


def _chunks(
    path: str,
    lines: Sequence[str],
    anchors: Iterable[_Anchor],
    relations: tuple[str, ...],
    *,
    search_lines: Sequence[str] | None = None,
) -> tuple[Chunk, ...]:
    ordered = sorted(anchors, key=lambda anchor: anchor.line)
    total = max(len(lines), 1)
    # Поля нормализуются по отдельности: склейка готовых полей равна нормализации склейки,
    # а готовые поля нужны ранжированию. Связи общие для файла и считаются один раз.
    search_path = normalize(path)
    search_relations = normalize(" ".join(relations))
    result: list[Chunk] = []
    for index, anchor in enumerate(ordered):
        start = max(anchor.line, 1)
        end = min(
            total, (ordered[index + 1].line - 1) if index + 1 < len(ordered) else total
        )
        if end < start:
            continue
        for chunk_start in range(start, end + 1, CHUNK_LINES):
            chunk_end = min(end, chunk_start + CHUNK_LINES - 1)
            content = "\n".join(lines[chunk_start - 1 : chunk_end])
            # WHY: скрытый комментарий виден в отрывке, но не ищется: поиск идёт по тексту без него.
            search_content = normalize(
                content
                if search_lines is None
                else "\n".join(search_lines[chunk_start - 1 : chunk_end])
            )
            search_text = " ".join(
                field
                for field in (
                    normalize(anchor.title),
                    search_path,
                    normalize(" ".join(anchor.symbols)),
                    search_relations,
                    search_content,
                )
                if field
            )
            result.append(
                Chunk(
                    kind=anchor.kind,
                    start_line=chunk_start,
                    end_line=chunk_end,
                    title=anchor.title,
                    symbols=anchor.symbols,
                    content=content,
                    search_text=search_text,
                    search_content=search_content,
                    search_relations=search_relations,
                    node_key=anchor.node_key,
                )
            )
    return tuple(result)
