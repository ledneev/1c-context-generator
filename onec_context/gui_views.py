"""Route, running task and completion views. The worker never touches these objects."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from .gui_model import PHASES, STEPS, Build, Event, Form, Preview, Result, duration, size_text
from .gui_style import BLUE, button, card, glyph, label, restyle
from .progress import Measures


class Route(QWidget):
    """The same ordered stages serve as preview, live status and final record."""

    def __init__(self) -> None:
        super().__init__()
        self.context = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(16)
        panel, content = card()
        outer.addWidget(panel)
        content.setSpacing(18)
        content.addWidget(label("Этапы сборки", "heading"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(0)
        grid.setColumnStretch(1, 1)
        self.rows: list[tuple[QLabel, QLabel, QLabel]] = []
        for i, title in enumerate(PHASES):
            number = label(str(i + 1), "number")
            number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            number.setFixedSize(30, 30)
            name, detail = label(title, "step"), label("", "muted", wrap=True)
            grid.addWidget(number, i * 3, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(name, i * 3, 1)
            grid.addWidget(detail, i * 3 + 1, 1)
            if i < 2:
                line = QFrame()
                line.setObjectName("line")
                line.setFixedSize(2, 22)
                grid.addWidget(line, i * 3 + 2, 0, Qt.AlignmentFlag.AlignHCenter)
            self.rows.append((number, name, detail))
        content.addLayout(grid)
        info, box = card()
        outer.addWidget(info)
        title_row = QHBoxLayout()
        title_row.addWidget(glyph("drive", 19, BLUE))
        title_row.addWidget(label("Место на диске", "heading"), 1)
        box.addLayout(title_row)
        self.disk = label("", "muted", wrap=True)
        self.need = label("", "caption", wrap=True)
        box.addWidget(self.disk)
        box.addWidget(self.need)
        self.info = info
        self.note = label("", "muted", wrap=True)
        outer.addWidget(self.note)
        outer.addStretch(1)

    def update_route(
        self, form: Form, phase: int = -1, final: Result | None = None, stopping: bool = False
    ) -> None:
        first = form.first_phase
        descriptions = (
            "Во временной базе 1С" if not first else "Готовая выгрузка",
            "Метаданные и модули BSL" if first < 2 else "Сохранённый индекс",
            (
                "Выбор кода и глубины связей"
                if self.context
                else "Контекст для ИИ или все страницы"
                if phase < 0
                else "Создание и проверка страниц"
            ),
        )
        self.rows[2][1].setText("Конструктор контекста" if self.context else PHASES[2])
        for i, (number, name, detail) in enumerate(self.rows):
            text, state = descriptions[i], "plan"
            if i < first:
                state, text = "skip", "Пропущено · " + text.lower()
            elif phase >= 0:
                if i < phase or (final and final.release):
                    state, text = "done", "Готово"
                elif i > phase:
                    state, text = "wait", "Не запускался" if final else "Ожидает"
                elif final and final.issue:
                    canceled = final.issue.code == "CANCELLED"
                    state, text = ("wait", "Остановлено") if canceled else ("error", "Ошибка")
                else:
                    state, text = "active", "Останавливаем…" if stopping else "Выполняется"
            restyle(number, state)
            restyle(name, state)
            number.setText("✓" if state == "done" else str(i + 1))
            detail.setText(text)
        self.info.setVisible(phase < 0)
        self.note.setText(
            "Для сверки нужны исходные файлы этой выгрузки. 1С не запустится."
            if first
            else "Временная база и копии входных файлов останутся в рабочей папке."
        )

    def capacity(self, preview: Preview) -> None:
        if preview.free is None:
            self.disk.setText("Выберите рабочую папку для проверки свободного места.")
        else:
            text = "Свободно · " + size_text(preview.free)
            if preview.output_free is not None:
                text += "\nНа диске результата · " + size_text(preview.output_free)
            self.disk.setText(text)
        self.need.setVisible(preview.needed is not None)
        if preview.needed is not None:
            self.need.setText("Для первого шага ≈ " + size_text(preview.needed))


class Running(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("card")
        box = QVBoxLayout(self)
        box.setContentsMargins(26, 26, 26, 26)
        box.setSpacing(16)
        self.stage = label("", "caption")
        self.action = label("", "action", wrap=True)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Текущая операция")
        self.progress.setTextVisible(False)
        self.counter = label("", "muted", wrap=True)
        box.addWidget(self.stage)
        box.addWidget(self.action)
        box.addWidget(self.progress)
        box.addWidget(self.counter)
        clocks = QGridLayout()
        clocks.setHorizontalSpacing(18)
        self.times = []
        for i, title in enumerate(("Всего прошло", "На этапе", "После сообщения")):
            clocks.addWidget(label(title, "muted"), 0, i)
            item = label("00:00:00", "time")
            item.setAccessibleName(title)
            self.times.append(item)
            clocks.addWidget(item, 1, i)
            clocks.setColumnStretch(i, 1)
        box.addLayout(clocks)
        self.resources = label("", "muted", wrap=True)
        box.addWidget(self.resources)
        self.more = button("Подробности", "quiet", "list")
        self.more.setCheckable(True)
        box.addWidget(self.more, 0, Qt.AlignmentFlag.AlignLeft)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setAccessibleName("События сборки")
        self.log.setMaximumBlockCount(120)
        self.log.setFixedHeight(154)
        self.log.hide()
        self.more.toggled.connect(self.log.setVisible)
        box.addWidget(self.log)
        self.previous: Event | None = None

    def reset(self) -> None:
        self.previous = None
        self.log.clear()
        self.more.setChecked(False)
        self.stage.clear()
        self.action.setText(STEPS["start"])
        self.resources.clear()
        self._counter(None)
        self.tick(0)

    def tick(self, elapsed: float) -> None:
        event = self.previous
        for item, value in zip(
            self.times,
            (
                elapsed,
                elapsed - event.since if event else 0,
                elapsed - event.pulse.elapsed if event else 0,
            ),
        ):
            item.setText(duration(max(0, value)))

    def receive(self, event: Event) -> None:
        step = event.pulse.step
        if not self.previous or (self.previous.phase, self.previous.pulse.step) != (
            event.phase,
            step,
        ):
            title = STEPS.get(step, PHASES[event.phase])
            self.log.appendPlainText(f"{duration(event.pulse.elapsed)}    {title}")
            self.stage.setText(PHASES[event.phase])
            self.action.setText(title)
        self.previous = event
        self._counter(event.pulse.measures)

    def _counter(self, measure: Measures | None) -> None:
        total = measure.total if measure else None
        if measure and total and 0 <= measure.done <= total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(measure.done * 1000 // total)
        else:
            self.progress.setRange(0, 0)
        if not measure or measure.unit == "resources":
            text = "Длительность зависит от объёма данных и скорости диска."
        elif measure.unit == "bytes":
            text = size_text(measure.done) + (f" из {size_text(total)}" if total else "")
        else:
            title = "Файлов" if measure.unit == "files" else "Страниц"
            text = f"{title} · {measure.done:,}" + (f" из {total:,}" if total else "")
            text = text.replace(",", "\u00a0")
        self.counter.setText(text)
        self.progress.setAccessibleDescription(text)


class Finished(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("card")
        box = QVBoxLayout(self)
        box.setContentsMargins(26, 26, 26, 26)
        box.setSpacing(16)
        self.outcome = label("", "action", wrap=True)
        self.details = label("", "muted", wrap=True)
        self.stats = label("", "heading", wrap=True)
        self.path_name = label("", "caption")
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path_name.setBuddy(self.path)
        self.coverage = button("Показать coverage.md", symbol="file")
        self.problem = label("", "muted", wrap=True)
        self.retry = button("Продолжить с выгрузки", symbol="history")
        for item in (
            self.outcome,
            self.stats,
            self.details,
            self.path_name,
            self.path,
            self.problem,
        ):
            box.addWidget(item)
        box.addWidget(self.coverage, 0, Qt.AlignmentFlag.AlignLeft)
        box.addWidget(self.retry, 0, Qt.AlignmentFlag.AlignLeft)

    def show_result(self, build: Build, result: Result, elapsed: float, demo: bool) -> str:
        release, issue = result.release, result.issue
        self.retry.hide()
        self.coverage.setVisible(bool(release) and not demo)
        self.problem.clear()
        self.path.clear()
        self.stats.setText(("CF + CFE" if build.form.cfe else "CF") + "   ·   " + duration(elapsed))
        if release:
            title = "Пример завершён" if demo else "Сборка завершена"
            pages = f"{release.pages:,}".replace(",", " ")
            self.outcome.setText(f"{pages} стр.   ·   {size_text(release.size)}")
            self.details.setText(
                "Это демонстрация. Файлы не создавались."
                if demo
                else "Начните с index.md. В coverage.md описаны ограничения разбора и пропуски."
            )
            if not demo:
                self.path_name.setText("Папка нового выпуска")
                self.path.setText(str(release.root))
        else:
            assert issue
            title = "Сборка остановлена" if issue.code == "CANCELLED" else "Сборка не завершена"
            self.outcome.setText(STEPS.get(build.progress.step, PHASES[build.phase]))
            self.details.setText(issue.text)
            if issue.code != "CANCELLED":
                self.problem.setText("Код ошибки · " + issue.code)
            if build.run_id and issue.code not in (
                "MANIFEST",
                "OWNER",
                "INTEGRITY",
                "INPUT_CHANGED",
            ):
                reuse_index = bool(build.index_id and issue.code != "INDEX")
                self.retry.setText(
                    "Вернуться к готовому индексу" if reuse_index else "Вернуться к выгрузке"
                )
                self.retry.show()
            if build.logs and not demo:
                self.path_name.setText("Локальные журналы 1С")
                self.path.setText(str(build.logs))
        self.path_name.setVisible(bool(self.path.text()))
        self.path.setVisible(bool(self.path.text()))
        self.path.setCursorPosition(0)
        self.problem.setVisible(bool(self.problem.text()))
        return title
