"""Диспетчер языковых правил и зависимостей разрешения."""

from typing import TYPE_CHECKING

from atlas.model import Language
from atlas.resolve.common import _UNRESOLVED, Resolution

if TYPE_CHECKING:
    from atlas.bindings import Binding
    from atlas.records import RefRow
    from atlas.resolve.ansible import AnsibleResolver
    from atlas.resolve.ecmascript import EcmaResolver
    from atlas.resolve.go import GoResolver
    from atlas.resolve.index import NodeIndex
    from atlas.resolve.markdown import MarkdownResolver
    from atlas.resolve.php import PhpResolver
    from atlas.resolve.python import PythonResolver


class Resolver:
    """Выбирает стратегию и собирает зависимости исходного файла."""

    def __init__(
        self,
        index: NodeIndex,
        php: PhpResolver,
        ecma: EcmaResolver,
        python: PythonResolver,
        go: GoResolver,
        ansible: AnsibleResolver,
        markdown: MarkdownResolver,
    ) -> None:
        self.index = index
        self._php = php
        self._ecma = ecma
        self._python = python
        self._go = go
        self._ansible = ansible
        self._markdown = markdown
        self._file_id: int | None = None
        self._recent: dict[tuple[str, str], tuple[Binding, Resolution]] = {}

    def resolve(self, ref: RefRow, language: str) -> Resolution:
        """Разрешить ссылку и запомнить прочитанные ключи снимка."""
        self.index.start(ref.file_id)
        if self._file_id != ref.file_id:
            # WHY: зависимости собираются по файлу. В другом файле тот же импорт
            # может вести в другой модуль и должен заново записать свои зависимости.
            self._recent.clear()
            self._file_id = ref.file_id
        if language == Language.ANSIBLE:
            # В Ansible результат переопределения зависит ещё и от узла-источника.
            return self._ansible.resolve(ref)
        if language == Language.MARKDOWN:
            return self._markdown.resolve(ref)
        key = ref.kind, ref.name
        previous = self._recent.get(key)
        if previous is not None and previous[0] == ref.context:
            return previous[1]
        result = self._resolve_code(ref, language)
        self._recent[key] = ref.context, result
        return result

    def _resolve_code(self, ref: RefRow, language: str) -> Resolution:
        if language == Language.PHP:
            return self._php.resolve(ref)
        if language == Language.PYTHON:
            self.index.track("modules:python")
            return self._python.resolve(ref)
        if language == Language.GO:
            self.index.track("modules:go")
            return self._go.resolve(ref)
        if language in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}:
            self.index.track("modules:ecmascript")
            return self._ecma.resolve(ref)
        return _UNRESOLVED
