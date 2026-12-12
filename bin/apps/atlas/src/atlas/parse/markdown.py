"""Разбор разметки Markdown, которую вносят хранилища заметок: вики-ссылки, теги, якоря.

Чистые функции без файловой системы. Из текста берутся ссылки между заметками, теги, псевдонимы
из шапки, заголовки и идентификаторы блоков. Скрытое не читается: код (блоки и отрезки в
обратных кавычках) и комментарии ``%%...%%`` не дают ни ссылок, ни тегов, а комментарии не
попадают и в поиск.
"""

import posixpath
import re
from dataclasses import dataclass
from urllib.parse import unquote

# Шапка без закрывающей ``---`` в первых ста строках шапкой не считается, как в ``text.frontmatter``.
_FRONTMATTER_LINES = 100
_HEADING = re.compile(r"^ {0,3}#{1,6}\s++(.+)")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_TICKS = re.compile(r"`+")
# ``[[Цель#Якорь|подпись]]`` и вставка ``![[Цель]]``; в таблице вертикальная черта экранируется.
_LINK = re.compile(
    r"(?<!\\)(!?)\[(?:\[([^\[\]]*+)\]\]|"
    r"[^\[\]]*+\]\(\s*+(?:<([^<>]++)>|((?:[^()\s]++|\([^()]*+\))++))"
    r"""(?:\s++(?:"[^"]*+"|'[^']*+'))?\s*+\))"""
)
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_TAG = re.compile(r"(?<![\w#&/\\])#([\w/-]+)")
_BLOCK_ID = re.compile(r"(?:^|\s)\^([A-Za-z0-9-]+)\s*$")
_HEADER_KEY = re.compile(r"^(\w[\w-]*)\s*:\s*(.*)")
_LIST_ITEM = re.compile(r"^\s*-\s+(.*)")
_ALIAS_KEYS = frozenset({"aliases", "alias"})
_TAG_KEYS = frozenset({"tags", "tag"})
_MAX_TAG_PARENTS = 64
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
    # Адреса для поиска, включая внешние ссылки, но без якорей.
    relations: tuple[str, ...]
    header_end: int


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
    return scan_lines(path, text.splitlines())


