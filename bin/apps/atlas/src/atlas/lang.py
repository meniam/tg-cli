"""Русский язык в запросе к коду, написанному по-английски.

Всё здесь работает только над словами запроса: индекс не меняется и не дорожает.
Основа слова ищется в индексе по префиксу, поэтому «проксирует» → «прокс» находит и
«прокси», и «проксирования». Словарь терминов разработки добавляет английские варианты
(«вход» → login), транслитерация — имена собственные («Браина» → brain).
"""

import re

_CYRILLIC = re.compile(r"[а-яё]")
_MIN_STEM = 4

# Заимствованные глаголы на -ировать: основа без «ир», чтобы «проксирует» совпал с «прокси»,
# «кэшируется» — с «кэш», «логировать» — с «лог».
_BORROWED_VERB = re.compile(
    r"(?:ир|из)(?:овать|ованн\w*|овани\w*|ует|уют|уя|овал\w*|уем\w*)$"
)
_ENDINGS = tuple(
    sorted(
        {
            # существительные с суффиксами действия и качества
            "ением",
            "ениям",
            "ениях",
            "ение",
            "ения",
            "ению",
            "ений",
            "анием",
            "ание",
            "ания",
            "анию",
            "аний",
            "остью",
            "ость",
            "ости",
            "остей",
            # прилагательные и причастия
            "ейший",
            "ейшая",
            "ейшее",
            "ающий",
            "яющий",
            "ующий",
            "ающая",
            "ующая",
            "ого",
            "его",
            "ому",
            "ему",
            "ыми",
            "ими",
            "ый",
            "ий",
            "ой",
            "ая",
            "яя",
            "ое",
            "ее",
            "ую",
            "юю",
            "ых",
            "их",
            # падежи существительных
            "ами",
            "ями",
            "ом",
            "ем",
            "ам",
            "ям",
            "ах",
            "ях",
            "ов",
            "ев",
            "ей",
            "ия",
            "ие",
            "ии",
            "ию",
            "ье",
            "ья",
            "ьи",
            "ью",
            # глаголы
            "ить",
            "ать",
            "ять",
            "еть",
            "ует",
            "уют",
            "ет",
            "ют",
            "ит",
            "ят",
            "ешь",
            "ишь",
            "ал",
            "ил",
            "ла",
            "ли",
            "ло",
            # одиночные окончания
            "а",
            "я",
            "о",
            "е",
            "ы",
            "и",
            "у",
            "ю",
            "ь",
            "й",
        },
        key=len,
        reverse=True,
    )
)

# Основа русского слова → английские слова из кода. Ключ сравнивается с началом основы:
# «администратора» → «администратор» → admin. Порядок значим: длинные ключи раньше.
_GLOSSARY_PAIRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("администратор", ("admin", "administrator")),
    ("админк", ("admin",)),
    ("админ", ("admin",)),
    ("аватар", ("avatar",)),
    ("авторизац", ("auth", "authorization")),
    ("аутентиф", ("auth", "authentication")),
    ("вход", ("login", "signin", "sign")),
    ("выход", ("logout", "signout")),
    ("логин", ("login",)),
    ("пароль", ("password",)),
    ("регистрац", ("register", "signup")),
    ("пользовател", ("user",)),
    ("отключ", ("deactivate", "disable")),
    ("деактив", ("deactivate",)),
    ("включ", ("activate", "enable")),
    ("актив", ("activate", "active")),
    ("удал", ("delete", "remove")),
    ("созда", ("create",)),
    ("обнов", ("update",)),
    ("измен", ("update", "change", "edit")),
    ("провер", ("check", "verify", "validate", "guard")),
    ("доступ", ("access",)),
    ("правил", ("rule",)),
    ("прав", ("permission", "access", "grant")),
    ("рол", ("role",)),
    ("ошиб", ("error", "problem", "exception")),
    ("исключен", ("exception",)),
    ("ответ", ("response",)),
    ("запрос", ("request", "query")),
    ("список", ("list",)),
    ("списк", ("list",)),
    ("постранич", ("page", "paged", "pagination", "pager")),
    ("страниц", ("page", "pagination")),
    ("фильтр", ("filter",)),
    ("сортир", ("sort",)),
    ("поиск", ("search", "find")),
    ("заказ", ("order",)),
    ("товар", ("product",)),
    ("склад", ("warehouse", "stock")),
    ("остат", ("stock",)),
    ("цен", ("price",)),
    ("оплат", ("payment", "pay")),
    ("платеж", ("payment",)),
    ("доставк", ("delivery", "shipping")),
    ("очеред", ("queue", "messenger")),
    ("сообщен", ("message",)),
    ("событ", ("event",)),
    ("слушател", ("listener",)),
    ("обработчик", ("handler",)),
    ("обработк", ("handle", "handler", "process")),
    ("обработ", ("handle", "process")),
    ("команд", ("command",)),
    ("консол", ("console",)),
    ("настройк", ("config", "configuration", "settings")),
    ("конфиг", ("config", "configuration")),
    ("огранич", ("limit", "limiter")),
    ("частот", ("rate",)),
    ("лимит", ("limit", "rate")),
    ("кэш", ("cache",)),
    ("кеш", ("cache",)),
    ("журнал", ("log",)),
    ("лог", ("log", "logger")),
    ("токен", ("token",)),
    ("сесси", ("session",)),
    ("прокс", ("proxy",)),
    ("маршрут", ("route", "routing")),
    ("ссылк", ("link", "url")),
    ("шаблон", ("template",)),
    ("провайдер", ("provider",)),
    ("процессор", ("processor",)),
    ("хранилищ", ("storage", "repository")),
    ("базов", ("base",)),
    ("баз", ("database", "db")),
    ("репозитор", ("repository",)),
    ("сущност", ("entity",)),
    ("миграц", ("migration",)),
    ("импорт", ("import",)),
    ("экспорт", ("export",)),
    ("выгрузк", ("export",)),
    ("загрузк", ("upload", "import", "load")),
    ("файл", ("file",)),
    ("картинк", ("image",)),
    ("изображен", ("image",)),
    ("уведомлен", ("notification",)),
    ("письм", ("mail", "email")),
    ("почт", ("mail", "email")),
    ("отправ", ("send",)),
    ("расписан", ("schedule", "cron")),
    ("задач", ("task", "job")),
    ("отчет", ("report",)),
    ("отчёт", ("report",)),
    ("статистик", ("stat", "statistics")),
    ("аналитик", ("analytics",)),
    ("валют", ("currency",)),
    ("налог", ("tax", "vat")),
    ("счет", ("invoice", "account")),
    ("счёт", ("invoice", "account")),
    ("возврат", ("return", "refund")),
    ("отмен", ("cancel",)),
    ("статус", ("status",)),
    ("ключ", ("key",)),
    ("домен", ("domain",)),
    ("безопасн", ("security",)),
    ("текущ", ("current",)),
    ("формир", ("build", "create", "factory")),
    ("форм", ("form",)),
    ("таблиц", ("table",)),
    ("кнопк", ("button",)),
    ("тест", ("test",)),
    ("операц", ("operation",)),
)

