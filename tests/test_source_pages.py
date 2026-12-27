"""Independent, physical-line comparison and chunk boundary tests on synthetic code."""

import re
import sqlite3
from contextlib import closing

from onec_context.guide import MODULE, Guide
from onec_context.index import open_index
from onec_context.pages import Book, targets
from onec_context.progress import Progress
from onec_context.source_pages import Source, SourceLayer, modules
from tests.markdown_sample import BODY, MarkdownCase


class SourceTests(MarkdownCase):
    def test_fragment_boundaries_do_not_change_pages_or_line_numbers(self) -> None:
        text = (
            "\r\n// testing\r\n&AtServer\nProcedure SpecLinenumber()\n"
            + "x" * 55000
            + "\r\n"
            + "🌟" * 80000
            + "\r// other\n\nEndProcedure\n"
            + "// more\n" * 14000
            + "Procedure SpecPartial()\r\n// tail"
        )
        self.prepare(text, paired=False)
        with open_index(self.work, self.snapshot.name, self.index.name) as sql:
            row = sql.execute(MODULE + " WHERE f.path=?", (BODY,)).fetchone()
            expected: list[str] = []
            for chunk in (65536, 1, 2001):
                root = self.out / str(chunk)
                root.mkdir(parents=True)
                db = self.enterContext(closing(sqlite3.connect(":memory:")))
                guide = Guide(sql, Book(root, db, Progress()))
                guide.prepare()
                source = Source(guide, row)
                for start in range(0, len(text), chunk):
                    source.feed(text[start : start + chunk])
                source.finish()
                spans = db.execute("SELECT first,last,path FROM spans ORDER BY part").fetchall()
                self.assertGreater(len(spans), 4)
                pages = []
                found: list[str] = []
                for first, last, name in spans:
                    body = (root / name).read_text("utf8")
                    pages.append(body)
                    list(targets(name, body))
                    numbers = []
                    for num, more, part in re.findall(r"^(\d+)(\+?) \| (.*)$", body, re.MULTILINE):
                        numbers.append(int(num))
                        if more:
                            found[-1] += part
                        else:
                            found.append(part)
                        self.assertEqual(len(found), int(num))
                    self.assertEqual((numbers[0], numbers[-1]), (first, last))
                self.assertEqual(found, text.splitlines())
                if expected:
                    self.assertEqual(pages, expected)
                expected = pages

    def test_verified_byte_stream_to_code_and_back(self) -> None:
        from onec_context.pipeline import open_snapshot

        self.prepare()
        self.out.mkdir()
        cache = self.enterContext(closing(sqlite3.connect(":memory:")))
        with open_index(self.work, self.snapshot.name, self.index.name) as sql:
            guide = Guide(sql, Book(self.out, cache, Progress()))
            guide.prepare()
            layers = {}

            def layer(name: str) -> SourceLayer:
                layers[name] = SourceLayer(guide, name)
                return layers[name]

            with open_snapshot(self.request, self.snapshot.name, Progress()) as snap:
                snap.inspect(layer)
                for sink in layers.values():
                    sink.finish()
            modules(guide)
            self.assertEqual(guide.counts["methods"], 6)
            self.assertEqual(guide.counts["method_bodies"], 6)
            for path in self.out.rglob("*.md"):
                list(targets(path.relative_to(self.out).as_posix(), path.read_text("utf8")))
