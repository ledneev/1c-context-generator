"""The interactive example must work without the GUI toolkit, inputs or 1C."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from onec_context.errors import Problem
from onec_context.gui_demo import EXAMPLE, demo_build, demo_preview
from onec_context.gui_model import Build, Form, Issue, duration
from onec_context.progress import Measures, Progress


class ModelTests(unittest.TestCase):
    def test_incomplete_or_inconsistent_selection_cannot_start(self) -> None:
        self.assertEqual(Form().missing().field, "cf")
        self.assertEqual(replace(EXAMPLE, work="").missing().field, "work")
        self.assertEqual(replace(EXAMPLE, reuse=True).missing().field, "run")
        self.assertEqual(replace(EXAMPLE, output="").missing().field, "output")
        self.assertEqual(replace(EXAMPLE, platform="").missing().field, "platform")
        self.assertIsNone(EXAMPLE.missing())

    def test_example_does_not_touch_the_machine(self) -> None:
        with (
            patch("pathlib.Path.open", side_effect=AssertionError),
            patch("pathlib.Path.stat", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
            patch("onec_context.gui_demo.time.sleep"),
        ):
            preview = demo_preview(EXAMPLE)
            self.assertIsNone(preview.issue)
            task = Build(EXAMPLE)
            result = task.run(demo_build)
            self.assertIsNone(result.issue)
            self.assertGreater(result.release.pages, 0)
            self.assertEqual(task.drain()[-1].phase, 2)
            self.assertEqual(task.drain(), [])

    def test_reuse_never_defaults_to_new_export(self) -> None:
        form = replace(EXAMPLE, reuse=True, run="", platform="")
        preview = demo_preview(form)
        self.assertEqual(preview.issue.field, "run")
        saved = replace(form, run=preview.runs[0].id)
        options = demo_preview(saved)
        selected = replace(saved, index=options.indexes[0])
        self.assertEqual(EXAMPLE.first_phase, 0)
        self.assertEqual(saved.first_phase, 1)
        self.assertEqual(selected.first_phase, 2)
        self.assertIsNone(demo_preview(selected).issue)
        self.assertIsNotNone(demo_preview(replace(selected, index="wrong")).issue)

    def test_cancel_is_cooperative_and_success_after_rename_wins(self) -> None:
        task = Build(EXAMPLE)
        task.progress.cancel()
        self.assertEqual(task.run(demo_build).issue.code, "CANCELLED")
        task = Build(EXAMPLE)

        def finish(build):
            with patch("onec_context.gui_demo.time.sleep"):
                release = demo_build(build)
            build.progress.cancel()
            return release

        self.assertIsNotNone(task.run(finish).release)

    def test_no_exception_text_or_private_detail_in_messages(self) -> None:
        for error in (Problem("INPUT_CHANGED", "SECRET"), OSError("SECRET"), ValueError("SECRET")):
            task = Build(EXAMPLE)

            def fail(build, error=error):
                build.progress.update("SECRET", step="check_inputs")
                raise error

            result = task.run(fail)
            self.assertIsInstance(result.issue, Issue)
            self.assertNotIn("SECRET", repr((result, task.drain())))

    def test_bounded_updates_do_not_drop_final_result(self) -> None:
        task = Build(EXAMPLE)
        for i in range(500):
            task.progress.update(step="markdown_cards", measures=Measures(i, "pages"))
        events = task.drain()
        self.assertLessEqual(len(events), 64)
        self.assertEqual(events[-1].pulse.measures.done, 499)
        self.assertEqual(duration(360001.7), "100:00:01")

    def test_cli_is_unchanged_and_metrics_reset_on_step(self) -> None:
        lines, updates = [], []
        progress = Progress(lines.append, interval=0, observe=updates.append)
        progress.update("16 стр.", step="markdown_cards", measures=Measures(16, "pages"))
        progress.update()
        progress.update(step="markdown_publish")
        self.assertIn("16 стр.", lines[1])
        self.assertEqual(updates[1].measures.done, 16)
        self.assertIsNone(updates[2].measures)
