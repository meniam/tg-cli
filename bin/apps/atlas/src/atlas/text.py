"""Нормализация текста для полнотекстового индекса и запросов.

Одна функция на обе стороны: запись поиска и запрос нормализуются одинаково, иначе
``ListSuppliersHandler`` в коде не найдётся по запросу «list suppliers».
"""

import re
import unicodedata

_CAMEL = re.compile(r"(?<=[a-zа-яё\d])(?=[A-ZА-ЯЁ])|(?<=[A-Z])(?=[A-Z][a-z])")
_NON_WORD = re.compile(r"[^\w]+|_+")
_SPACES = re.compile(r"\s+")
_LATIN_MARKS = re.compile(r"(?<=[a-z])[\u0300-\u036f]+")


_FRONTMATTER_LINES = 100


def frontmatter(text: str) -> dict[str, str]:
    r"""Скалярные поля YAML-шапки Markdown: строки ``ключ: значение`` между первыми ``---``.

    Шапка без закрывающей ``---`` в первых ста строках шапкой не считается.

    >>> frontmatter("---\nhost: stat\nchecked: 2026-11-24\n---\n# Хост")
    {'host': 'stat', 'checked': '2026-11-24'}
    >>> frontmatter("# Хост\nhost: stat")
    {}

    Returns:
        Поля шапки со значениями строками; пустое значение и вложенные ключи пропущены.
    """
    lines = text.splitlines()[: _FRONTMATTER_LINES + 1]
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        key, separator, value = line.partition(":")
        value = value.strip().strip("\"'")
        if separator and key.isidentifier() and value:
            fields[key] = value
    return {}


def normalize(value: str) -> str:
    """Разбить camelCase, привести к нижнему регистру, снять диакритику с латиницы.

    >>> normalize("ListSuppliersHandler::handle")
    'list suppliers handler handle'
    >>> normalize("Ёлка HTTPClient Café")
    'ёлка http client cafe'

    Returns:
        Нормализованная строка для поиска.

    """
    value = _CAMEL.sub(" ", value).lower()
    if not value.isascii():
        # WHY: быстрый путь для ASCII (почти весь код): разложение Unicode на каждый
        # символ было половиной времени поиска. Диакритика снимается только после
        # латинской буквы: «й» и «ё» остаются собой.
        value = unicodedata.normalize(
            "NFC", _LATIN_MARKS.sub("", unicodedata.normalize("NFD", value))
        )
    value = _NON_WORD.sub(" ", value)
    return _SPACES.sub(" ", value).strip()
