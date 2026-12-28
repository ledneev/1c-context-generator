"""Immutable form values, safe progress and worker results. No dependency on Qt."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from .context_source import Library
from .discovery import Platform
from .errors import Problem
from .markdown import Release
from .progress import Progress, Pulse

PHASES = ("Выгрузка 1С", "Индексация", "Сборка Markdown")
STEPS = {
    "start": "Подготавливаем сборку",
    "preflight": "Проверяем файлы и свободное место",
    "workspace": "Подготавливаем рабочие папки",
    "copy_base": "Копируем и сверяем конфигурацию",
    "copy_extension": "Копируем и сверяем расширение",
    "create": "Создаём временную базу 1С",
    "load_base": "Загружаем конфигурацию",
    "dump_base": "Выгружаем конфигурацию",
    "load_extension": "Загружаем расширение",
    "dump_extension": "Выгружаем расширение",
    "verify_base": "Обрабатываем файлы конфигурации",
    "verify_extension": "Обрабатываем файлы расширения",
    "check_inputs": "Повторно сверяем исходные файлы",
    "manifest": "Проверяем манифест выгрузки",
    "check_base": "Проверяем исходный CF",
    "check_extension": "Проверяем исходный CFE",
    "index_prepare": "Подготавливаем индекс",
    "index_owners": "Определяем владельцев объектов",
    "index_coverage": "Проверяем полноту индекса",
    "index_modules": "Индексируем модули BSL",
    "index_mappings": "Сопоставляем объекты",
    "index_changes": "Сопоставляем изменения методов",
    "index_check": "Проверяем базу индекса",
    "seal_index": "Завершаем запись индекса",
    "read_index": "Проверяем сохранённый индекс",
    "recheck_index": "Повторно сверяем индекс",
    "context_modules": "Собираем список текстовых модулей",
    "context_graph": "Обходим связи выбранного кода",
    "context_render": "Проверяем бюджет и собираем контекст",
    "context_verify": "Сверяем выбранные модули",
    "context_publish": "Сохраняем CONTEXT.md",
    "markdown_prepare": "Подготавливаем папку результата",
    "markdown_addresses": "Рассчитываем адреса страниц",
    "markdown_modules": "Создаём страницы модулей",
    "markdown_changes": "Описываем изменения расширения",
    "markdown_cards": "Создаём карточки объектов",
    "markdown_directories": "Собираем указатели",
    "markdown_coverage": "Создаём отчёт о покрытии",
    "markdown_verify": "Проверяем ссылки",
    "markdown_reachability": "Проверяем доступность всех страниц",
    "markdown_publish": "Сверяем записанные страницы",
}

_HINTS = {
    "NO_CODE": "Нет доступного текста или границ метода. Проверьте другой метод или модуль.",
    "GRAPH_LIMIT": "Превышен предел чтения. Выберите более узкую область.",
    "SELECTION": "Укажите модуль и проверьте параметры. Вопрос может содержать до 2 000 знаков.",
    "BUDGET": "Код не помещается целиком. Выберите метод, сократите вопрос или увеличьте бюджет.",
    "FIELD": "Проверьте обязательные поля формы.",
    "WINDOWS": "Для новой выгрузки нужна локальная установка 1С на Windows.",
    "COPY": "Проверка рабочей копии не пройдена. Проверьте диск и повторите выгрузку.",
    "FORMAT": "Формат выгрузки не поддерживается. Проверьте версию Конфигуратора.",
    "XML": "Не удалось прочитать XML. Проверьте целостность выгрузки.",
    "XML_LIMIT": "Размер или глубина XML превышает допустимый предел.",
    "METADATA": "Не удалось обработать метаданные. Проверьте версию и состав выгрузки.",
    "INVENTORY": "Опись файлов не согласуется с выгрузкой. Проверьте её целостность.",
    "BSL_ENCODING": "Текст модуля не удалось прочитать как UTF-8. Проверьте выгрузку.",
    "INPUT_CHANGED": "Исходные файлы изменились. Укажите прежние файлы или создайте новую выгрузку.",
    "INPUT": "Проверьте тип, размер и доступность исходных файлов.",
    "PLATFORM": "Укажите установленный Конфигуратор 1С или выберите сохранённую выгрузку.",
    "PATH": "Проверьте локальные пути, их длину и разделение папок.",
    "DISK": "Недостаточно места. Освободите место на диске или выберите другую папку.",
    "CANCELLED": "Незавершённый результат не будет использован.",
    "MANIFEST": "Выгрузка не соответствует входам или повреждена. Проверьте выбор снимка.",
    "WORKSPACE": "Выберите пустую папку или рабочую папку программы.",
    "OWNER": "Изменились служебные папки. Проверьте рабочую папку.",
    "INTEGRITY": "Данные не прошли сверку. Проверьте индекс и заново откройте выгрузку.",
    "INDEX": "Индекс изменён или несовместим. Постройте индекс заново из этой выгрузки.",
    "SQLITE": "Ошибка чтения или записи индекса. Проверьте диск и повторите индексацию.",
    "OUTPUT": "Нужна отдельная пустая папка или папка выпусков программы.",
    "MARKDOWN": "Проверка страниц не пройдена. Проверьте папку результата и повторите сборку.",
    "IO": "Не удалось прочитать или записать файл. Проверьте доступ и место на диске.",
    "INTERNAL": "Непредвиденная ошибка. Проверьте параметры и повторите попытку.",
}
for _code in ("PROCESS", "DATABASE", "DUMP_RESULT", "LOG", "STALE", "TIMEOUT"):
    _HINTS[_code] = "Команда 1С не завершилась успешно. Проверьте локальный журнал запуска."


def duration(seconds: float) -> str:
    minutes, s = divmod(int(seconds), 60)
    hours, m = divmod(minutes, 60)
    return f"{hours:02}:{m:02}:{s:02}"


def size_text(size: int) -> str:
    for unit, name in ((1 << 30, "ГиБ"), (1 << 20, "МиБ"), (1 << 10, "КиБ")):
        if size >= unit:
            return f"{size / unit:.1f} {name}".replace(".", ",")
    return f"{size} Б"


@dataclass(frozen=True)
class Issue:
    field: str
    text: str
    code: str = "FIELD"


def safe_error(exc: Exception, field: str = "") -> Issue:
    code = (
        exc.code if isinstance(exc, Problem) else "IO" if isinstance(exc, OSError) else "INTERNAL"
    )
    if code not in _HINTS:
        code = "INTERNAL"
    return Issue(field, _HINTS[code], code)


@dataclass(frozen=True)
class Form:
    cf: str = ""
    cfe: str = ""
    work: str = ""
    output: str = ""
    platform: str = ""
    reuse: bool = False
    run: str = ""
    index: str = ""

    @property
    def first_phase(self) -> int:
        return 0 if not self.reuse else (2 if self.index else 1)

    def missing(self) -> Issue | None:
        if self.reuse and not self.work:
            return Issue("work", "Выберите рабочую папку с готовой выгрузкой.")
        if self.reuse and not self.run:
            return Issue("run", "Выберите сохранённую выгрузку.")
        if not self.cf:
            return Issue("cf", "Выберите файл основной конфигурации CF.")
        if not self.reuse and not self.platform:
            return Issue("platform", "Выберите установленную платформу 1С.")
        if not self.work:
            return Issue("work", "Укажите рабочую папку.")
        if not self.output:
            return Issue("output", "Укажите папку результата.")
        return None


@dataclass(frozen=True)
class RunChoice:
    id: str
    paired: bool
    caption: str


@dataclass(frozen=True)
class Preview:
    issue: Issue | None = None
    runs: tuple[RunChoice, ...] = ()
    indexes: tuple[str, ...] = ()
    platform: Platform | None = None
    free: int | None = None
    needed: int | None = None
    output_free: int | None = None


@dataclass(frozen=True)
class Event:
    phase: int
    since: float
    pulse: Pulse


@dataclass(frozen=True)
class Result:
    release: Release | None = None
    issue: Issue | None = None
    library: Library | None = None


class Build:
    """One writer. Poll progress in batches and deliver the result via the worker future."""

    def __init__(self, form: Form):
        self.form = form
        self.phase = form.first_phase
        self.since = 0.0
        self._lock = Lock()
        self._events: deque[Event] = deque(maxlen=64)
        self.progress = Progress(interval=0.25, observe=self._observe)
        self.run_id = form.run if form.reuse else ""
        self.index_id = form.index if form.reuse else ""
        self.logs: Path | None = None

    def begin(self, phase: int) -> None:
        self.progress.check()
        self.phase = phase
        self.since = self.progress.elapsed
        self.progress.update(step="start")

    def _observe(self, pulse: Pulse) -> None:
        with self._lock:
            self._events.append(Event(self.phase, self.since, pulse))

    def drain(self) -> list[Event]:
        with self._lock:
            events = list(self._events)
            self._events.clear()
            return events

    def run(self, action: Callable[["Build"], Release | Library]) -> Result:
        try:
            self.progress.check()
            value = action(self)
            return Result(library=value) if isinstance(value, Library) else Result(release=value)
        except Exception as exc:  # noqa: BLE001 - the worker must always return one safe result
            return Result(issue=safe_error(exc))
