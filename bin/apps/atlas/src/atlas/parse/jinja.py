"""Имена переменных в выражениях Jinja: что шаблон или задача читает.

Разбор лёгкий и намеренно неточный в сторону пропуска: имя берётся из выражения, если оно
не после точки, не фильтр, не тест, не вызов функции и не локальное имя цикла. Лишнее имя
не вредит, потому что разрешатель проверяет его по определениям переменных проекта.
"""

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterator

_OPEN: Final = re.compile(r"\{[{%#]")
_END_RAW: Final = re.compile(r"\{%[-+]?\s*endraw\s*[-+]?%\}")
_END: Final = re.compile(r"['\"]|\}\}|%\}")
# WHY: незакрытая строка занимает остаток выражения. Иначе поиск заново
# обходит этот хвост от каждой экранированной кавычки в условии when.
_STRING: Final = re.compile(r"""'(?:\\.|[^'\\])*+'?|"(?:\\.|[^"\\])*+"?""", re.DOTALL)
_FILTER: Final = re.compile(r"\|\s*[A-Za-z_]\w*")
_TEST: Final = re.compile(r"\bis\s+(?:not\s+)?[A-Za-z_]\w*")
_IDENT: Final = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\b(?!\s*\()")
_SIMPLE: Final = re.compile(r" *([A-Za-z_]\w*) *")
_TARGET: Final = r"(\w+(?:\s*,\s*\w+)*)"
_FOR: Final = re.compile(r"\s*for\s+" + _TARGET + r"\s+in\s+")
_SET: Final = re.compile(r"\s*set\s+" + _TARGET + r"\s*=")
_STATEMENT: Final = re.compile(
    r"^\s*(if|elif|for|set|macro|call|with|include|import|from)\b"
)

# Ключевые слова Jinja и имена, которые Ansible подставляет сам: переменной проекта они
# не бывают, а в шаблонах встречаются в каждой строке.
_SKIP: Final = frozenset(
    {
        "and", "or", "not", "in", "is", "if", "else", "elif", "for", "endfor", "endif",
        "set", "endset", "true", "false", "none", "True", "False", "None", "defined",
        "undefined", "item", "loop", "lookup", "omit", "inventory_hostname",
        "inventory_hostname_short", "hostvars", "groups", "group_names", "playbook_dir",
        "role_path", "role_name", "ansible_facts", "ansible_check_mode", "ansible_loop",
        "ansible_loop_var", "ansible_play_hosts", "ansible_play_batch", "vars",
        "environment", "range", "dict", "namespace", "caller", "varargs", "kwargs",
        "ansible_managed", "ansible_version", "ansible_run_tags", "ansible_diff_mode",
        "with", "context", "ignore", "missing", "from", "import", "as", "macro",
        "endmacro", "call", "endcall", "block", "endblock", "include", "raw", "endraw",
    }
)  # fmt: skip


def uses(text: str, *, expression: bool = False) -> list[tuple[str, int]]:
    """Имена переменных, прочитанные в тексте, с номером строки внутри текста с нуля.

    ``expression`` — весь текст выражение (`when:`), а не шаблон с вставками `{{ }}`.

    >>> uses("{{ web_port | default(80) }} {% if web_enabled %}x{% endif %}")
    [('web_port', 0), ('web_enabled', 0)]
    >>> uses("web_enabled | bool and item.x is defined", expression=True)
    [('web_enabled', 0)]

    Returns:
        Пары «имя, строка» в порядке появления, без повторов имени.
    """
    if not expression and "{" not in text:
        return []
    found: dict[str, int] = {}
    local: set[str] = set()
    loops: list[set[str]] = []
    segments = ((text, 0, False),) if expression else _segments(text)
    for segment, start, statement in segments:
        body, line = segment, start
        binding = None
        if statement:
            if body.strip() == "endfor" and loops:
                local.difference_update(loops.pop())
                continue
            binding = _FOR.match(body) or _SET.match(body)
            prefix = binding or _STATEMENT.match(body)
            if prefix is None:
                continue
            line += body.count("\n", 0, prefix.end())
            body = body[prefix.end() :]
        for name, offset in _names(body):
            if name not in _SKIP and name not in local:
                found.setdefault(name, line + offset)
        # WHY: правая часть set и источник for читают имена из внешней области.
        if binding:
            if binding.re is _FOR:
                loops.append(set())
            for part in binding[1].split(","):
                name = part.strip()
                if name not in local:
                    local.add(name)
                    if loops:
                        loops[-1].add(name)
    return list(found.items())


def _closing(text: str, cursor: int, closing: str) -> int:
    """Найти конец вставки, пропуская разделители внутри строк."""
    while token := _END.search(text, cursor):
        if token[0] == closing:
            return token.start()
        if token[0] in {"'", '"'}:
            quoted = _STRING.match(text, token.start())
            if quoted is None:
                return -1
            cursor = quoted.end()
        else:
            cursor = token.end()
    return -1


def _segments(text: str) -> Iterator[tuple[str, int, bool]]:
    """Вставки шаблона без комментариев и блоков raw."""
    pos = line = 0
    while opening := _OPEN.search(text, pos):
        start = opening.end()
        if opening[0] == "{#":
            end = text.find("#}", start)
            if end < 0:
                return
            end += 2
        else:
            statement = opening[0] == "{%"
            close = _closing(text, start, "%}" if statement else "}}")
            if close < 0:
                return
            end = close + 2
            body = text[start:close]
            if statement:
                body = body.strip("-+")
            if statement and body.strip() == "raw":
                raw = _END_RAW.search(text, end)
                if raw is None:
                    return
                end = raw.end()
            else:
                yield body, line + text.count("\n", pos, start), statement
        # WHY: пересчёт от начала шаблона для каждой вставки квадратичен.
        line += text.count("\n", pos, end)
        pos = end


def _mask(match: re.Match[str]) -> str:
    # WHY: разделитель отличает фильтр с аргументом от вызова функции.
    return "|" + "\n" * match[0].count("\n")


def _names(expression: str) -> Iterator[tuple[str, int]]:
    if simple := _SIMPLE.fullmatch(expression):
        yield simple[1], 0
        return
    cleaned = _TEST.sub(_mask, _FILTER.sub(_mask, _STRING.sub(_mask, expression)))
    pos = line = 0
    for match in _IDENT.finditer(cleaned):
        line += cleaned.count("\n", pos, match.start())
        pos = match.end()
        yield match[1], line
