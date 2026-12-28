"""Main window and lifetime of its single worker. No nested CLI or parsing stdout."""

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QCloseEvent,
    QKeyEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .context_source import Library
from .discovery import Platform
from .errors import Problem
from .gui_context import Builder
from .gui_form import Setup
from .gui_model import Build, Form, Preview, Result, safe_error, size_text
from .gui_style import GREEN, MUTED, RED, STYLE, button, glyph, icon, label, restyle
from .gui_views import Finished, Route, Running
from .markdown import Release
from .progress import peak_working_set


@dataclass(frozen=True)
class Services:
    platforms: Callable[[], list[Platform]]
    preview: Callable[[Form], Preview]
    execute: Callable[[Build], Release]
    reveal: Callable[[Release, str], None]


def example() -> Services:
    from .gui_demo import PLATFORM, demo_build, demo_preview

    return Services(lambda: [PLATFORM], demo_preview, demo_build, lambda *_: None)


class Window(QWidget):
    def __init__(self, services: Services, *, demo: bool = False):
        super().__init__()
        self.services = services
        self.demo = demo
        self.setObjectName("shell")
        self.setWindowTitle("1C Context Generator" + (" · Демонстрация" if demo else ""))
        self.setWindowIcon(icon("brand"))
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="onec-build")
        self.detect: Future[list[Platform]] | None = self.pool.submit(services.platforms)
        self.preview: Preview | None = None
        self.check: Future[Preview] | None = None
        self.checking = Form()
        self.pending = False
        self.check_after = 0.0
        self.task: Build | None = None
        self.future: Future[Result] | None = None
        self.result: Result | None = None
        self.builder: Builder | None = None
        self.stopping = self.exit_after = self.closing = False
        self._confirming = False
        self._last_resources = 0.0
        self._hints = QApplication.styleHints()
        self._access = self._hints.accessibility()
        self._access.contrastPreferenceChanged.connect(self._theme)
        self._theme()
        self._layout()
        size = self.screen().availableGeometry()
        self.setMinimumSize(520, 400)
        self.resize(min(1050, size.width() - 40), min(760, size.height() - 80))
        self._edit()
        self.timer = QTimer(self)
        self.timer.setInterval(75)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    def _theme(self) -> None:
        self.setStyleSheet(
            "" if self._access.contrastPreference().name == "HighContrast" else STYLE
        )

    def _layout(self) -> None:
        form = Form()
        if self.demo:
            from .gui_demo import EXAMPLE

            form = EXAMPLE
        outer = self.outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        top = QFrame()
        top.setObjectName("top")
        header = QHBoxLayout(top)
        header.setContentsMargins(30, 13, 26, 13)
        header.setSpacing(11)
        header.addWidget(glyph("brand", 34))
        header.addWidget(label("1C Context Generator", "brand"))
        header.addStretch()
        if self.demo:
            header.addWidget(label("Демонстрация", "demo"))
        help_button = button("Справка", "quiet", "help")
        help_button.clicked.connect(self._help)
        header.addWidget(help_button)
        outer.addWidget(top)

        self.viewport_area = QScrollArea()
        self.viewport_area.setWidgetResizable(True)
        self.viewport_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport_area.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport_area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        body = QWidget()
        body.setObjectName("body")
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(32, 22, 32, 24)
        self.body.setSpacing(18)
        title_row = QHBoxLayout()
        self.title = label("Источники проекта", "title", wrap=True)
        title_row.addWidget(self.title, 1)
        self.fail = QCheckBox("Пример ошибки")
        self.fail.setVisible(self.demo)
        title_row.addWidget(self.fail)
        self.body.addLayout(title_row)
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(22)
        self.setup = Setup(form, self.demo)
        self.running, self.finished = Running(), Finished()
        content = QVBoxLayout()
        content.setSpacing(0)
        for view in (self.setup, self.running, self.finished):
            content.addWidget(view)
        self.running.hide()
        self.finished.hide()
        content.addStretch()
        self.columns.addLayout(content, 2)
        self.route = Route()
        self.columns.addWidget(self.route, 1)
        self.body.addLayout(self.columns)
        self.body.addStretch()
        self.viewport_area.setWidget(body)
        outer.addWidget(self.viewport_area, 1)

        bottom = self.bottom = QFrame()
        bottom.setObjectName("bottom")
        footer = self.footer = QBoxLayout(QBoxLayout.Direction.LeftToRight, bottom)
        footer.setContentsMargins(32, 16, 32, 16)
        footer.setSpacing(12)
        self.badge = label()
        self.badge.setFixedSize(20, 20)
        message = QHBoxLayout()
        message.addWidget(self.badge)
        self.status = label("", "status", wrap=True)
        message.addWidget(self.status, 1)
        footer.addLayout(message, 1)
        buttons = QHBoxLayout()
        self.back = button("Новая сборка", symbol="back")
        self.back.clicked.connect(self.configure)
        self.back.hide()
        buttons.addWidget(self.back)
        self.action = button("Вся база", symbol="list")
        self.action.setToolTip("Собрать все страницы базы знаний Markdown")
        self.action.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        buttons.addWidget(self.action)
        self.context_button = button("Контекст для ИИ", "primary", "arrow")
        self.context_button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.context_button.setToolTip(
            "Открыть выбор модулей и методов без сборки всей базы Markdown"
        )
        self.context_button.clicked.connect(lambda: self.primary(context_mode=True))
        buttons.addWidget(self.context_button)
        footer.addLayout(buttons)
        outer.addWidget(bottom)
        self.setup.changed.connect(self._edit)
        self.action.clicked.connect(self.primary)
        self.finished.coverage.clicked.connect(lambda: self._reveal("coverage.md"))
        self.finished.retry.clicked.connect(self._resume)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "columns"):
            width = event.size().width()
            self.footer.setDirection(
                QBoxLayout.Direction.TopToBottom
                if width < 720
                else QBoxLayout.Direction.LeftToRight
            )
            needed = self.setup.new.sizeHint().width() + self.setup.saved.sizeHint().width()
            narrow = width < max(875, needed + 186 + self.route.minimumSizeHint().width())
            self.setup.adapt(width - 48 if narrow else 2 * (width - 100) // 3)
            self.columns.setDirection(
                QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
            )
            self.columns.setStretch(0, 0 if narrow else 2)
            self.columns.setStretch(1, 0 if narrow else 1)
            margin = 16 if narrow else 32
            self.body.setContentsMargins(margin, 20, margin, 20)

    def _announce(self, message: str) -> None:
        if QAccessible.isActive():
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, message))

    def _status(self, message: str, kind: str = "lock") -> None:
        error = kind == "warning"
        color = RED if error else GREEN if kind == "check" else MUTED
        self.badge.setPixmap(icon(kind, color).pixmap(self.badge.size(), self.devicePixelRatioF()))
        self.status.setText(message)
        restyle(self.status, "error" if error else "")

    def _edit(self) -> None:
        self.preview = None
        self.pending = True
        self.check_after = time.monotonic() + 0.18
        self.setup.mark(None)
        self.route.update_route(self.setup.form())
        self.route.capacity(Preview())
        self.action.setEnabled(False)
        self.context_button.setEnabled(False)
        self._status("Проверяем параметры…", "clock")

    def _poll(self) -> None:
        if self.builder is not None:
            self.builder.poll()
            if self.exit_after and not self.builder.future:
                self.close()
            return
        if self.future is not None:
            self._monitor()
            return
        if self.result is not None:
            return
        if self.detect is not None:
            if not self.detect.done():
                return
            try:
                platforms = self.detect.result()
            except (OSError, ValueError, RuntimeError):
                platforms = []
            self.detect = None
            self.setup.set_platforms(platforms)
        if self.check is not None:
            if not self.check.done():
                return
            future, self.check = self.check, None
            if not self.pending and self.checking == self.setup.form():
                try:
                    preview = future.result()
                except Exception as exc:  # noqa: BLE001 - never forward worker tracebacks to Qt
                    preview = Preview(safe_error(exc))
                self._apply(preview)
        if self.pending and time.monotonic() >= self.check_after:
            self.pending = False
            self.checking = self.setup.form()
            self.check = self.pool.submit(self.services.preview, self.checking)

    def _apply(self, preview: Preview) -> None:
        self.preview = preview
        self.setup.apply(self.checking, preview)
        if self.preview is None:
            return
        self.route.capacity(preview)
        self.action.setEnabled(True)
        self.context_button.setEnabled(True)
        if preview.issue:
            issue = preview.issue
            self._status(issue.text, "warning" if issue.code != "FIELD" else "file")
        elif self.demo:
            self._status("Пример на вымышленных данных. Файлы не читаются и не создаются.")
        else:
            self._status("Обработка на этом компьютере. Результат может содержать исходный код.")

    def primary(self, *, context_mode: bool = False) -> None:
        if self.closing or self._confirming or self.builder is not None:
            return
        if self.future is not None:
            self.cancel(False)
        elif self.result is not None:
            if self.result.release and not self.demo:
                self._reveal("index.md")
            else:
                self.configure()
        elif self.preview is not None and self.checking == self.setup.form():
            if self.preview.issue:
                issue = self.preview.issue
                self.setup.mark(issue)
                if issue.field in self.setup.fields:
                    field = self.setup.fields[issue.field]
                    field.edit.setFocus()
                    self.viewport_area.ensureWidgetVisible(field)
                self._status(issue.text, "warning")
                self._announce(issue.text)
                return
            self._start(context_mode)

    def _start(self, context_mode: bool) -> None:
        form = self.checking
        execute: Callable[[Build], Release | Library] = self.services.execute
        self.context_button.hide()
        self.route.context = context_mode
        if context_mode:
            from .workflow import for_context

            execute = for_context
            if self.demo:
                from .gui_sample import sample

                execute = sample
        if self.demo and self.fail.isChecked():
            from functools import partial

            from .gui_demo import demo_build

            execute = partial(demo_build, fail=True)
        self.task = Build(form)
        self.setup.hide()
        self.fail.hide()
        self.running.reset()
        self.running.show()
        self.title.setText("Подготовка контекста" if context_mode else "Выполнение сборки")
        self.route.update_route(form, form.first_phase)
        self.action.setText("Отменить…")
        self.action.setIcon(icon("stop", RED))
        self._status("Окно можно свернуть. Не выключайте компьютер до завершения.", "clock")
        self.viewport_area.verticalScrollBar().setValue(0)
        self.running.more.setFocus()
        self._announce("Сборка началась")
        self.future = self.pool.submit(self.task.run, execute)

    def _monitor(self) -> None:
        task, future = self.task, self.future
        assert task and future
        done = future.done()
        for event in task.drain():
            if self.running.previous is None or self.running.previous.phase != event.phase:
                self.route.update_route(task.form, event.phase, stopping=self.stopping)
            self.running.receive(event)
        elapsed = task.progress.elapsed
        self.running.tick(elapsed)
        if elapsed >= self._last_resources or self._last_resources == 0:
            self._last_resources = elapsed + 1
            latest = self.running.previous
            metrics = latest.pulse.measures if latest else None
            resources = []
            if not self.demo and (peak := peak_working_set()):
                resources.append("Пик Python " + size_text(peak))
            if metrics and metrics.free is not None:
                resources.append("Свободно " + size_text(metrics.free))
            if metrics and metrics.peak_1c:
                resources.append("Пик 1С " + size_text(metrics.peak_1c))
            self.running.resources.setText("   ·   ".join(resources))
        if done:
            self.future = None
            self._last_resources = 0
            self.result = future.result()
            self._finish(task, self.result, elapsed)
            if self.exit_after and self.result.issue and self.result.issue.code == "CANCELLED":
                self.close()

    def _finish(self, task: Build, result: Result, elapsed: float) -> None:
        self.running.hide()
        if result.library:
            self.viewport_area.hide()
            self.bottom.hide()
            self.builder = Builder(
                result.library, Path(task.form.output), self.pool, self.services.reveal, self.demo
            )
            self.outer.addWidget(self.builder, 1)
            self.builder.leave.connect(self.configure)
            self.builder.module.setFocus()
            self._announce("Конструктор контекста открыт")
            return
        self.finished.show()
        self.route.update_route(task.form, task.phase, result)
        title = self.finished.show_result(task, result, elapsed, self.demo)
        self.title.setText(title)
        self.action.setEnabled(True)
        self.back.setVisible(bool(result.release) and not self.demo)
        if result.release and not self.demo:
            self._status(
                "Откроется папка выпуска с выделенным файлом. Храните её локально.", "check"
            )
            self.action.setText("Показать index.md")
            self.action.setIcon(icon("folder"))
        else:
            if result.release:
                self._status("Демонстрация не меняет файлы на компьютере.", "check")
            else:
                self._status("Предыдущие выпуски сохранены.", "warning")
            self.action.setText("К настройке")
            self.action.setIcon(icon("back"))
        self.viewport_area.verticalScrollBar().setValue(0)
        self.action.setFocus()
        self._announce(title + ". " + self.finished.details.text())

    def _reveal(self, name: str) -> None:
        if self.result and self.result.release and not self.demo:
            try:
                self.services.reveal(self.result.release, name)
            except (OSError, Problem):
                self._status("Не удалось показать файл. Проверьте папку выпуска.", "warning")

    def configure(self) -> None:
        if self.future is not None:
            return
        if self.builder:
            if self.builder.future:
                return
            self.builder.hide()
            self.outer.removeWidget(self.builder)
            self.builder.deleteLater()
            self.builder = None
            if self.task and self.task.index_id and not self.demo:
                self.setup.resume(self.task.run_id, self.task.index_id)
            self.viewport_area.show()
            self.bottom.show()
        self.route.context = False
        self.context_button.show()
        self.result = self.task = None
        self.stopping = self.exit_after = False
        self.finished.hide()
        self.back.hide()
        self.setup.show()
        self.fail.setVisible(self.demo)
        self.fail.setChecked(False)
        self.title.setText("Источники проекта")
        self.action.setText("Вся база")
        self.action.setIcon(icon("list"))
        self.viewport_area.verticalScrollBar().setValue(0)
        self._edit()

    def _resume(self) -> None:
        if self.task and self.task.run_id and self.result and self.result.issue:
            index = "" if self.result.issue.code == "INDEX" else self.task.index_id
            self.setup.resume(self.task.run_id, index)
            self.configure()

    def _help(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Справка")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText("Контекст для ИИ или вся база")
        box.setInformativeText(
            "Новая выгрузка. Выберите CF и при необходимости один CFE. Используйте доверенную "
            "установку 1С. Конфигуратор работает только с копиями в отдельной временной базе.\n\n"
            "Папки. Кнопка «Задать обе папки» предложит .work и output в выбранном месте. "
            "Для работы и для результата укажите две разные пустые папки вне папки "
            "исходников. Можно вписать новые имена в существующей папке. Не используйте "
            "облачные или сетевые папки.\n\n"
            "Сохранённая выгрузка. Выберите рабочую папку программы, выгрузку и прежние файлы "
            "для сверки. Готовый индекс позволяет сразу перейти к выбору кода.\n\n"
            "Контекст для ИИ. Выберите модуль или метод, задайте глубину и бюджет. "
            "На глубине 0 остаются выбранный код и включённые изменения расширения. "
            "Проверьте граф, текст и пропуски. Сохраните один CONTEXT.md. "
            "Число токенов приблизительно. Программа не отправляет файл в чат.\n\n"
            "Вся база. Этот вариант создаёт страницы для всех объектов и требует больше времени и места. "
            "Чтение. Начните с index.md в папке выпуска. Сохраняйте все вложенные папки. "
            "Не передавайте исходный код и рабочие данные третьим лицам."
        )
        box.exec()

    def _confirm(self, closing: bool) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Остановка")
        box.setText("Остановить сборку и закрыть окно?" if closing else "Остановить сборку?")
        box.setInformativeText("Завершённые результаты сохранятся. Текущий шаг придётся повторить.")
        keep = box.addButton(
            "Вернуться" if closing else "Продолжить работу", QMessageBox.ButtonRole.RejectRole
        )
        stop = box.addButton(
            "Остановить и закрыть" if closing else "Остановить сборку",
            QMessageBox.ButtonRole.DestructiveRole,
        )
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        box.exec()
        return box.clickedButton() is stop

    def cancel(self, closing: bool) -> None:
        if self._confirming or self.future is None or self.task is None:
            return
        if self.stopping:
            self.exit_after |= closing
            return
        self._confirming = True
        try:
            if not self._confirm(closing) or self.future is None:
                return
            self.exit_after = closing
            self.stopping = True
            self.task.progress.cancel()
            self.route.update_route(self.task.form, self.task.phase, stopping=True)
            self.action.setEnabled(False)
            self.action.setText("Останавливаем…")
            self._status("Ждём безопасного завершения текущей операции.", "clock")
        finally:
            self._confirming = False

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.builder and self.builder.future:
            event.ignore()
            if self._confirming:
                return
            self._confirming = True
            try:
                if self._confirm(True):
                    self.exit_after = True
                    self.builder.cancel()
                    if self.builder.future is None:
                        QTimer.singleShot(0, self.close)
            finally:
                self._confirming = False
            return
        if self.future is not None:
            event.ignore()
            self.cancel(True)
            return
        self.closing = True
        self.timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.builder is not None:
            self.builder.cancel()
        elif event.key() == Qt.Key.Key_Escape and self.future is not None:
            self.cancel(False)
        elif event.key() == Qt.Key.Key_F1:
            self._help()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            widget = self.focusWidget()
            if isinstance(widget, QPushButton):
                widget.click()
            elif self.future is None and self.result is None and self.action.isEnabled():
                self.primary(context_mode=True)
        else:
            super().keyPressEvent(event)
