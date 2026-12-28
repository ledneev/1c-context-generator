"""The editable part of the window. All I/O except an explicit picker is off the UI thread."""

from collections.abc import Callable
from html import escape
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .discovery import Platform
from .gui_model import Form, Issue, Preview
from .gui_style import BLUE, MUTED, Choice, button, icon, label, restyle

_CAPTIONS = {
    "cf": "Основная конфигурация CF",
    "cfe": "Расширение CFE",
    "platform": "Платформа 1С",
    "run": "Сохранённая выгрузка",
    "index": "Индекс",
    "work": "Рабочая папка",
    "output": "Папка результата",
}
_PLACEHOLDERS = {
    "cf": "Выберите файл .cf",
    "cfe": "Выберите файл .cfe",
    "work": "Короткий путь на локальном диске",
    "output": "Отдельная папка для Markdown",
}
_NEW = ("cf", "cfe", "platform", "work", "output")
_REUSE = ("work", "run", "index", "cf", "cfe", "output")


def platform_title(item: Platform) -> str:
    edition = "Учебная" if item.exe.name.lower() == "1cv8t.exe" else "Обычная"
    return f"{edition}   ·   {item.version}   ·   {item.arch}"


class Field(QWidget):
    def __init__(self, key: str, edit: QLineEdit | Choice, picker: Callable[[], None] | None):
        super().__init__()
        self.edit = edit
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        top = self.top = QHBoxLayout()
        caption = label(_CAPTIONS[key], "caption")
        caption.setBuddy(edit)
        top.addWidget(caption)
        self.hint = label("", "note")
        top.addWidget(self.hint)
        top.addStretch()
        box.addLayout(top)
        edit.setAccessibleName(_CAPTIONS[key])
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(edit, 1)
        self.browse = None
        if picker is not None:
            self.browse = button("Обзор", symbol="folder")
            self.browse.setAccessibleName("Выбрать — " + _CAPTIONS[key])
            self.browse.clicked.connect(picker)
            row.addWidget(self.browse)
        box.addLayout(row)
        self.setFocusProxy(edit)


