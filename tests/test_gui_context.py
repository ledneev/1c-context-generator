"""Exercise actual controls and the worker on synthetic snapshots and the demo."""

from dataclasses import replace
from threading import Event
from unittest.mock import patch

from tests import test_gui_window as host
from tests.test_context import BASE, EXT, tree


class ContextWindow(host.GuiCase):
    def editor(self):
        self.window.context_button.click()
        self.wait(lambda: self.window.builder is not None and not self.window.builder.future)
        return self.window.builder

    def choose(self, builder):
        builder.module.setCurrentIndex(0)
        self.wait(lambda: not builder.future)
        self.assertTrue(builder.method.isEnabled())
        self.assertIn("Весь модуль", builder.method.currentText())
        builder.method.setCurrentIndex(1)
        self.assertTrue(builder.make.isEnabled())

    def existing(self):
        self.prepare(BASE, EXT)
        self.start(replace(self.services, platforms=list))
        self.form.saved.click()
        self.form.set_path("work", str(self.work))
        self.ready()
        self.form.run.setCurrentIndex(0)
        self.ready()
        self.fill()
        self.assertEqual(self.form.form().index, self.index.name)
        builder = self.editor()
        self.choose(builder)
        return builder

    def test_saved_index_graph_code_exclusions_publish_and_return(self) -> None:
        b = self.existing()
        with (
            patch("onec_context.markdown.build_markdown", side_effect=AssertionError),
            patch("onec_context.pipeline.inspect_tree", side_effect=AssertionError),
        ):
            b.hops.setCurrentIndex(0)
            b.question.setPlainText("Проверить итог")
            b.make.click()
            self.wait(lambda: not b.future)
            self.assertTrue(b.save.isEnabled())
            self.assertEqual(len(b.draft.packet.blocks), 2)
            self.assertEqual(len(b.diagram.items), 2)
            b.diagram.list.setCurrentIndex(1)
            b.diagram.code.click()
            self.assertEqual(b.tabs.currentIndex(), 1)
            self.assertIn("№2", b.text.textCursor().selectedText())
            self.assertIn("глубина", b.excluded.toPlainText())
            b.changes.click()
            self.assertFalse(b.save.isEnabled())
            self.assertFalse(b.text.toPlainText())
            b.make.click()
            self.wait(lambda: not b.future)
            self.assertNotIn("Расш_После", b.text.toPlainText())
            self.assertFalse(self.out.exists())
            expected = b.draft.packet.text
            self.assertTrue(b.save.isEnabled())
            b.save.click()
            self.wait(lambda: not b.future)
            file = b.saved.root / "CONTEXT.md"
            self.assertEqual(file.read_bytes(), expected.encode())
            self.assertEqual(b.path.text(), str(file))
            self.assertFalse(self.revealed)
            b.save.click()
            self.assertEqual(self.revealed, ["CONTEXT.md"])
            b.back.click()
            self.ready()
            self.assertIsNone(self.window.builder)
            self.assertEqual(self.form.form().index, self.index.name)
            self.assertFalse(self.invoke.called)
            self.assertFalse(self.select.called)

    def test_new_export_skips_full_markdown_and_reopens_completed_index(self) -> None:
        def fixture(folder, extension):
            tree(folder, extension, BASE, EXT)

        with (
            patch("tests.synthetic.make_tree", side_effect=fixture),
            patch("onec_context.markdown.build_markdown", side_effect=AssertionError),
        ):
            self.start()
            self.fill()
            b = self.editor()
            self.assertEqual(len(self.calls), 5)
            self.choose(b)
            b.make.click()
            self.wait(lambda: not b.future)
            self.assertIn("Процедура Расчет()", b.draft.packet.text)
            self.assertFalse(self.out.exists())
            b.back.click()
            self.ready()
            self.assertTrue(self.form.form().reuse)
            self.assertTrue(self.form.form().index)
            self.editor()
            self.assertEqual(len(self.calls), 5)

    def test_no_saving_stale_or_invalid_previews(self) -> None:
        b = self.existing()
        b.make.click()
        self.wait(lambda: not b.future)
        b.question.setPlainText("ф" * 2001)
        self.assertFalse(b.save.isEnabled())
        self.assertFalse(b.make.isEnabled())
        b.question.clear()
        b.method.setEditText("НЕСУЩЕСТВУЮЩИЙ МЕТОД")
        self.assertFalse(b.make.isEnabled())
        b.module.setEditText("несуществующий модуль")
        self.assertFalse(b.method.isEnabled())
        self.assertFalse(b.save.isEnabled())
        self.assertIsNone(b.draft)
        self.assertFalse(self.out.exists())

    def test_discard_delayed_preview_and_search_in_cyrillic(self) -> None:
        from onec_context import context

        b = self.existing()
        b.module.completer().setCompletionPrefix("ОбЪеКт")
        self.assertEqual(b.module.completer().completionCount(), 2)
        b.method.completer().setCompletionPrefix("чал")
        self.assertEqual(b.method.completer().completionCount(), 1)
        ready = Event()
        release = Event()
        real = context.preview

        def delayed(*args):
            draft = real(*args)
            ready.set()
            release.wait(5)
            return draft

        with patch("onec_context.context.preview", side_effect=delayed):
            b.make.click()
            self.wait(ready.is_set)
            b.question.setPlainText("Другой вариант")
            release.set()
            self.wait(lambda: not b.future)
        self.assertIsNone(b.draft)
        self.assertFalse(b.save.isEnabled())
        self.assertTrue(b.make.isEnabled())

    def test_cancel_during_build_and_close_during_publish(self) -> None:
        b = self.existing()
        started = Event()

        def block(_arg, _other, progress):
            started.set()
            for _ in range(500):
                progress.check()
                Event().wait(0.01)
            raise AssertionError("worker did not receive cancellation")

        with patch("onec_context.context.preview", side_effect=block):
            b.make.click()
            self.wait(started.is_set)
            self.assertFalse(b.settings.isEnabled())
            b.make.click()
            self.wait(lambda: not b.future)
            self.assertFalse(b.save.isEnabled())
            self.assertTrue(b.make.isEnabled())
        b.make.click()
        self.wait(lambda: not b.future)
        started.clear()
        with (
            patch("onec_context.context.publish", side_effect=block),
            patch.object(self.window, "_confirm", return_value=True),
        ):
            b.save.click()
            self.wait(started.is_set)
            self.window.close()
            self.wait(lambda: not self.window.isVisible())
            self.assertIsNone(b.future)
        self.assertFalse(self.out.exists())

    def test_fileless_demo_graph_and_budget(self) -> None:
        with (
            patch("onec_context.context.publish", side_effect=AssertionError),
            patch("onec_context.context.preview", side_effect=AssertionError),
            patch("onec_context.workflow.for_context", side_effect=AssertionError),
        ):
            self.start(host.example(), demo=True)
            b = self.editor()
            self.assertTrue(b.draft)
            self.assertIn("РазмерСкидки", b.draft.packet.text)
            self.assertFalse(b.save.isEnabled())
            self.assertGreater(len(b.diagram.items), 4)
            b.wide.click()
            self.assertFalse(b.settings.isVisible())
            b.diagram.zoom(1.25)
            b.wide.click()
            self.assertTrue(b.settings.isVisible())
            self.window.resize(520, 510)
            self.qt.processEvents()
            self.assertTrue(b.make.isVisible())
            self.assertTrue(b.save.isVisible())
            b.hops.setCurrentIndex(0)
            b.tokens.setValue(1000)
            b.make.click()
            self.wait(lambda: not b.future)
            self.assertLessEqual(b.draft.packet.tokens, 1000)
            self.assertFalse(b.save.isEnabled())
            self.assertFalse(self.revealed)
