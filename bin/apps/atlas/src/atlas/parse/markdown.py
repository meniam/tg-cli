"""Разбор разметки Markdown, которую вносят хранилища заметок: вики-ссылки, теги, якоря.

Чистые функции без файловой системы. Из текста берутся ссылки между заметками, теги, псевдонимы
из шапки, заголовки и идентификаторы блоков. Скрытое не читается: код (блоки и отрезки в
обратных кавычках) и комментарии ``%%...%%`` не дают ни ссылок, ни тегов, а комментарии не
попадают и в поиск.
"""

import posixpath
import re
from dataclasses import dataclass, replace
from urllib.parse import unquote

# Шапка без закрывающей ``---`` в первых ста строках шапкой не считается, как в ``text.frontmatter``.
_FRONTMATTER_LINES = 100
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1")
# ``[[Цель#Якорь|подпись]]`` и вставка ``![[Цель]]``; в таблице вертикальная черта экранируется.
_WIKILINK = re.compile(r"(!?)\[\[([^\[\]]*?)\]\]")
_PATH_LINK = re.compile(
    r"(!?)\[[^\]]*\]\(\s*(?:<([^>]+)>|([^)\s]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_TAG = re.compile(r"(?<![\w#&/\\])#([\w/-]+)")
_BLOCK_ID = re.compile(r"(?:^|\s)\^([A-Za-z0-9-]+)\s*$")
_HEADER_KEY = re.compile(r"^(\w[\w-]*)\s*:\s*(.*?)\s*$")
_LIST_ITEM = re.compile(r"^\s*-\s+(.*?)\s*$")
_ALIAS_KEYS = frozenset({"aliases", "alias"})
_TAG_KEYS = frozenset({"tags", "tag"})
_HEADING_NOISE = re.compile(r"[#^|:\[\]*_`~-]")
_BLANKS = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Link:
    """Ссылка из заметки на заметку или файл.

    ``wiki`` — имя ищется по всему хранилищу; иначе ``target`` уже путь от корня проекта.
    ``anchor`` — заголовок или блок (``^id``) в цели, пусто без него. Пустая ``target`` —
    якорь в той же заметке. ``alt`` — тот же путь, прочитанный от корня проекта: автор
    пишет ``[x](00_Main/Rules/A.md)`` и из вложенной папки; пусто, если совпадает с ``target``.
    """

    target: str
    anchor: str
    wiki: bool
    embed: bool
    line: int
    col: int
    alt: str = ""


@dataclass(frozen=True, slots=True)
class Scan:
    """Всё, что разбор нашёл в одном файле."""

    links: tuple[Link, ...]
    tags: tuple[str, ...]
    aliases: tuple[str, ...]
    # Заголовки с номером строки; заголовок внутри кода, комментария или шапки не считается.
    headings: tuple[tuple[int, str], ...]
    blocks: tuple[str, ...]
    # Строки для поиска: тот же счёт строк, комментарии ``%%...%%`` вычеркнуты.
    search_lines: tuple[str, ...]


def heading_key(text: str) -> str:
    """Заголовок в виде, по которому якорь находит раздел: без разметки и регистра.

    >>> heading_key("  Что  *делать* #1 ")
    'что делать 1'
    >>> heading_key("Object-centric model") == heading_key("object-centric-model")
    True

    Returns:
        Заголовок строчными буквами, знаки разметки заменены пробелом, пробелы сжаты.
    """
    return _BLANKS.sub(" ", _HEADING_NOISE.sub(" ", text.lower())).strip()


def scan(path: str, text: str) -> Scan:
    """Разобрать файл Markdown.

    Returns:
        Ссылки, теги, псевдонимы, заголовки, блоки и строки для поиска.
    """
    lines = text.splitlines()
    header_end = _header_end(lines)
    links: list[Link] = []
    tags: set[str] = set()
    headings: list[tuple[int, str]] = []
    blocks: list[str] = []
    search_lines: list[str] = []
    in_fence = False
    in_comment = False
    for number, raw in enumerate(lines, start=1):
        if _FENCE.match(raw) and not in_comment:
            in_fence = not in_fence
            search_lines.append(raw)
            continue
        if in_fence:
            search_lines.append(raw)
            continue
        visible, searchable, in_comment = _strip_comments(raw, in_comment)
        search_lines.append(searchable)
        in_header = number <= header_end
        code_free = _CODE_SPAN.sub(lambda m: " " * len(m.group(0)), visible)
        found, rest = _links(path, code_free, number)
        links.extend(found)
        if in_header:
            continue
        if (heading := _HEADING.match(visible)) is not None:
            headings.append((number, heading.group(2).strip()))
        if (block := _BLOCK_ID.search(visible)) is not None:
            blocks.append(block.group(1).lower())
        tags.update(_body_tags(rest))
    header = _header_lists(lines[1 : header_end - 1]) if header_end else {}
    tags.update(header.get("tags", ()))
    return Scan(
        tuple(links),
        tuple(sorted(_with_parents(tags))),
        tuple(dict.fromkeys(header.get("aliases", ()))),
        tuple(headings),
        tuple(dict.fromkeys(blocks)),
        tuple(search_lines),
    )


def _header_end(lines: list[str]) -> int:
    """Номер строки закрывающей ``---`` шапки; 0, если шапки нет."""
    if not lines or lines[0].strip() != "---":
        return 0
    for number, line in enumerate(lines[1 : _FRONTMATTER_LINES + 1], start=2):
        if line.strip() == "---":
            return number
    return 0


def _strip_comments(line: str, in_comment: bool) -> tuple[str, str, bool]:
    """Убрать ``%%...%%`` из строки; комментарий может тянуться на несколько строк.

    Returns:
        Строка с пробелами на месте комментария (столбцы сохранены), она же без комментария
        для поиска и признак «строка закончилась внутри комментария».
    """
    if "%%" not in line and not in_comment:
        return line, line, False
    # WHY: `%%` в отрезке кода (`` `%%` ``) обычный текст; без маски одиночный маркер спрятал
    # бы от разбора и поиска весь остаток документа.
    masked = _CODE_SPAN.sub(lambda m: "\0" * len(m.group(0)), line)
    visible: list[str] = []
    searchable: list[str] = []
    position = 0
    for index, piece in enumerate(masked.split("%%")):
        if index > 0:
            in_comment = not in_comment
            visible.append("  ")
            position += 2
        part = line[position : position + len(piece)]
        position += len(piece)
        if in_comment:
            visible.append(" " * len(part))
        else:
            visible.append(part)
            searchable.append(part)
    return "".join(visible), " ".join(searchable), in_comment


def _links(path: str, line: str, number: int) -> tuple[list[Link], str]:
    """Ссылки строки и сама строка без них: теги ищутся только в обычном тексте.

    Returns:
        Найденные ссылки и строка, где ссылки заменены пробелами.
    """
    found: list[Link] = []
    blank = list(line)

    def wipe(match: re.Match[str]) -> None:
        blank[match.start() : match.end()] = " " * (match.end() - match.start())

    for match in _WIKILINK.finditer(line):
        wipe(match)
        link = _wikilink(match.group(2), embed=bool(match.group(1)))
        if link is not None:
            found.append(_at(link, number, match.start() + 1))
    for match in _PATH_LINK.finditer(line):
        wipe(match)
        link = _path_link(
            path, match.group(2) or match.group(3), embed=bool(match.group(1))
        )
        if link is not None:
            found.append(_at(link, number, match.start() + 1))
    return found, "".join(blank)


def _at(link: Link, line: int, col: int) -> Link:
    return replace(link, line=line, col=col)


def _wikilink(inner: str, *, embed: bool) -> Link | None:
    r"""``Цель#Якорь|подпись`` → ссылка; пустая цель без якоря ссылкой не считается.

    >>> _wikilink("Заметка#Раздел\\|подпись", embed=False)
    Link(target='Заметка', anchor='Раздел', wiki=True, embed=False, line=0, col=0)

    Returns:
        Ссылка или ``None``.
    """
    inner = inner.partition("|")[0].removesuffix("\\")
    target, _, anchor = inner.partition("#")
    target = target.strip()
    # WHY: ``[[Заметка#Раздел#Подраздел]]`` ведёт в подраздел: ищется последний сегмент.
    anchor = anchor.strip()
    if not anchor.startswith("^"):
        anchor = anchor.rpartition("#")[2].strip()
    if not target and not anchor:
        return None
    return Link(target, anchor, True, embed, 0, 0)


def _path_link(path: str, raw: str, *, embed: bool) -> Link | None:
    """Ссылка ``[текст](путь#якорь)``: внешние адреса и каталоги пропускаются.

    Returns:
        Ссылка с путём от корня проекта или ``None``.
    """
    if _SCHEME.match(raw) or raw.startswith("//"):
        return None
    target, _, anchor = unquote(raw).partition("#")
    if target.endswith("/"):
        return None
    alt = ""
    if target:
        if target.startswith("/"):
            joined = posixpath.normpath(target.lstrip("/"))
        else:
            joined = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            rooted = posixpath.normpath(target)
            if not rooted.startswith(".") and rooted != joined:
                alt = rooted
        target = joined
        # WHY: ссылка без расширения ведёт в заметку: ``[x](Заметка)``.
        if "." not in posixpath.basename(target):
            target += ".md"
        if alt and "." not in posixpath.basename(alt):
            alt += ".md"
    elif not anchor:
        return None
    return Link(target, anchor.strip(), False, embed, 0, 0, alt)


def _body_tags(text: str) -> set[str]:
    r"""Теги ``#тег`` и ``#раздел/тег`` из обычного текста.

    >>> sorted(_body_tags("см #idea и #p/q/, но не #123 и не a#b"))
    ['idea', 'p/q']

    Returns:
        Теги без решётки; число и пустой тег тегом не считаются.
    """
    result = set()
    for match in _TAG.finditer(text):
        tag = match.group(1).strip("/")
        if tag and not tag.isdigit() and tag.strip("-_"):
            result.add(tag)
    return result


def _with_parents(tags: set[str]) -> set[str]:
    """Вложенный тег ``a/b`` включает ``a``: поиск по ``a`` находит и ``a/b``."""
    result = set(tags)
    for tag in tags:
        parts = tag.split("/")
        result.update("/".join(parts[:size]) for size in range(1, len(parts)))
    return result


def _header_lists(block: list[str]) -> dict[str, list[str]]:
    """Списки ``aliases`` и ``tags`` из шапки: ``[a, b]``, ``a, b`` и построчное ``- a``.

    Returns:
        ``aliases`` и ``tags``; ключа нет, если в шапке его нет или он пуст.
    """
    result: dict[str, list[str]] = {}
    index = 0
    while index < len(block):
        header = _HEADER_KEY.match(block[index])
        index += 1
        if header is None or header.group(1).lower() not in _ALIAS_KEYS | _TAG_KEYS:
            continue
        key = "aliases" if header.group(1).lower() in _ALIAS_KEYS else "tags"
        value = header.group(2)
        if value:
            items = value.strip("[]").split(",")
        else:
            items = []
            while index < len(block) and (entry := _LIST_ITEM.match(block[index])):
                items.append(entry.group(1))
                index += 1
        for item in items:
            clean = item.strip().strip("\"'").strip()
            if key == "tags":
                for word in clean.replace(",", " ").split():
                    tag = word.lstrip("#").strip("/")
                    if tag and not tag.isdigit():
                        result.setdefault(key, []).append(tag)
            elif clean:
                result.setdefault(key, []).append(clean)
    return result
