"""Sealing, safety and offline reproducibility of the private database."""

import hashlib
import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from onec_context.errors import Problem
from onec_context.index import build_index, open_index
from onec_context.pipeline import export
from onec_context.progress import Progress
from tests.synthetic import MODULE, Sandbox, add_metadata, make_tree


class IndexTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.simulate()

        def metadata(root: Path, extension: bool) -> None:
            make_tree(root, extension)
            add_metadata(root)

        self.enterContext(patch("tests.synthetic.make_tree", side_effect=metadata))
        self.run_dir = export(self.request)
        self.run_id = self.run_dir.name
        self.select.reset_mock()
        self.invoke.reset_mock()

    def build(self, progress: Progress | None = None) -> Path:
        return build_index(self.request, self.run_id, progress)

    def test_two_builds_same_database_without_designer(self) -> None:
        before = {
            p: p.read_bytes()
            for p in (
                self.cf,
                self.cfe,
                self.run_dir / "run.json",
                self.run_dir / "complete.sha256",
            )
        }
        first, second = self.build(), self.build()
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.run_dir)
        self.assertEqual(
            (first / "index.sqlite").read_bytes(), (second / "index.sqlite").read_bytes()
        )
        self.assertTrue(all(path.read_bytes() == value for path, value in before.items()))
        with open_index(self.work, self.run_id, first.name) as sql:
            self.assertEqual(sql.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(sql.execute("SELECT count(*) FROM sources").fetchone()[0], 2)
            self.assertEqual(
                sql.execute("SELECT input_sha256 FROM sources WHERE layer='base'").fetchone()[0],
                hashlib.sha256(self.cf.read_bytes()).hexdigest(),
            )
            with self.assertRaises(sqlite3.OperationalError):
                sql.execute("DELETE FROM objects")
        self.select.assert_not_called()
        self.invoke.assert_not_called()

    def test_base_only_is_independent_of_an_extension(self) -> None:
        only = replace(self.request, cfe=None)
        root = export(only)
        result = build_index(only, root.name)
        with open_index(self.work, root.name, result.name) as sql:
            self.assertEqual([r[0] for r in sql.execute("SELECT layer FROM sources")], ["base"])
        with self.assertRaisesRegex(Problem, "MANIFEST"):
            build_index(only, self.run_id)

    def test_bad_original_or_edited_tree_cannot_replace_previous_result(self) -> None:
        first = self.build()
        for path in (self.cf, self.cfe, self.run_dir / "extension" / MODULE):
            data = path.read_bytes()
            path.write_bytes(b"synthetic new file")
            with self.assertRaises(Problem):
                self.build()
            path.write_bytes(data)
        self.assertEqual(list(self.run_dir.glob("i*/complete.json")), [first / "complete.json"])
        with open_index(self.work, self.run_id, first.name) as sql:
            self.assertGreater(sql.execute("SELECT count(*) FROM objects").fetchone()[0], 0)

    def test_corrupt_xml_and_unknown_format_never_sealed(self) -> None:
        path = self.run_dir / "base/Catalogs/SpecCatalog.xml"
        data = path.read_bytes()
        for broken in (
            b"<Bad>",
            data.replace(b"2.20", b"8.88"),
            b"<!DOCTYPE x><x/>",
            b'<?xml version="1.0" encoding="synthetic-wrong"?><r/>',
        ):
            path.write_bytes(broken)
            with self.assertRaises(Problem):
                self.build()
        self.assertFalse(list(self.run_dir.glob("i*/complete.json")))

    def test_cancellation_and_low_space(self) -> None:
        with (
            patch("onec_context.storage.free_bytes", return_value=1),
            self.assertRaisesRegex(Problem, "DISK"),
        ):
            self.build()

        def cancellation(step: str) -> Progress:

            def stop(line: str) -> None:
                if step in line:
                    progress.cancel()

            progress = Progress(stop, interval=0)
            return progress

        for step in ("verify_base", "index_owners", "index_check", "seal_index"):
            with self.subTest(step=step), self.assertRaisesRegex(Problem, "CANCELLED"):
                self.build(cancellation(step))
        self.assertFalse(list(self.run_dir.glob("i*/complete.json")))

    def test_corrupted_seal_or_database_rejected(self) -> None:
        result = self.build()
        for path in (result / "complete.json", result / "index.sqlite", self.run_dir / "run.json"):
            data = path.read_bytes()
            path.write_bytes(data + b"!")
            with self.assertRaises(Problem), open_index(self.work, self.run_id, result.name):
                self.fail("Unverified database reached the reader")
            path.write_bytes(data)

    def test_long_sql_can_be_cancelled(self) -> None:
        result = self.build()
        progress = Progress()
        with (
            self.assertRaisesRegex(Problem, "CANCELLED"),
            open_index(self.work, self.run_id, result.name, progress) as sql,
        ):
            progress.cancel()
            sql.execute("""
                WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<30000)
                SELECT sum(n) FROM seq
            """).fetchone()

    def test_database_with_another_hard_link_is_refused(self) -> None:
        result = self.build()
        backup = self.root / "private-copy.sqlite"
        backup.hardlink_to(result / "index.sqlite")
        with (
            self.assertRaisesRegex(Problem, "INDEX"),
            open_index(self.work, self.run_id, result.name),
        ):
            self.fail("unexpected hard link")
        self.assertTrue(backup.is_file())

    def test_repeated_builds_do_not_depend_on_run_path_or_time(self) -> None:
        result = self.build()
        moved = replace(self.request, work=self.root / "Папка 100% #2")
        other = export(moved)
        folder = build_index(moved, other.name)
        self.assertNotEqual(self.run_id, other.name)
        self.assertEqual(
            (result / "index.sqlite").read_bytes(), (folder / "index.sqlite").read_bytes()
        )
        with open_index(moved.work, other.name, folder.name) as sql:
            self.assertEqual(sql.execute("SELECT count(*) FROM objects").fetchone()[0], 20)

    def test_change_during_final_input_checks_cannot_seal(self) -> None:
        def mutate(line: str) -> None:
            if "check_inputs" in line:
                self.cf.write_bytes(b"changed")

        with self.assertRaisesRegex(Problem, "INPUT_CHANGED"):
            self.build(Progress(mutate))
        self.assertFalse(list(self.run_dir.glob("i*/complete.json")))

    def test_untrusted_path_and_existing_files(self) -> None:
        result = self.build()
        before = (result / "index.sqlite").read_bytes()
        with (
            patch("onec_context.index.secrets.token_hex", return_value=result.name[1:]),
            self.assertRaises(FileExistsError),
        ):
            self.build()
        self.assertEqual((result / "index.sqlite").read_bytes(), before)
        for key in ("../base", "i0000000000/../base", self.run_id, "ib"):
            with self.assertRaisesRegex(Problem, "PATH"), open_index(self.work, self.run_id, key):
                self.fail("bad id")
        (result / "index.sqlite-wal").write_bytes(b"foreign")
        with self.assertRaises(Problem), open_index(self.work, self.run_id, result.name):
            self.fail("unexpected sidecar")

    def test_sql_failure_gives_safe_error_without_a_seal(self) -> None:
        with patch(
            "onec_context.index.sqlite3.connect",
            side_effect=sqlite3.OperationalError("sensitive path"),
        ):
            with self.assertRaisesRegex(Problem, "SQLITE") as failure:
                self.build()
            self.assertNotIn("sensitive", str(failure.exception))
            self.assertFalse(list(self.run_dir.glob("i*/complete.json")))
