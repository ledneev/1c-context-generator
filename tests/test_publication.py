"""Negative acceptance at the publication boundary."""

import _thread
import json
import signal
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from onec_context.cli import main
from onec_context.errors import Problem
from onec_context.markdown import Release, build_markdown
from onec_context.pages import Book
from onec_context.progress import Progress
from tests.markdown_sample import BODY, MarkdownCase


class PublicationTests(MarkdownCase):
    def setUp(self) -> None:
        super().setUp()
        self.prepare()

    def build(self, progress: Progress | None = None, *, output: Path | None = None) -> Release:
        return build_markdown(
            self.request,
            self.snapshot.name,
            self.index.name,
            self.out if output is None else output,
            progress,
        )

    def cli(self, *extra: str) -> tuple[int, str, str]:
        result, error = StringIO(), StringIO()
        with redirect_stdout(result), redirect_stderr(error):
            code = main(
                [
                    "markdown",
                    "--work",
                    str(self.work),
                    "--cf",
                    str(self.cf),
                    "--cfe",
                    str(self.cfe),
                    "--run-id",
                    self.snapshot.name,
                    "--index-id",
                    self.index.name,
                    "--output",
                    str(self.out),
                    *extra,
                ]
            )
        return code, result.getvalue(), error.getvalue()

    def test_cli_and_journal_hide_input_names(self) -> None:
        code, text, error = self.cli()
        self.assertEqual(code, 0, error)
        for word in ("release_id=", "pages=", "markdown_bytes=", "seconds="):
            self.assertIn(word, text)
        self.assertIn("markdown_publish", error)
        for secret in ("SpecCatalog", str(self.root), self.cf.name, self.cfe.name):
            self.assertNotIn(secret, text + error)
        ident = text.split("release_id=")[1].split()[0]
        self.assertTrue((self.out / ident / "index.md").is_file())
        log = json.loads((self.snapshot / ident / "status.json").read_text("utf8"))
        self.assertEqual(log["status"], "verified")
        self.assertEqual(log["index_id"], self.index.name)
        self.select.assert_not_called()
        self.invoke.assert_not_called()
        with self.assertRaises(SystemExit):
            self.cli("--platform", "bad")
        with self.assertRaises(SystemExit):
            self.cli("--output", "a")

    def test_changed_files_never_replace_previous_release(self) -> None:
        first = self.build()
        before = {p: p.read_bytes() for p in first.root.rglob("*.md")}
        for path in (
            self.cf,
            self.cfe,
            self.snapshot / "base" / BODY,
            self.snapshot / "extension" / BODY,
            self.index / "complete.json",
            self.index / "index.sqlite",
        ):
            body = path.read_bytes()
            try:
                path.write_bytes(body + b"!")
                code, out, err = self.cli()
                self.assertEqual(code, 1)
                self.assertNotIn("OK", out)
                self.assertNotIn("Traceback", err)
                self.assertNotIn(str(path), err)
            finally:
                path.write_bytes(body)
        self.assertEqual(list(self.out.glob("p*")), [first.root])
        self.assertEqual(before, {p: p.read_bytes() for p in first.root.rglob("*.md")})

    def test_old_compatible_and_unsupported_index_versions(self) -> None:
        path = self.index / "complete.json"
        seal = json.loads(path.read_text("utf8"))
        seal["tool_version"] = "0.4.0"
        path.write_text(json.dumps(seal), encoding="utf8")
        self.build()
        seal["tool_version"] = "9.0.0"
        path.write_text(json.dumps(seal), encoding="utf8")
        with self.assertRaisesRegex(Problem, "INDEX"):
            self.build()
        self.assertEqual(len(list(self.out.glob("p*"))), 1)

    def test_cancel_before_commit_and_other_phases(self) -> None:
        def cancellation(name: str) -> Progress:
            def stop(msg: str) -> None:
                if name in msg:
                    progress.cancel()

            progress = Progress(stop)
            return progress

        original = self.build()
        for step in (
            "markdown_addresses",
            "verify_base",
            "markdown_modules",
            "markdown_cards",
            "markdown_directories",
            "markdown_verify",
            "markdown_reachability",
            "markdown_publish",
        ):
            with self.subTest(step=step), self.assertRaisesRegex(Problem, "CANCELLED"):
                self.build(cancellation(step))
        self.assertEqual(list(self.out.glob("p*")), [original.root])
        states = [
            json.loads(p.read_text("utf8"))["status"] for p in self.snapshot.glob("p*/status.json")
        ]
        self.assertEqual(states.count("verified"), 1)
        self.assertEqual(states.count("cancelled"), 8)

    def test_report_lost_page_or_content_before_publication(self) -> None:
        def change(msg: str) -> None:
            if "markdown_verify" in msg:
                entry = next(self.out.glob(".building-*/index.md"))
                entry.write_bytes(entry.read_bytes() + b"changed")

        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.build(Progress(change))
        self.assertFalse(list(self.out.glob("p*")))

    def test_cli_sigint_during_final_read_and_retry(self) -> None:
        original = self.build()
        previous = signal.getsignal(signal.SIGINT)
        tick = Book._tick

        def interrupt(book: Book, count: int) -> None:
            if book.progress.step == "markdown_publish" and count == 5:
                # Dispatch only to this interpreter, never to the process group.
                _thread.interrupt_main(signal.SIGINT)
            tick(book, count)

        with patch.object(Book, "_tick", interrupt):
            code, out, error = self.cli()
        self.assertEqual(code, 130)
        self.assertNotIn("OK", out)
        self.assertIn("CANCELLED", error)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        self.assertEqual(list(self.out.glob("p*")), [original.root])
        (pending,) = self.out.glob(".building-*")
        journal = self.snapshot / pending.name.removeprefix(".building-") / "status.json"
        state = json.loads(journal.read_text("utf8"))
        self.assertEqual((state["status"], state["step"]), ("cancelled", "markdown_publish"))
        self.assertEqual(self.cli()[0], 0)
        self.assertEqual(len(list(self.out.glob("p*"))), 2)

    def test_missing_cards_cannot_pass_even_if_no_file_created(self) -> None:
        with patch("onec_context.cards.cards"), self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.build()
        self.assertFalse(list(self.out.glob("p*")))

    def test_index_seal_changed_while_rendering(self) -> None:
        def change(msg: str) -> None:
            if "recheck_index" in msg:
                (self.index / "complete.json").write_bytes(b"{}")

        with self.assertRaisesRegex(Problem, "INDEX"):
            self.build(Progress(change))
        self.assertFalse(list(self.out.glob("p*")))

    def test_entry_collision_at_last_boundary_preserves_foreign_file(self) -> None:
        def occupy(msg: str) -> None:
            if "markdown_publish" in msg:
                token = next(self.out.glob(".building-*")).name.removeprefix(".building-")
                (self.out / token).mkdir()
                (self.out / token / "keep").write_text("mine")

        with self.assertRaisesRegex(Problem, "OUTPUT"):
            self.build(Progress(occupy))
        self.assertEqual(next(self.out.glob("p*/keep")).read_text(), "mine")
        self.assertFalse(list(self.out.glob("p*/index.md")))

    def test_change_at_publish_boundary_cannot_introduce_a_foreign_file(self) -> None:
        def inject(line: str) -> None:
            if "markdown_publish" in line:
                root = next(self.out.glob(".building-*"))
                (root / "unexpected.txt").write_text("unrelated", encoding="utf8")

        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.build(Progress(inject))
        self.assertFalse(list(self.out.glob("p*")))

    def test_page_replacement_during_reachability_is_caught(self) -> None:
        def inject(line: str) -> None:
            if "markdown_reachability" in line:
                index = next(self.out.glob(".building-*/index.md"))
                raw = index.read_bytes()
                index.write_bytes(raw.replace(b"index", b"other", 1))

        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.build(Progress(inject))
        self.assertFalse(list(self.out.glob("p*")))

    def test_output_must_be_separate_short_and_owned(self) -> None:
        folder = self.root / "foreign"
        folder.mkdir()
        (folder / "keep").write_bytes(b"data")
        for p in (
            self.root,
            self.cf.parent,
            self.cfe.parent / "sub",
            self.work,
            self.snapshot,
            self.snapshot / "base" / "output",
            self.out / ".." / "escape",
            self.root / "aux",
            self.root / (".long-" + "x" * 125),
            folder,
        ):
            with self.subTest(path=p.name), self.assertRaisesRegex(Problem, "PATH|OUTPUT"):
                self.build(output=p)
        self.assertEqual((folder / "keep").read_bytes(), b"data")
        release = self.build()
        with self.assertRaisesRegex(Problem, "PATH"):
            self.build(output=release.root / "nested")
        (self.out / ".releases").write_bytes(b"foreign")
        with self.assertRaisesRegex(Problem, "OUTPUT"):
            self.build()

    def test_private_status_and_no_output_when_space_is_exhausted(self) -> None:
        with (
            patch("onec_context.storage.free_bytes", return_value=0),
            self.assertRaisesRegex(Problem, "DISK"),
        ):
            self.build()
        self.assertFalse(self.out.exists())

        def low(msg: str) -> None:
            if "markdown_publish" in msg:
                free.return_value = 0

        with (
            patch("onec_context.storage.free_bytes", return_value=100 << 30) as free,
            self.assertRaisesRegex(Problem, "DISK"),
        ):
            self.build(Progress(low))
        self.assertFalse(list(self.out.glob("p*")))
        info = json.loads(next(self.snapshot.glob("p*/status.json")).read_text("utf8"))
        self.assertEqual((info["status"], info["error"]), ("failed", "DISK"))
