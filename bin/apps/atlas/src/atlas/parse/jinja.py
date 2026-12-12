"""Имена переменных в выражениях Jinja: что шаблон или задача читает.

Разбор лёгкий и намеренно неточный в сторону пропуска: имя берётся из выражения, если оно
не после точки, не фильтр, не тест, не вызов функции и не локальное имя цикла. Лишнее имя
не вредит, потому что разрешатель проверяет его по определениям переменных проекта.
"""

import re
from typing import Final

_SEGMENT: Final = re.compile(r"\{\{(.*?)\}\}|\{%[-+]?(.*?)[-+]?%\}", re.DOTALL)
_STRING: Final = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"")
_FILTER: Final = re.compile(r"\|\s*[A-Za-z_]\w*")
_TEST: Final = re.compile(r"\bis\s+(?:not\s+)?[A-Za-z_]\w*(?:\s*\([^()]*\))?")
_IDENT: Final = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\b(?!\s*\()")
_FOR: Final = re.compile(r"^\s*for\s+(.+?)\s+in\s+(.+)$", re.DOTALL)
_SET: Final = re.compile(r"^\s*set\s+([\w\s,]+?)\s*=\s*(.+)$", re.DOTALL)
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
    segments: list[tuple[str, int, bool]] = []
    if expression:
        segments.append((text, 0, False))
    else:
        for match in _SEGMENT.finditer(text):
            line = text.count("\n", 0, match.start())
            body = match.group(1)
            if body is not None:
                segments.append((body, line, False))
            else:
                segments.append((match.group(2), line, True))
    local: set[str] = set()
    for body, _, statement in segments:
        if statement:
            local.update(_bound(body))
    found: dict[str, int] = {}
    for body, line, statement in segments:
        for name in _names(_expression(body) if statement else body):
            if name not in _SKIP and name not in local:
                found.setdefault(name, line)
    return list(found.items())


def _bound(statement: str) -> set[str]:
    """Имена, которые оператор шаблона объявляет сам: цель `for` и левая часть `set`."""
    matched = _FOR.match(statement) or _SET.match(statement)
    if matched is None:
        return set()
    return {part.strip() for part in matched.group(1).split(",") if part.strip()}


def _expression(statement: str) -> str:
    """Часть оператора, которая читает значения: условие `if` или правая часть `for`, `set`."""
    for pattern in (_FOR, _SET):
        matched = pattern.match(statement)
        if matched is not None:
            return matched.group(2)
    if _STATEMENT.match(statement):
        return _STATEMENT.sub("", statement, count=1)
    return ""


def _names(expression: str) -> list[str]:
    cleaned = _TEST.sub(" ", _FILTER.sub("|", _STRING.sub('""', expression)))
    return _IDENT.findall(cleaned)
