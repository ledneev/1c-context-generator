"""Synthetic end-to-end checks for the same coordinator used by the desktop window."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from onec_context import workflow
from onec_context.errors import Problem
from onec_context.gui_model import Build, Form
from onec_context.index import build_index
from onec_context.pipeline import export
from tests.markdown_sample import MarkdownCase
from tests.synthetic import MODULE


class WorkflowTests(MarkdownCase):
    def setUp(self) -> None:
        super().setUp()
        self.form = Form(
            cf=str(self.cf),
            cfe=str(self.cfe),
            work=str(self.work),
            output=str(self.out),
            platform=str(self.platform.exe),
        )

    def saved(self) -> Form:
        return replace(self.form, reuse=True, run=self.snapshot.name, index=self.index.name)

    def test_preview_has_no_side_effects_and_only_reads_bounded_files(self) -> None:
        result = workflow.preview(self.form)
        self.assertIsNone(result.issue)
        self.assertEqual(
            result.needed, (3 << 30) + 12 * (self.cf.stat().st_size + self.cfe.stat().st_size)
        )
        self.assertFalse(self.work.exists())
        self.assertFalse(self.out.exists())
        self.invoke.assert_not_called()
        self.prepare()
        self.select.reset_mock()
        with (
            patch("onec_context.pipeline.fingerprint", side_effect=AssertionError),
            patch("onec_context.index.fingerprint", side_effect=AssertionError),
            patch("onec_context.index.sqlite3.connect", side_effect=AssertionError),
            patch("onec_context.pipeline.inspect_tree", side_effect=AssertionError),
        ):
            result = workflow.preview(self.saved())
            self.assertIsNone(result.issue)
            self.assertEqual([r.id for r in result.runs], [self.snapshot.name])
            self.assertEqual(result.indexes, (self.index.name,))
            self.assertFalse(self.out.exists())
            self.select.assert_not_called()

    def test_no_export_on_invalid_input_or_destination(self) -> None:
        occupied = self.root / "other"
        occupied.mkdir()
        (occupied / "keep").write_text("keep")
        for field, value in (
            ("cf", str(self.cfe)),
            ("cfe", str(self.cf)),
            ("work", str(occupied)),
            ("output", str(occupied)),
            ("output", str(self.work / "nested")),
            ("output", str(self.work)),
            ("output", str(self.cf.parent)),
            ("output", str(self.root / ".git")),
            ("platform", ""),
        ):
            with self.subTest(field=field, value=value):
                form = replace(self.form, **{field: value})
                self.assertEqual(workflow.preview(form).issue.field, field)
                self.assertIsNotNone(Build(form).run(workflow.execute).issue)
        self.assertFalse(self.work.exists())
        self.invoke.assert_not_called()
        self.assertEqual((occupied / "keep").read_text(), "keep")

    def test_low_disk_blocks_preview_and_worker(self) -> None:
        with patch("onec_context.storage.free_bytes", return_value=2 << 30):
            self.assertEqual(workflow.preview(self.form).issue.code, "DISK")
            self.assertEqual(Build(self.form).run(workflow.execute).issue.code, "DISK")
        self.invoke.assert_not_called()

    def test_new_and_reused_releases_match_cli_and_preserve_inputs(self) -> None:
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO

        from onec_context.cli import main

        def inputs():
            return [(p.read_bytes(), p.stat().st_mtime_ns) for p in (self.cf, self.cfe)]

        def pages(root: Path):
            return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.md")}

        before = inputs()
        fresh = Build(self.form)
        new = fresh.run(workflow.execute)
        self.assertIsNone(new.issue)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual({e.phase for e in fresh.drain()}, {0, 1, 2})
        self.invoke.reset_mock()
        self.select.reset_mock()
        saved = replace(self.form, reuse=True, run=fresh.run_id, index=fresh.index_id)
        again = Build(saved)
        release = again.run(workflow.execute)
        self.assertIsNone(release.issue)
        self.assertEqual({e.phase for e in again.drain()}, {2})
        self.assertNotEqual(new.release.root, release.release.root)
        reference = pages(new.release.root)
        self.assertEqual(reference, pages(release.release.root))
        out = self.root / "cli-разметка"
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = main(
                [
                    "markdown",
                    "--cf",
                    str(self.cf),
                    "--cfe",
                    str(self.cfe),
                    "--work",
                    str(self.work),
                    "--run-id",
                    fresh.run_id,
                    "--index-id",
                    fresh.index_id,
                    "--output",
                    str(out),
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(reference, pages(next(out.glob("p*"))))
        reindex = Build(replace(saved, index=""))
        self.assertEqual(reference, pages(reindex.run(workflow.execute).release.root))
        self.assertEqual({e.phase for e in reindex.drain()}, {1, 2})
        self.assertNotEqual(reindex.index_id, fresh.index_id)
        self.select.assert_not_called()
        self.invoke.assert_not_called()
        self.assertEqual(inputs(), before)

    def test_only_cf_and_no_silent_fallback(self) -> None:
        setup = replace(self.form, cfe="")
        task = Build(setup)
        self.assertIsNone(task.run(workflow.execute).issue)
        self.assertEqual(len(self.calls), 3)
        self.invoke.reset_mock()
        self.select.reset_mock()
        saved = replace(setup, reuse=True, run=task.run_id, index=task.index_id)
        self.assertFalse(workflow.preview(saved).runs[0].paired)
        for bad in (
            replace(saved, run=""),
            replace(saved, run="../"),
            replace(saved, cfe=str(self.cfe)),
            replace(saved, index="i0000000000"),
        ):
            self.assertIsNotNone(Build(bad).run(workflow.execute).issue)
        self.invoke.assert_not_called()
        self.select.assert_not_called()

    def test_damaged_and_unfinished_runs_never_appear_as_usable(self) -> None:
        self.prepare()
        sealed = self.index / "complete.json"
        sealed.write_bytes(b"{}")
        self.assertFalse(workflow.preview(self.saved()).indexes)
        self.assertEqual(Build(self.saved()).run(workflow.execute).issue.code, "INDEX")
        (self.snapshot / "run.json").write_bytes(b"{}")
        outcome = workflow.preview(self.saved())
        self.assertFalse(outcome.runs)
        self.assertIsNotNone(outcome.issue)
        self.assertFalse(self.out.exists())

    def test_changed_original_and_tampered_tree_or_index(self) -> None:
        self.prepare()
        for path in (
            self.cf,
            self.cfe,
            self.snapshot / "base" / MODULE,
            self.index / "index.sqlite",
        ):
            with self.subTest(name=path.name):
                original = path.read_bytes()
                try:
                    path.write_bytes(b"!" + original[1:])
                    self.assertIsNone(workflow.preview(self.saved()).issue)
                    result = Build(self.saved()).run(workflow.execute)
                    self.assertIsNotNone(result.issue)
                    self.assertIsNone(result.release)
                finally:
                    path.write_bytes(original)
        self.assertFalse(list(self.out.glob("p*")))

    def test_select_indexes_by_run_only_and_exclude_wrong_schema(self) -> None:
        self.prepare()
        another = build_index(self.request, self.snapshot.name)
        other = export(self.request)
        foreign = build_index(self.request, other.name)
        preview = workflow.preview(self.saved())
        self.assertCountEqual(preview.indexes, (another.name, self.index.name))
        self.assertNotIn(foreign.name, preview.indexes)
        self.assertIsNotNone(workflow.preview(replace(self.saved(), index=foreign.name)).issue)
        seal = another / "complete.json"
        import json

        old = json.loads(seal.read_bytes())
        old.update(schema=1, tool_version="0.3.0")
        seal.write_text(json.dumps(old))
        self.assertEqual(workflow.preview(self.saved()).indexes, (self.index.name,))

    def test_reveal_accepts_only_known_local_files_in_a_final_release(self) -> None:
        release = Build(self.form).run(workflow.execute).release
        for name in ("index.md", "coverage.md"):
            self.assertEqual(workflow.release_file(release, name), release.root / name)
        for name in ("../index.md", "manifest.json", "x.cmd"):
            with self.assertRaises(Problem):
                workflow.release_file(release, name)
        pending = release.root.with_name(".building-" + release.root.name)
        pending.mkdir()
        (pending / "index.md").write_text("unfinished")
        with self.assertRaises(Problem):
            workflow.release_file(replace(release, root=pending), "index.md")
        (self.out / ".releases").write_bytes(b"other")
        with self.assertRaises(Problem):
            workflow.release_file(release, "index.md")

    def test_process_failure_keeps_journal_and_stops_before_index(self) -> None:
        self.invoke.side_effect = lambda *args: 1
        task = Build(self.form)
        result = task.run(workflow.execute)
        self.assertEqual(result.issue.code, "PROCESS")
        self.assertFalse(task.run_id)
        self.assertTrue(task.logs.is_dir())
        self.assertFalse(self.out.exists())

    def test_cancellation_in_each_phase_allows_reuse_of_complete_steps_only(self) -> None:
        for phase in range(3):
            with self.subTest(phase=phase):
                task = Build(self.form)
                old = task.begin

                def cancel(stage, old=old, phase=phase, task=task):
                    old(stage)
                    if stage == phase:
                        task.progress.cancel()

                with patch.object(task, "begin", side_effect=cancel):
                    result = task.run(workflow.execute)
                self.assertEqual(result.issue.code, "CANCELLED")
                self.assertEqual(bool(task.run_id), phase >= 1)
                self.assertEqual(bool(task.index_id), phase >= 2)
                self.assertFalse(self.out.exists())