_TRANSLIT = str.maketrans(
    {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "e",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "y",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "kh",
        "ц": "ts",
        "ч": "ch",
        "ш": "sh",
        "щ": "sch",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "yu",
        "я": "ya",
    }
)


def is_cyrillic(word: str) -> bool:
    """В слове есть кириллица."""
    return _CYRILLIC.search(word) is not None


def stem(word: str) -> str:
    """Лёгкая основа русского слова: без возвратной частицы и окончания.

    Основа не короче четырёх букв: короткие слова («вход», «цена») не режутся, иначе
    префикс совпадёт со слишком многим.

    >>> stem("проксирует"), stem("администратора"), stem("отключение"), stem("вход")
    ('прокс', 'администратор', 'отключ', 'вход')

    Returns:
        Основа русского слова.

    """
    if not is_cyrillic(word) or len(word) <= _MIN_STEM:
        return word
    base = word
    for particle in ("ся", "сь"):
        if base.endswith(particle) and len(base) - 2 >= _MIN_STEM:
            base = base[:-2]
            break
    borrowed = _BORROWED_VERB.search(base)
    if borrowed is not None and borrowed.start() >= 3:
        return base[: borrowed.start()]
    for ending in _ENDINGS:
        if base.endswith(ending) and len(base) - len(ending) >= _MIN_STEM:
            return base[: -len(ending)]
    return base


def spellings(base: str) -> list[str]:
    """Варианты написания для индекса, в котором различаются «е» и «ё»."""
    if len(base) > 40 or ("е" not in base and "ё" not in base):
        return []
    folded = base.replace("ё", "е")
    forms = [folded]
    # WHY: у коротких слов «ёлки» и «ёлка» основа короче порога префикса.
    # Добавляем целую форму, чтобы не расширять поиск до любого слова на «ёлк».
    if len(folded) == _MIN_STEM and folded.endswith("ки"):
        forms.append(folded[:-1] + "а")
    # Меняем одну букву за раз, чтобы число вариантов росло линейно.
    variants = [form for form in forms if form != base]
    for form in forms:
        for i, char in enumerate(form):
            if char == "е":
                variant = form[:i] + "ё" + form[i + 1 :]
                if variant != base:
                    variants.append(variant)
    return variants


def english(word: str, stem_value: str) -> tuple[str, ...]:
    """Английские слова из кода для русского слова; пусто, если термина нет.

    Сначала сверяется само слово, затем основа: основа «формируется» — «форм», и по ней
    одной не отличить формирование от формы.

    Returns:
        Английские варианты термина для расширения запроса.

    """
    for candidate in (word, stem_value):
        for key, words in _GLOSSARY_PAIRS:
            if candidate.startswith(key):
                return words
    return ()


def translit(word: str) -> str:
    """Латиница для имени собственного: «браин» → «brain»."""
    return word.translate(_TRANSLIT)
