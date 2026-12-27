"""Checks on the final Markdown bytes, independent of any configuration."""

import sqlite3
import sys
from contextlib import closing
from unittest.mock import patch

from onec_context.errors import Problem
from onec_context.pages import MAX_PAGE, Book, Pager, data, link, targets, values
from onec_context.progress import Progress
from tests.synthetic import Sandbox


class PageTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.out = self.root / "Малая выдача"
        self.out.mkdir()
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.book = Book(self.out, self.db, Progress())

    def test_strict_links_and_inert_contents(self) -> None:
        src = "modules/fe/m1.md"
        text = (
            "# Заголовок\n\n"
            + link(src, "index.md", "Начало")
            + "\n"
            + data("\n`[обман](missing.md)` <img src=x>")
            + "\n"
            + "```text\n12 | ``` ![x](../../missing.md)\n```\n"
        )
        self.assertIn("[Начало](../../index.md)", text)
        self.assertEqual(list(targets(src, text)), ["index.md"])
        for bad in (
            "[bad](../escape.md)",
            "[bad](//invalid.test/x)",
            "[bad](#frag)",
            "[bad](https://invalid.test)",
            "[bad](x.md?name)",
            "![bad](x.md)",
            "<img>",
            "[bad](x%2emd)",
            "[bad](x.md\\x)",
            "```text\n```\n![bad](x.md)",
            "https://invalid.test",
            "`unclosed",
            "```text\nmissing fence\n",
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(Problem, "MARKDOWN"):
                list(targets("index.md", "# Тест\n\n" + bad + "\n"))

    def test_utf8_budget_large_value_and_chained_continuations(self) -> None:
        sample = "😀ё" * 55000
        series = Pager(self.book, "index.md", "Длинное поле")
        for item in values("Значение", sample):
            series.add(item)
        series.finish()
        self.book.verify()
        paths = sorted(self.out.glob("*.md"))
        self.assertGreater(len(paths), 4)
        self.assertEqual(sum(p.read_text("utf8").count("😀") for p in paths), 55000)
        for p in paths:
            self.assertLessEqual(p.stat().st_size, MAX_PAGE)
            text = p.read_text("utf8")
            self.assertIn("Длинное поле", text)
            self.assertIn("Часть", text)
            self.assertTrue(list(targets(p.name, text)))

    def test_reject_unsafe_names_and_collisions_before_overwrite(self) -> None:
        for path in (
            "../x.md",
            "x../test.md",
            "CON.md",
            "con.md",
            "NUL/x.md",
            "com1.md",
            "/link.md",
            "a/.md",
            "a//b.md",
            "A.md",
            "x.html",
            "Моё имя.md",
            "x.md:stream",
        ):
            with self.subTest(path=path), self.assertRaisesRegex(Problem, "MARKDOWN"):
                self.book.write(path, b"# Test\n")
        self.book.write("index.md", b"# First\n")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.write("index.md", b"# Second\n")
        self.assertEqual((self.out / "index.md").read_bytes(), b"# First\n")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.write("huge.md", b"# " + b"a" * MAX_PAGE)

    def test_reject_orphans_even_in_a_cycle(self) -> None:
        self.book.write("index.md", b"# Entry\n")
        self.book.write("a.md", b"# A\n\n[next](b.md)\n")
        self.book.write("b.md", b"# B\n\n[next](a.md)\n")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.verify()

    def test_reject_broken_link(self) -> None:
        self.book.write("index.md", b"# Entry\n\n[next](b.md)\n")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.verify()

    def test_bad_utf8_is_rejected_before_publication(self) -> None:
        with self.assertRaisesRegex(Problem, "UTF-8"):
            self.book.write("index.md", b"# bad\xff\n")
        self.assertFalse((self.out / "index.md").exists())

    def test_reject_truncated_or_foreign_file(self) -> None:
        self.book.write("index.md", b"# Entry\n")
        extra = self.out / "notes.md"
        extra.write_bytes(b"# Stranger\n")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.verify()
        extra.unlink()
        (self.out / "index.md").write_bytes(b"# Other\n")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.verify()

    def test_reject_foreign_hard_link(self) -> None:
        self.book.write("index.md", b"# Entry\n")
        (self.root / "out.md").hardlink_to(self.out / "index.md")
        with self.assertRaisesRegex(Problem, "MARKDOWN"):
            self.book.verify()

    def test_reject_symlink_before_writing(self) -> None:
        folder = self.out / "base"
        target = self.root / "Другой каталог"
        target.mkdir()
        try:
            folder.symlink_to(target, target_is_directory=True)
        except OSError:
            # A directory junction also exercises an actual reparse point on Windows
            # when the account lacks the privilege to create symbolic links.
            if sys.platform != "win32":
                raise
            import _winapi

            _winapi.CreateJunction(str(target), str(folder))
        with self.assertRaisesRegex(Problem, "MARKDOWN|PATH"):
            self.book.write("base/x.md", b"# Bad\n")
        self.assertEqual(list(target.iterdir()), [])

    def test_no_absolute_path_control_or_line_break_in_data(self) -> None:
        text = data("`\n\t\u202e" + "Z" + ":\\tmp\\other" + "\x00" + "\\\\server\\dir")
        for bad in ("\n", "\t", "\u202e", "\0", ":\\", "\\\\server"):
            self.assertNotIn(bad, text)
        self.assertEqual(text.count("`"), 2)

    def test_check_newly_created_subdirectories(self) -> None:
        self.book.write("base/aa/x.md", b"# First\n")
        directory = self.out / "base/aa"
        changed = directory.rename(self.out / "saved")
        directory.mkdir()
        with self.assertRaisesRegex(Problem, "MARKDOWN|OWNER"):
            self.book.write("base/aa/y.md", b"# Ignored\n")
        self.assertTrue((changed / "x.md").is_file())
        self.assertFalse((directory / "y.md").exists())

    def test_interrupt_verification(self) -> None:
        self.book.write("index.md", b"# Entry\n")
        self.book.progress.cancel()
        with self.assertRaisesRegex(Problem, "CANCELLED"):
            self.book.verify()

    def test_sql_poll_keeps_latest_page_count_until_next_phase(self) -> None:
        messages: list[str] = []
        with patch("onec_context.progress.time.monotonic", return_value=1) as now:
            progress = Progress(messages.append, interval=10)
            progress.update(step="markdown_cards")
            progress.update("256 стр.")
            self.assertEqual(len(messages), 1)
            now.return_value = 12
            progress.update()
            self.assertIn("256 стр.", messages[-1])
            progress.update(step="markdown_coverage")
            self.assertNotIn("256", messages[-1])