def scan_lines(path: str, lines: list[str]) -> Scan:
    """Разобрать строки, уже подготовленные для нарезки на записи поиска."""
    header_end = _header_end(lines)
    links: list[Link] = []
    relations: set[str] = set()
    tags: set[str] = set()
    headings: list[tuple[int, str]] = []
    blocks: list[str] = []
    search_lines: list[str] = []
    fence = ""
    in_comment = False
    for number, raw in enumerate(lines, start=1):
        if not in_comment and (marker := _FENCE.match(raw)):
            run = marker.group(1)
            if fence:
                # WHY: в примере может быть свой блок с тремя кавычками внутри четырёх.
                if run.startswith(fence) and not raw[marker.end() :].strip():
                    fence = ""
            elif run[0] == "~" or "`" not in raw[marker.end() :]:
                fence = run
        if fence or not raw:
            search_lines.append(raw)
            continue
        visible, searchable, in_comment = _strip_comments(raw, in_comment)
        search_lines.append(searchable)
        if (
            number > header_end
            and "#" in visible
            and (heading := _HEADING.match(visible))
        ):
            title = heading.group(1).rstrip()
            stem = title.rstrip("#")
            headings.append(
                (number, stem.rstrip() if stem.endswith((" ", "\t")) else title)
            )
        if (
            number > header_end
            and "^" in visible
            and (block := _BLOCK_ID.search(visible))
        ):
            blocks.append(block.group(1).lower())
        if "[" not in visible and "#" not in visible:
            continue
        plain = _mask_code(visible) if "`" in visible else visible
        if "[" in plain and "]" in plain:
            plain = _links(path, plain, number, links, relations)
        if number > header_end and "#" in plain:
            tags.update(_body_tags(plain))
    header = _header_lists(search_lines[1 : header_end - 1]) if header_end else {}
    tags.update(header.get("tags", ()))
    return Scan(
        tuple(links),
        tuple(sorted(_with_parents(tags))),
        tuple(dict.fromkeys(header.get("aliases", ()))),
        tuple(headings),
        tuple(dict.fromkeys(blocks)),
        tuple(search_lines),
        tuple(sorted(relations)),
        header_end,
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
    masked = _mask_code(line) if "`" in line else line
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


def _mask_code(line: str) -> str:
    """Заменить код пробелами, сохранив столбцы и непарные обратные кавычки."""
    # WHY: для каждой длины заранее знаем, есть ли пара дальше. Иначе на строке из
    # непарных серий разной длины поиск пары каждый раз перечитывает весь хвост.
    last = {m.end() - m.start(): m.start() for m in _TICKS.finditer(line)}
    parts: list[str] = []
    width = start = position = 0
    for match in _TICKS.finditer(line):
        size = match.end() - match.start()
        if not width and match.start() < last[size]:
            start, width = match.start(), size
        elif width == size:
            parts.append(line[position:start])
            parts.append(" " * (match.end() - start))
            position, width = match.end(), 0
    if not parts:
        return line
    parts.append(line[position:])
    return "".join(parts)


def _links(
    path: str, line: str, number: int, links: list[Link], relations: set[str]
) -> str:
    """Собрать ссылки по порядку и убрать их из текста перед поиском тегов."""

    def collect(match: re.Match[str]) -> str:
        embed = bool(match.group(1))
        col = match.start() + 1
        if match.group(2) is not None:
            link = _wikilink(match.group(2), embed=embed, line=number, col=col)
        else:
            raw = match.group(3) or match.group(4)
            if target := raw.partition("#")[0]:
                relations.add(target)
            link = _path_link(path, raw, embed=embed, line=number, col=col)
        if link is not None:
            links.append(link)
        return " "

    return _LINK.sub(collect, line)


def _wikilink(inner: str, *, embed: bool, line: int, col: int) -> Link | None:
    r"""``Цель#Якорь|подпись`` → ссылка; пустая цель без якоря ссылкой не считается.

    >>> _wikilink("Заметка#Раздел\\|подпись", embed=False, line=1, col=1)
    Link(target='Заметка', anchor='Раздел', wiki=True, embed=False, line=1, col=1, alt='')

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
    return Link(target, anchor, True, embed, line, col)


def _path_link(path: str, raw: str, *, embed: bool, line: int, col: int) -> Link | None:
    """Ссылка ``[текст](путь#якорь)``: внешние адреса и каталоги пропускаются.

    Returns:
        Ссылка с путём от корня проекта или ``None``.
    """
    if _SCHEME.match(raw) or raw.startswith("//"):
        return None
    # WHY: ``%23`` и ``%3F`` в имени файла не разделяют адрес на части.
    address, _, fragment = raw.partition("#")
    target = unquote(address.partition("?")[0])
    anchor = unquote(fragment).strip()
    if target.endswith("/") or posixpath.basename(target) in {".", ".."}:
        return None
    alt = ""
    if target:
        if target.startswith("/"):
            joined = posixpath.normpath(target.lstrip("/"))
        else:
            joined = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            rooted = posixpath.normpath(target)
            if not rooted.startswith("../") and rooted != joined:
                alt = rooted
        target = joined
        # WHY: ссылка без расширения ведёт в заметку: ``[x](Заметка)``.
        if "." not in posixpath.basename(target):
            target += ".md"
        if alt and "." not in posixpath.basename(alt):
            alt += ".md"
    elif not anchor:
        return None
    return Link(target, anchor, False, embed, line, col, alt)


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
        # WHY: для очень глубокого тега сумма длин всех префиксов растёт квадратично.
        # Полный тег остаётся в индексе независимо от глубины.
        offset = 0
        for _ in range(_MAX_TAG_PARENTS):
            slash = tag.find("/", offset)
            if slash < 0:
                break
            result.add(tag[:slash])
            offset = slash + 1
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
        value = header.group(2).rstrip()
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
