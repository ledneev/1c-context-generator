"""Real Qt widgets and a real worker with private, synthetic data only."""

import os
import time
import unittest
from dataclasses import replace
from importlib.util import find_spec
from threading import Event, get_ident
from unittest.mock import patch

from onec_context import workflow
from onec_context.discovery import Platform
from onec_context.errors import Problem
from onec_context.gui_model import Preview
from tests.markdown_sample import MarkdownCase

_HAS_QT = find_spec("PySide6") is not None
if _HAS_QT:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox

    from onec_context.gui_window import Services, Window, example


@unittest.skipUnless(_HAS_QT, "Install the optional GUI extra to exercise Qt")
class GuiCase(MarkdownCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.qt = QApplication.instance() or QApplication(["window-tests"])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        super().setUp()
        self.revealed = []
        self.services = Services(
            lambda: [self.platform],
            workflow.preview,
            workflow.execute,
            lambda release, name: self.revealed.append(workflow.release_file(release, name).name),
        )

    def start(self, services=None, *, demo=False) -> None:
        self.window = Window(services or self.services, demo=demo)
        self.addCleanup(self.close_window)
        self.form = self.window.setup
        self.window.show()
        self.ready()

    def close_window(self) -> None:
        if self.window.future is not None:
            self.window.task.progress.cancel()
            self.wait(lambda: self.window.future is None)
        self.window.close()
        self.window.pool.shutdown()
        self.window.deleteLater()
        self.qt.processEvents()

    def wait(self, ready, limit=8):
        end = time.monotonic() + limit
        while not ready():
            if time.monotonic() > end:
                self.fail("Window did not reach expected state")
            self.qt.processEvents()
            time.sleep(0.01)
        self.qt.processEvents()

    def ready(self):
        self.wait(lambda: self.window.preview is not None)

    def complete(self):
        self.wait(lambda: self.window.result is not None)

    def fill(self):
        for key in ("cf", "cfe", "work"):
            self.form.set_path(key, str(getattr(self, key)))
        self.form.set_path("output", str(self.out))
        self.ready()
        self.assertIsNone(self.window.preview.issue)


class WindowTests(GuiCase):
    def test_synthetic_build_via_keyboard_and_result_actions(self) -> None:
        self.start()
        self.assertEqual(self.form.form().platform, str(self.platform.exe))
        self.assertTrue(self.form.platform.accessibleName())
        self.window.action.setFocus()
        QTest.keyClick(self.window.action, Qt.Key.Key_Return)
        self.assertEqual(self.form.entries["cf"].property("state"), "error")
        self.assertTrue(self.form.entries["cf"].hasFocus())
        self.fill()
        self.assertFalse(self.work.exists())
        QTest.keyClick(self.window.action, Qt.Key.Key_Space)
        self.complete()
        self.assertIsNone(self.window.result.issue)
        self.assertTrue(self.window.finished.isVisible())
        self.assertEqual(len(self.calls), 5)
        self.assertFalse(self.revealed)
        self.window.action.click()
        self.window.finished.coverage.click()
        self.assertEqual(self.revealed, ["index.md", "coverage.md"])
        self.window.back.click()
        self.ready()
        self.assertEqual(self.form.form().cfe, str(self.cfe))

    def test_saved_index_without_local_platform(self) -> None:
        self.prepare()
        self.start(replace(self.services, platforms=list))
        self.assertFalse(self.form.form().platform)
        self.form.saved.click()
        self.form.set_path("work", str(self.work))
        self.ready()
        self.assertEqual(self.form.run.count(), 1)
        self.assertFalse(self.form.fields["platform"].isVisible())
        self.form.run.setCurrentIndex(0)
        self.ready()
        self.assertEqual(self.window.preview.issue.field, "cfe")
        self.form.index.setCurrentIndex(1)
        self.fill()
        self.assertEqual(self.form.form().index, self.index.name)
        self.window.action.click()
        self.complete()
        self.assertIsNone(self.window.result.issue)
        self.assertEqual(self.window.task.phase, 2)
        self.select.assert_not_called()
        self.invoke.assert_not_called()
        self.window.configure()
        self.form.set_path("work", str(self.root / "not-found"))
        self.ready()
        self.assertFalse(self.form.form().run)
        self.assertFalse(self.form.form().index)

    def test_parent_picker_proposes_separate_folders_without_writing(self) -> None:
        self.start()
        with patch(
            "onec_context.gui_form.QFileDialog.getExistingDirectory", return_value=str(self.root)
        ):
            self.form.both.click()
        self.ready()
        self.assertEqual(self.form.form().work, str(self.root / ".work"))
        self.assertEqual(self.form.form().output, str(self.root / "output"))
        self.assertFalse((self.root / ".work").exists())
        self.assertFalse((self.root / "output").exists())

    def test_missing_index_keeps_explicit_rebuild_choice(self) -> None:
        self.prepare()
        self.start()
        self.form.set_path("work", str(self.work))
        self.form.set_path("cf", str(self.cf))
        self.form.set_path("cfe", str(self.cfe))
        self.form.resume(self.snapshot.name, self.index.name)
        self.ready()
        self.assertEqual(self.form.form().index, self.index.name)
        (self.index / "complete.json").write_text("{}")
        self.form.set_path("output", str(self.out))
        self.ready()
        self.assertEqual(self.window.preview.issue.code, "INDEX")
        self.assertEqual(self.form.form().index, self.index.name)
        self.assertTrue(self.form.index.isEnabled())
        self.form.index.setCurrentIndex(0)
        self.ready()
        self.assertIsNone(self.window.preview.issue)
        self.assertEqual(self.form.form().first_phase, 1)

    def test_explicit_choice_among_installations_and_manual_pick(self) -> None:
        other = Platform(self.root / "other" / "1cv8.exe", "8.3.1.1", "x64")
        self.start(replace(self.services, platforms=lambda: [self.platform, other]))
        self.assertEqual(self.form.platform.currentIndex(), -1)
        self.form.set_path("platform", str(self.platform.exe))
        self.fill()
        self.assertEqual(self.form.form().platform, str(self.platform.exe))
        self.assertEqual(self.form.platform.count(), 2)
        self.invoke.assert_not_called()

    def test_old_preview_cannot_enable_build_or_change_fields(self) -> None:
        entered, release = Event(), Event()
        main = get_ident()
        calls = []

        def check(form):
            calls.append(get_ident())
            if form.cf == "first":
                entered.set()
                release.wait(3)
                return Preview()
            return Preview(form.missing())

        self.start(replace(self.services, preview=check))
        self.form.entries["cf"].setText("first")
        self.wait(entered.is_set)
        self.form.entries["cf"].clear()
        self.assertFalse(self.window.action.isEnabled())
        release.set()
        self.ready()
        self.assertEqual(self.window.preview.issue.field, "cf")
        self.assertNotIn(main, calls)
        self.invoke.assert_not_called()

    def test_repeated_click_and_cancel_are_safe(self) -> None:
        runs = []

        def block(task):
            runs.append(get_ident())
            while True:
                time.sleep(0.01)
                task.progress.check()

        self.start(replace(self.services, execute=block))
        self.fill()
        self.window.action.click()
        self.wait(lambda: bool(runs))
        with patch.object(self.window, "_confirm", return_value=False):
            self.window.action.click()
            self.window.close()
            self.assertTrue(self.window.isVisible())
            self.assertFalse(self.window.stopping)
        with patch.object(self.window, "_confirm", return_value=True):
            QTest.keyClick(self.window, Qt.Key.Key_Escape)
        self.complete()
        self.assertEqual(len(runs), 1)
        self.assertNotEqual(runs[0], get_ident())
        self.assertEqual(self.window.result.issue.code, "CANCELLED")
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.finished.coverage.isVisible())

    def test_close_waits_for_worker_to_stop(self) -> None:
        entered, stopped = Event(), Event()

        def block(task):
            entered.set()
            try:
                while True:
                    task.progress.check()
                    time.sleep(0.01)
            finally:
                stopped.set()

        self.start(replace(self.services, execute=block))
        self.fill()
        self.window.action.click()
        self.wait(entered.is_set)
        with patch.object(self.window, "_confirm", return_value=True):
            self.window.close()
            self.assertFalse(self.window.closing)
        self.wait(lambda: not self.window.isVisible())
        self.assertTrue(stopped.is_set())
        self.assertTrue(self.window.closing)

    def test_after_markdown_error_returns_to_completed_index(self) -> None:
        self.start()
        self.fill()
        with patch(
            "onec_context.markdown.build_markdown", side_effect=Problem("MARKDOWN", "PRIVATE")
        ):
            self.window.action.click()
            self.complete()
        self.assertNotIn("PRIVATE", self.window.finished.details.text())
        self.assertTrue(self.window.finished.retry.isVisible())
        self.invoke.reset_mock()
        self.window.finished.retry.click()
        self.ready()
        self.assertEqual(self.form.form().first_phase, 2)
        self.window.action.click()
        self.complete()
        self.assertIsNone(self.window.result.issue)
        self.invoke.assert_not_called()

    def test_demo_failure_does_not_open_any_files(self) -> None:
        self.start(example(), demo=True)
        self.window.fail.setChecked(True)
        with patch("onec_context.gui_demo.time.sleep", return_value=None):
            self.window.action.click()
            self.complete()
        self.assertEqual(self.window.result.issue.code, "MARKDOWN")
        self.assertFalse(self.window.finished.coverage.isVisible())
        self.invoke.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_escape_from_confirmation_keeps_job(self) -> None:
        self.start(example(), demo=True)

        def dismiss():
            modal = self.qt.activeModalWidget()
            self.assertIsInstance(modal, QMessageBox)
            QTest.keyClick(modal, Qt.Key.Key_Escape)

        QTimer.singleShot(60, dismiss)
        self.assertFalse(self.window._confirm(True))

    def test_narrow_form_and_rapid_mode_changes(self) -> None:
        self.start(example(), demo=True)
        for width, height in ((1040, 750), (790, 530), (550, 430), (930, 690)):
            self.window.resize(width, height)
            self.form.saved.click()
            self.form.new.click()
            self.form.saved.click()
            self.ready()
            self.assertEqual(self.window.viewport_area.horizontalScrollBar().maximum(), 0)
            self.assertTrue(self.window.action.isVisible())
            self.assertTrue(self.form.run.accessibleName())
            self.form.run.setCurrentIndex(0)
            self.ready()
            self.form.index.setCurrentIndex(1)
            self.ready()
            self.form.run.setCurrentIndex(1)
            self.ready()
            self.assertFalse(self.form.form().index)
