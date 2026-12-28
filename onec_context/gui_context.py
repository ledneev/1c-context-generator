"""Selection, diagram and plain-text preview. The shared worker owns every disk operation."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from html import escape
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QResizeEvent, QTextCursor
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QBoxLayout,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import context
from .context_pack import MAX_TASK, MAX_TOKENS, Selection
from .context_source import Choice as Entry
from .context_source import Library
from .errors import Problem
from .gui_graph import Diagram
from .gui_model import STEPS, duration, safe_error, size_text
from .gui_style import Choice, button, card, glyph, icon, label, restyle
from .markdown import Release
from .progress import Progress

Answer = tuple[Entry, ...] | context.Preview | Release


class Picker(Choice):
    """Match typed substrings, but use an exact item ID, never arbitrary text."""

    changed = Signal()

    def __init__(self, title: str):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(Choice.InsertPolicy.NoInsert)
        self.setAccessibleName(title)
        entry, completer = self.lineEdit(), self.completer()
        assert entry and completer
        self.entry = entry
        entry.setAccessibleName(title)
        entry.setPlaceholderText("Поиск по части названия")
        self.setMaxVisibleItems(12)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.editTextChanged.connect(self._edited)
        self._keys: dict[str, int] = {}

    def reset_options(self, choices: tuple[Entry, ...], default: int = -1) -> None:
        with QSignalBlocker(self):
            self.clear()
            self._keys = {}
            for entry in choices:
                name = entry.title
                if name in self._keys:
                    name += f"  ·  #{entry.id}"
                self._keys[name] = entry.id
            self.addItems(list(self._keys))
            self.setCurrentIndex(default)
            self.entry.setCursorPosition(0)
        self._edited()

    def _edited(self) -> None:
        self.setToolTip("<qt>" + escape(self.currentText()) + "</qt>")
        self.changed.emit()

    def selected(self) -> int | None:
        return self._keys.get(self.currentText())


class Builder(QWidget):
    leave = Signal()

    def __init__(
        self,
        library: Library,
        output: Path,
        pool: ThreadPoolExecutor,
        reveal: Callable[[Release, str], None],
        demo: bool,
    ):
        super().__init__()
        self.library, self.output, self.pool, self.reveal, self.demo = (
            library,
            output,
            pool,
            reveal,
            demo,
        )
        self.progress = Progress()
        self.future: Future[Answer] | None = None
        self.job = ""
        self._revision = self._submitted = 0
        self.draft: context.Preview | None = None
        self.saved: Release | None = None
        self.loaded: int | None = None
        self._example = demo
        self._layout()
        self.module.reset_options(library.modules, 0 if demo else -1)

    def _layout(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("body")
        self.body = QVBoxLayout(content)
        self.body.setSpacing(14)
        title = QHBoxLayout()
        title.addWidget(label("Контекст для ИИ", "title", wrap=True), 1)
        self.wide = button("Развернуть", "quiet")
        self.wide.setCheckable(True)
        self.wide.toggled.connect(self._wide)
        self.wide.hide()
        title.addWidget(self.wide)
        self.back = button("К источникам", "quiet", "back")
        self.back.clicked.connect(self.leave.emit)
        title.addWidget(self.back)
        self.body.addLayout(title)
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(18)
        self._settings()
        self._preview()
        self.body.addLayout(self.columns, 1)
        area.setWidget(content)
        outer.addWidget(area, 1)
        footer = QFrame()
        footer.setObjectName("bottom")
        self.footer = QBoxLayout(QBoxLayout.Direction.LeftToRight, footer)
        self.footer.setSpacing(10)
        self.status = label("", "status", wrap=True)
        self.footer.addWidget(self.status, 1)
        actions = QHBoxLayout()
        self.make = button("Построить граф", symbol="layers")
        self.make.clicked.connect(self.build)
        actions.addWidget(self.make)
        self.save = button("Сохранить CONTEXT.md", "primary", "file")
        self.save.clicked.connect(self.publish)
        actions.addWidget(self.save)
        self.footer.addLayout(actions)
        outer.addWidget(footer)

    def _settings(self) -> None:
        self.settings, left = card(margin=18)
        left.setSpacing(10)
        self.columns.addWidget(self.settings, 4)
        title = QHBoxLayout()
        title.addWidget(label("Точка входа", "heading"), 1)
        count = f"{len(self.library.modules):,}".replace(",", " ")
        title.addWidget(label(f"Модулей · {count}", "muted"))
        left.addLayout(title)
        self.module, self.method = Picker("Модуль"), Picker("Метод")
        for text, widget in (("Модуль", self.module), ("Метод", self.method)):
            caption = label(text, "caption")
            caption.setBuddy(widget)
            left.addWidget(caption)
            left.addWidget(widget)
        self.module.changed.connect(self._module_changed)
        self.method.changed.connect(self._invalidate)
        self.method.setEnabled(False)
        params = QHBoxLayout()
        self.hops = Choice()
        for d in range(11):
            self.hops.addItem(str(d) if d else "0 · Выбор", d)
        self.hops.addItem("Без ограничения", -1)
        self.hops.setCurrentIndex(2)
        self.hops.currentIndexChanged.connect(self._invalidate)
        self.hops.setToolTip(
            "Число переходов по связям. Изменения расширения не увеличивают глубину."
        )
        self.tokens = QSpinBox()
        self.tokens.setRange(1000, MAX_TOKENS)
        self.tokens.setSingleStep(1000)
        self.tokens.setValue(16000)
        self.tokens.setGroupSeparatorShown(True)
        self.tokens.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.tokens.setToolTip("Приближённая оценка по размеру UTF-8. Оставьте место для ответа.")
        self.tokens.valueChanged.connect(self._invalidate)
        for text, setting in (("Глубина", self.hops), ("Лимит токенов", self.tokens)):
            column = QVBoxLayout()
            column.setSpacing(5)
            caption = label(text, "caption")
            caption.setBuddy(setting)
            setting.setAccessibleName(text)
            column.addWidget(caption)
            if setting is self.tokens:
                stepper = QHBoxLayout()
                stepper.setSpacing(4)
                stepper.addWidget(setting, 1)
                for text, description, step in (
                    ("−", "Уменьшить лимит", self.tokens.stepDown),
                    ("+", "Увеличить лимит", self.tokens.stepUp),
                ):
                    step_button = button(text, "zoom")
                    step_button.setAccessibleName(description)
                    step_button.clicked.connect(step)
                    stepper.addWidget(step_button)
                column.addLayout(stepper)
            else:
                column.addWidget(setting)
            params.addLayout(column, 1)
        left.addLayout(params)
        self.calls = QCheckBox("Вызываемые методы")
        self.meta = QCheckBox("Метаданные и типы")
        self.changes = QCheckBox("Изменения расширения")
        for toggle in (self.calls, self.meta, self.changes):
            toggle.setChecked(True)
            toggle.toggled.connect(self._invalidate)
            left.addWidget(toggle)
        if not self.library.request.cfe:
            with QSignalBlocker(self.changes):
                self.changes.setChecked(False)
            self.changes.setEnabled(False)
            self.changes.setToolTip("Выгрузка без CFE")
        task = label("Вопрос для ИИ · необязательно", "caption")
        self.question = QPlainTextEdit()
        self.question.setAccessibleName("Вопрос для ИИ")
        self.question.setPlaceholderText("Что нужно проверить в этом коде?")
        self.question.setTabChangesFocus(True)
        self.question.setMinimumHeight(72)
        self.question.setMaximumHeight(148)
        if self.demo:
            self.question.setPlainText("При сумме 10 000 ожидали 9 000. Почему получается 8 100?")
        task.setBuddy(self.question)
        self.question.textChanged.connect(self._invalidate)
        left.addWidget(task)
        left.addWidget(self.question, 1)
        left.addStretch()

    def _preview(self) -> None:
        self.detail, right = card(margin=18)
        self.columns.addWidget(self.detail, 6)
        top = QHBoxLayout()
        top.addWidget(label("Состав пакета", "heading"), 1)
        self.amount = label("", "caption")
        top.addWidget(self.amount)
        right.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("Приблизительное заполнение бюджета токенов")
        right.addWidget(self.bar)
        self.deck = QStackedWidget()
        self.deck.setMinimumHeight(340)
        empty = QWidget()
        intro = QVBoxLayout(empty)
        intro.setSpacing(12)
        intro.addStretch()
        intro.addWidget(glyph("layers", 36), 0, Qt.AlignmentFlag.AlignHCenter)
        self.prompt = label("Выберите модуль", "heading", wrap=True)
        self.prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro.addWidget(self.prompt)
        self.explain = label("", "muted", wrap=True)
        self.explain.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro.addWidget(self.explain)
        intro.addStretch()
        self.deck.addWidget(empty)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Предпросмотр контекста")
        self.diagram = Diagram()
        self.diagram.jump.connect(self._jump)
        self.tabs.addTab(self.diagram, "Граф")
        self.text = QPlainTextEdit()
        self.excluded = QPlainTextEdit()
        for edit, name in ((self.text, context.FILE), (self.excluded, "Пропуски")):
            edit.setReadOnly(True)
            edit.setAccessibleName(name)
            edit.setObjectName("code")
            edit.setTabChangesFocus(True)
            self.tabs.addTab(edit, name)
        self.deck.addWidget(self.tabs)
        right.addWidget(self.deck, 1)
        self.summary = label("", "muted", wrap=True)
        right.addWidget(self.summary)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setAccessibleName("Путь к готовому CONTEXT.md")
        self.path.hide()
        right.addWidget(self.path)

    def _wide(self, expanded: bool) -> None:
        self.settings.setVisible(not expanded)
        self.wide.setText("Параметры" if expanded else "Развернуть")
        self.diagram.refit.start(0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        width = event.size().width()
        narrow = width < 870
        margin = 14 if narrow else 28
        self.body.setContentsMargins(margin, 16, margin, 15)
        self.footer.setContentsMargins(margin, 12, margin, 12)
        self.footer.setDirection(
            QBoxLayout.Direction.TopToBottom if width < 750 else QBoxLayout.Direction.LeftToRight
        )
        self.columns.setDirection(
            QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        )
        self.columns.setStretch(0, 0 if narrow else 4)
        self.columns.setStretch(1, 0 if narrow else 6)

    def _message(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        restyle(self.status, "error" if error else "")

    def _idle(self) -> None:
        self.settings.setEnabled(True)
        self.back.setEnabled(True)
        self.make.setText("Построить граф")
        self.make.setIcon(icon("layers"))
        self.make.setEnabled(self._valid())
        self.save.setEnabled(self.draft is not None and not self.demo)

    def _valid(self) -> bool:
        return bool(
            self.loaded
            and self.loaded == self.module.selected()
            and self.method.selected() is not None
            and len(self.question.toPlainText()) <= MAX_TASK
        )

    def _invalidate(self) -> None:
        self._revision += 1
        self.wide.setChecked(False)
        self.wide.hide()
        self.draft = None
        self.saved = None
        self.path.hide()
        self.path.clear()
        self.deck.setCurrentIndex(0)
        self.diagram.clear()
        self.text.clear()
        self.excluded.clear()
        self.summary.setText(
            "В файл войдут только выбранный код и найденные связи в пределах бюджета."
        )
        self.bar.setRange(0, self.tokens.value())
        self.bar.setValue(0)
        self.amount.setText(f"0 / {self.tokens.value():,}".replace(",", " "))
        self.save.setText("Сохранить CONTEXT.md")
        self.save.setIcon(icon("file", "white"))
        self.save.setEnabled(False)
        self.make.setEnabled(self._valid())
        if self._valid():
            self.prompt.setText("Можно построить граф")
            self.explain.setText(
                "Проверьте состав и текст перед сохранением. Измените глубину, чтобы уточнить выборку."
            )
        else:
            self.prompt.setText("Выберите модуль или метод")
            self.explain.setText(
                "Введите часть имени и выберите строку из списка. Оставьте «Весь модуль», если нужен полный текст."
            )
        too_long = len(self.question.toPlainText()) > MAX_TASK
        self._message(
            "Сократите вопрос до 2 000 знаков."
            if too_long
            else "Демонстрация на вымышленных данных. Сохранение отключено."
            if self.demo
            else "Всё остаётся на компьютере. Проверьте конфиденциальность перед передачей файла.",
            error=too_long,
        )

    def _module_changed(self) -> None:
        self.loaded = None
        self.method.reset_options(())
        self.method.setEnabled(False)
        module = self.module.selected()
        if module is not None and not self.future:
            self._run("methods", lambda p: self.library.methods(module, p))

    def _run(self, job: str, action: Callable[[Progress], Answer]) -> None:
        self.progress = Progress()
        self._submitted = self._revision
        self.job = job
        self.settings.setEnabled(False)
        self.make.setEnabled(True)
        self.make.setText("Отменить")
        self.make.setIcon(icon("stop"))
        self.back.setEnabled(False)
        self.save.setEnabled(False)
        self.future = self.pool.submit(action, self.progress)

    def cancel(self) -> None:
        if self.future:
            self.progress.cancel()
            self.make.setEnabled(False)
            self._message("Останавливаем…")

    def build(self) -> None:
        if self.future:
            self.cancel()
            return
        if not self._valid():
            return
        self._invalidate()
        depth = self.hops.currentData()
        options = Selection(
            self.loaded or 0,
            self.method.selected() or None,
            None if depth < 0 else depth,
            self.tokens.value(),
            self.question.toPlainText(),
            self.calls.isChecked(),
            self.meta.isChecked(),
            self.changes.isChecked(),
        )
        action: Callable[[Library, Selection, Progress], context.Preview] = context.preview
        if self.demo:
            from .gui_sample import illustrate

            action = illustrate
        self._run("preview", lambda p: action(self.library, options, p))

    def publish(self) -> None:
        if self.future or self.demo or self.draft is None:
            return
        if self.saved:
            try:
                self.reveal(self.saved, context.FILE)
            except (OSError, Problem):
                self._message("Не удалось открыть папку. Проверьте файл.", error=True)
            return
        draft = self.draft
        self._run("publish", lambda p: context.publish(draft, self.output, p))

    def poll(self) -> None:
        if not self.future:
            return
        if not self.future.done():
            hint = STEPS.get(
                self.progress.step, "Загружаем методы" if self.job == "methods" else "Подготовка"
            )
            self._message(f"{hint}   ·   {duration(self.progress.elapsed)}")
            return
        future, self.future = self.future, None
        self._idle()
        if self._submitted != self._revision and self.job != "publish":
            if self.job == "methods" and self.module.selected():
                self._module_changed()
            return
        try:
            answer = future.result()
        except Exception as exc:  # noqa: BLE001 - never display raw errors from a worker
            if self.job == "methods":
                self.module.setCurrentIndex(-1)
            self._message(safe_error(exc).text, error=True)
            return
        if isinstance(answer, tuple):
            self.loaded = self.module.selected()
            self.method.setEnabled(True)
            auto = self._example
            self._example = False
            self.method.reset_options(
                (Entry(0, "Весь модуль"), *answer), 1 if auto and answer else 0
            )
            if auto:
                self.build()
        elif isinstance(answer, context.Preview):
            self.draft = answer
            packet = answer.packet
            self.text.setPlainText(packet.text)
            self.excluded.setPlainText(
                "\n".join(packet.omissions) or "Пропусков среди проверенных связей нет."
            )
            self.tabs.setTabText(2, f"Пропуски · {packet.omitted_count}")
            self.tabs.setCurrentIndex(0)
            self.deck.setCurrentIndex(1)
            self.diagram.draw(packet)
            self.wide.show()
            self.bar.setValue(packet.tokens)
            self.amount.setText(
                f"≈ {packet.tokens:,} / {self.tokens.value():,} токенов".replace(",", " ")
            )
            size = size_text(len(packet.text.encode()))
            self.summary.setText(f"{size}   ·   Статические связи. Выполнение в 1С не проверялось.")
            self._message(
                "Демонстрация. Сохранение отключено."
                if self.demo
                else f"Проверено файлов BSL · {len(answer.files)}. Проверьте текст перед передачей."
            )
            self.save.setEnabled(not self.demo)
        else:
            self.saved = answer
            self.path.setText(str(answer.root / context.FILE))
            self.path.show()
            self.save.setText("Показать файл")
            self.save.setIcon(icon("folder", "white"))
            self._message("CONTEXT.md сохранён и проверен. Файл содержит исходный код.")

    def _jump(self, number: int) -> None:
        self.tabs.setCurrentIndex(1)
        self.text.moveCursor(QTextCursor.MoveOperation.Start)
        self.text.find(f"## №{number} · ")
        self.text.centerCursor()
        self.text.setFocus()