class Setup(QFrame):
    changed = Signal()

    def __init__(self, form: Form, demo: bool):
        super().__init__()
        self.demo = demo
        self.setObjectName("card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(22, 20, 22, 22)
        self.box.setSpacing(14)
        switch = QFrame()
        switch.setObjectName("switch")
        modes = QHBoxLayout(switch)
        self.modes = modes
        modes.setContentsMargins(4, 4, 4, 4)
        modes.setSpacing(4)
        self.new = button("Новая выгрузка", "mode", "new")
        self.saved = button("Сохранённая выгрузка", "mode", "history")
        group = QButtonGroup(self)
        for option in (self.new, self.saved):
            option.setCheckable(True)
            option.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            group.addButton(option)
            modes.addWidget(option, 1)
            option.clicked.connect(self._layout)
        self.new.setChecked(not form.reuse)
        self.saved.setChecked(form.reuse)
        self.box.addWidget(switch)
        self.entries: dict[str, QLineEdit] = {}
        self.fields: dict[str, Field] = {}
        self.platform = Choice()
        self.run = Choice()
        self.index = Choice()
        self.platform.setPlaceholderText("Выберите платформу 1С")
        self.run.setPlaceholderText("Выберите выгрузку из рабочей папки")
        self.index.setPlaceholderText("Построить индекс заново")
        for key, hint in _PLACEHOLDERS.items():
            entry = QLineEdit()
            entry.setMaxLength(4096)
            entry.setPlaceholderText(hint)
            entry.setClearButtonEnabled(key == "cfe")
            if key == "cfe":
                reset = entry.findChild(QToolButton)
                if reset:
                    reset.setAccessibleName("Убрать расширение из задания")
                    reset.setToolTip("Убрать расширение из задания")
            entry.setText(getattr(form, key))
            entry.setCursorPosition(0)
            entry.textChanged.connect(self._edit)
            self.entries[key] = entry
            self.fields[key] = Field(key, entry, self._picker(key))
        self.fields["platform"] = Field("platform", self.platform, self._picker("platform"))
        self.fields["run"] = Field("run", self.run, None)
        self.fields["index"] = Field("index", self.index, None)
        self._suggest_index = False
        self.both = button("Задать обе папки…", "link")
        self.both.setToolTip("Выбрать, где разместить .work и output")
        self.both.clicked.connect(self._location)
        self.fields["work"].top.addWidget(self.both)
        self.fields["cfe"].hint.setText("Необязательно")
        self.platform.currentIndexChanged.connect(self._selection_change)
        self.run.currentIndexChanged.connect(self._run_change)
        self.index.currentIndexChanged.connect(self._selection_change)
        self._layout()

    def adapt(self, width: int) -> None:
        needed = self.new.sizeHint().width() + self.saved.sizeHint().width() + 70
        self.modes.setDirection(
            QBoxLayout.Direction.TopToBottom if width < needed else QBoxLayout.Direction.LeftToRight
        )

    def _layout(self) -> None:
        order = _REUSE if self.saved.isChecked() else _NEW
        self.both.setVisible(not self.saved.isChecked())
        previous: QWidget = self.saved
        for key, field in self.fields.items():
            if field.parent() is None:
                field.setParent(self)
            self.box.removeWidget(field)
            field.setVisible(key in order)
        for key in order:
            field = self.fields[key]
            self.box.addWidget(field)
            if key == "work" and not self.saved.isChecked():
                QWidget.setTabOrder(previous, self.both)
                previous = self.both
            QWidget.setTabOrder(previous, field.edit)
            previous = field.edit
            if field.browse is not None:
                QWidget.setTabOrder(previous, field.browse)
                previous = field.browse
        self.new.setIcon(icon("new", BLUE if self.new.isChecked() else MUTED))
        self.saved.setIcon(icon("history", BLUE if self.saved.isChecked() else MUTED))
        self._hint_cfe()
        self.changed.emit()

    def _hint_cfe(self) -> None:
        hint = "Необязательно"
        if self.saved.isChecked() and self.run.currentData():
            hint = "Нужно для этой выгрузки" if self.run.currentData(257) else "Без расширения"
        self.fields["cfe"].hint.setText(hint)

    def _picker(self, key: str) -> Callable[[], None]:
        return lambda: self.browse(key)

    def _location(self) -> None:
        if self.demo:
            from .gui_demo import EXAMPLE

            self.set_path("work", EXAMPLE.work)
            self.set_path("output", EXAMPLE.output)
            return
        parent = QFileDialog.getExistingDirectory(
            self, "Где разместить папки .work и output", "", QFileDialog.Option.DontResolveSymlinks
        )
        if parent:
            self.set_path("work", str(Path(parent) / ".work"))
            self.set_path("output", str(Path(parent) / "output"))

    def browse(self, key: str) -> None:
        if self.demo:
            from .gui_demo import EXAMPLE

            if key == "platform":
                self.platform.setCurrentIndex(0)
            else:
                self.entries[key].setText(getattr(EXAMPLE, key))
            return
        title = _CAPTIONS[key]
        options = QFileDialog.Option.DontResolveSymlinks
        if key in ("work", "output"):
            path = QFileDialog.getExistingDirectory(self, title, "", options)
        else:
            filters = {
                "cf": "Конфигурация (*.cf)",
                "cfe": "Расширение (*.cfe)",
                "platform": "Конфигуратор (1cv8t.exe 1cv8.exe)",
            }
            path, _ = QFileDialog.getOpenFileName(self, title, "", filters[key], options=options)
        if path:
            self.set_path(key, str(Path(path)))

    def set_path(self, key: str, path: str) -> None:
        if key == "platform":
            pos = self.platform.findData(path)
            if pos < 0:
                self.platform.addItem(path, path)
                pos = self.platform.count() - 1
            self.platform.setCurrentIndex(pos)
            self._selection_change()
            return
        entry = self.entries[key]
        entry.setText(path)
        entry.setCursorPosition(0)
        if key == "work" and Path(path).name and not self.entries["output"].text():
            self.entries["output"].setText(str(Path(path).with_name("output")))

    def _selection_change(self) -> None:
        path = self.platform.currentData() or ""
        self.platform.setToolTip("<qt>" + escape(path) + "</qt>" if path else "")
        self.platform.setAccessibleDescription(path)
        self.changed.emit()

    def set_platforms(self, platforms: list[Platform]) -> None:
        selection = self.platform.currentData()
        with QSignalBlocker(self.platform):
            self.platform.clear()
            for item in platforms:
                self.platform.addItem(
                    platform_title(item) + "   ·   " + str(item.exe), str(item.exe)
                )
            if selection and self.platform.findData(selection) < 0:
                self.platform.addItem(selection, selection)
            self.platform.setCurrentIndex(
                self.platform.findData(selection)
                if selection
                else (0 if len(platforms) == 1 else -1)
            )
            if not self.platform.count():
                self.platform.setPlaceholderText("1С не найдена. Укажите файл через «Обзор»")
        self._selection_change()

    def _edit(self) -> None:
        entry = self.sender()
        if isinstance(entry, QLineEdit):
            entry.setToolTip("<qt>" + escape(entry.text()) + "</qt>" if entry.text() else "")
        if self.sender() is self.entries["work"]:
            with QSignalBlocker(self.run), QSignalBlocker(self.index):
                self.run.clear()
                self.index.clear()
            self._hint_cfe()
        self.changed.emit()

    def _run_change(self) -> None:
        self._suggest_index = True
        with QSignalBlocker(self.index):
            self.index.clear()
        self._hint_cfe()
        if self.demo and self.run.currentData():
            from .gui_demo import EXAMPLE

            self.entries["cfe"].setText(EXAMPLE.cfe if self.run.currentData(257) else "")
        self.changed.emit()

    def form(self) -> Form:
        return Form(
            **{key: edit.text() for key, edit in self.entries.items()},
            platform=self.platform.currentData() or "",
            reuse=self.saved.isChecked(),
            run=self.run.currentData() or "",
            index=self.index.currentData() or "",
        )

    def apply(self, form: Form, preview: Preview) -> None:
        if form.reuse:
            with QSignalBlocker(self.run), QSignalBlocker(self.index):
                self.run.clear()
                for run in preview.runs:
                    self.run.addItem(run.caption, run.id)
                    self.run.setItemData(self.run.count() - 1, run.paired, 257)
                if form.run and self.run.findData(form.run) == -1:
                    self.run.addItem("Выбранная выгрузка недоступна", form.run)
                self.run.setCurrentIndex(self.run.findData(form.run))
                self.index.clear()
                self.index.addItem("Построить индекс заново", "")
                for index in preview.indexes:
                    self.index.addItem("Использовать готовый   ·   " + index, index)
                if form.index and self.index.findData(form.index) == -1:
                    self.index.addItem("Выбранный индекс недоступен", form.index)
                self.index.setCurrentIndex(self.index.findData(form.index))
                self.index.setEnabled(bool(preview.indexes or form.index))
                self._hint_cfe()
            if self._suggest_index and form.run:
                self._suggest_index = False
                if not form.index and preview.indexes:
                    self.index.setCurrentIndex(1)
        elif preview.platform:
            item = preview.platform
            known = item.description() == {
                "name": "1cv8t.exe",
                "version": "8.3.27.1508",
                "arch": "x86",
            }
            self.fields["platform"].hint.setText("Версия испытана" if known else "Требует проверки")
            self.platform.setItemText(
                self.platform.currentIndex(), platform_title(item) + "   ·   " + str(item.exe)
            )
            self.platform.setAccessibleDescription(str(item.exe))
        else:
            self.fields["platform"].hint.clear()
        self.mark(preview.issue if preview.issue and preview.issue.code != "FIELD" else None)

    def mark(self, issue: Issue | None) -> None:
        for key, field in self.fields.items():
            invalid = issue is not None and key == issue.field
            restyle(field.edit, "error" if invalid else "")
            if invalid and issue is not None:
                field.edit.setAccessibleDescription(issue.text)
            elif key != "platform":
                field.edit.setAccessibleDescription("")

    def resume(self, run_id: str, index_id: str) -> None:
        self._suggest_index = False
        self.saved.setChecked(True)
        with QSignalBlocker(self.run), QSignalBlocker(self.index):
            self.run.clear()
            self.run.addItem(run_id, run_id)
            self.run.setCurrentIndex(0)
            self.index.clear()
            if index_id:
                self.index.addItem(index_id, index_id)
                self.index.setCurrentIndex(0)
        self._layout()
