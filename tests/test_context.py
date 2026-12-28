"""Graph and publication tests. No real configurations, shell or Designer."""

import hashlib
import io
import os
import random
import sqlite3
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from onec_context import context
from onec_context.cli import main
from onec_context.context_pack import Selection, estimate
from onec_context.context_source import Bodies, CheckedFile, open_library
from onec_context.errors import Problem
from onec_context.progress import Progress
from tests.markdown_sample import BODY, MarkdownCase, sample
from tests.synthetic import MODULE, OBJECT
from tests.test_modules import write

BASE = f"""Процедура Начало(Знач Сумма, Итог) Экспорт
    Помощь();
    {OBJECT.lower()}.Расчет();
    Документы.SpecDocument.ПустаяСсылка();
    Выполнить("НеБрать()");
КонецПроцедуры
Процедура Помощь()
    Дальше();
КонецПроцедуры
Процедура Дальше()
    Помощь();
КонецПроцедуры
Процедура Лишняя()
    // НЕ ДЛЯ ПАКЕТА
КонецПроцедуры"""
EXT = """&После("Начало")
Процедура Расш_После(Знач Сумма, Итог)
    Итог = Итог * 0.9;
КонецПроцедуры"""
COMMON = """Процедура Расчет() Экспорт
    Вложенный();
КонецПроцедуры
Процедура Вложенный()
    // только второй уровень
КонецПроцедуры"""


def tree(root: Path, extension: bool, base: str, ext: str) -> None:
    sample(root, extension, base, ext)
    if not extension:
        write(root / MODULE, COMMON)


class GraphCase(MarkdownCase):
    def make(self, base: str = BASE, ext: str = EXT, paired: bool = True) -> None:
        with patch("tests.markdown_sample.sample", side_effect=tree):
            self.prepare(base, ext, paired=paired)
        self.lib = open_library(self.request, self.snapshot.name, self.index.name)
        self.module = next(
            x.id for x in self.lib.modules if "SpecCatalog" in x.title and "Основа" in x.title
        )
        self.method = self.lib.methods(self.module, Progress())[0].id
        self.options = Selection(self.module, self.method)

    def draft(self, **kwargs):
        return context.preview(self.lib, replace(self.options, **kwargs))


class Traversal(GraphCase):
    def test_receiver_parameter_is_not_resolved_as_common_module(self) -> None:
        self.make(
            f"Процедура Старт({OBJECT})\n    {OBJECT}.Расчет();\nКонецПроцедуры", paired=False
        )
        for mid in (None, self.method):
            result = self.draft(method=mid)
            self.assertEqual(len(result.files), 1)
            self.assertIn("динамический", result.packet.text)
            self.assertNotIn("Процедура Расчет", result.packet.text)

    def test_cr_and_code_fences_in_question_cannot_end_the_block(self) -> None:
        self.make()
        text = self.draft(question="текст\r```\r<img src='test'>\r```").packet.text
        self.assertIn("````text\nтекст\n```\n<img src='test'>\n```\n````", text)
        self.assertNotIn("\r", text)

    def test_depth_zero_with_and_without_changes_both_directions(self) -> None:
        self.make()
        with patch("onec_context.pipeline.inspect_tree", side_effect=AssertionError):
            zero = self.draft(depth=0)
        self.assertEqual(len(zero.files), 2)
        self.assertEqual([x.depth for x in zero.packet.blocks], [0, 0])
        self.assertIn('&После("Начало")', zero.packet.text)
        self.assertIn("глубина", zero.packet.text)
        self.assertNotIn("Процедура Помощь", zero.packet.text)
        self.assertNotIn("НЕ ДЛЯ ПАКЕТА", zero.packet.text)
        one = self.draft(depth=0, changes=False)
        self.assertEqual(len(one.files), 1)
        self.assertNotIn("Расш_После", one.packet.text)
        ext = next(
            x.id for x in self.lib.modules if "SpecCatalog" in x.title and "Расширение" in x.title
        )
        rev = self.draft(depth=0, module=ext, method=self.lib.methods(ext, Progress())[0].id)
        self.assertIn("Процедура Начало", rev.packet.text)
        self.assertEqual(len(rev.packet.blocks), 2)

    def test_bfs_casefold_cross_module_metadata_cycles_and_cache(self) -> None:
        self.make()
        first = self.draft(depth=1)
        self.assertIn("Процедура Расчет()", first.packet.text)
        self.assertIn("Процедура Помощь()", first.packet.text)
        self.assertIn("Attribute.SpecField", first.packet.text)
        self.assertIn("Document.SpecDocument", first.packet.text)
        self.assertNotIn("Процедура Вложенный", first.packet.text)
        self.assertIn("динамический", first.packet.text)
        self.assertNotIn("вызов НеБрать", first.packet.text)
        full = self.draft(depth=None)
        self.assertEqual(full.packet.text.count("Процедура Помощь()"), 1)
        self.assertIn("только второй уровень", full.packet.text)
        self.assertEqual(len(full.files), 3)
        self.assertTrue(any(a > b for a, b, _ in full.packet.edges))
        with patch("onec_context.calls.scan", side_effect=AssertionError):
            again = self.draft(depth=None)
        self.assertGreater(again.packet.hits, 0)
        self.assertEqual(again.packet.text, full.packet.text)
        self.assertFalse(self.invoke.called)
        self.assertFalse(self.select.called)

    def test_whole_module_top_level_and_flags(self) -> None:
        self.make(BASE + "\n// Конец файла\nЗапуск();", paired=False)
        full = self.draft(method=None, metadata=False)
        self.assertIn("Запуск();", full.packet.text)
        self.assertEqual(full.packet.text.count("Процедура Помощь()"), 1)
        self.assertIn("только второй уровень", full.packet.text)
        self.assertNotIn("Attribute.SpecField", full.packet.text)
        self.assertEqual(len(self.draft(calls=False, metadata=False).packet.blocks), 1)

    def test_conflicts_ambiguity_and_receiver_are_explicit(self) -> None:
        self.make(
            BASE + "\nProcedure Помощь()\nEndProcedure",
            EXT.replace("Знач Сумма", "Сумма"),
        )
        result = self.draft().packet
        self.assertNotIn("Расш_После", result.text)
        self.assertNotIn("Процедура Помощь", result.text)
        self.assertIn("conflict", result.text)
        self.assertIn("несколько объявлений", result.text)
        self.assertIn("нет однозначного текстового модуля", result.text)

    def test_manager_method_and_non_export(self) -> None:
        def custom(folder: Path, extension: bool, base: str, ext: str) -> None:
            tree(folder, extension, base, ext)
            write(folder / "Catalogs/SpecCatalog/Ext/ManagerModule.bsl", COMMON)

        code = (
            "Процедура Старт()\nСправочники.SpecCatalog.Расчет();\n"
            "Catalogs.SpecCatalog.Вложенный();\nКонецПроцедуры"
        )
        with patch("tests.markdown_sample.sample", side_effect=custom):
            self.prepare(code, paired=False)
        lib = open_library(self.request, self.snapshot.name, self.index.name)
        mid = next(x.id for x in lib.modules if "Объект" in x.title)
        p = context.preview(lib, Selection(mid, depth=1)).packet
        self.assertIn("Процедура Расчет", p.text)
        self.assertNotIn("Процедура Вложенный", p.text)
        self.assertIn("без Экспорт", p.text)

    def test_budget_respects_whole_blocks_and_escaped_fences(self) -> None:
        self.make(BASE.replace("Дальше();", "//" + "а" * 5000))
        draft = self.draft(tokens=1000, question="```\n![image](https://example.invalid)\n```")
        text = draft.packet.text
        self.assertLessEqual(estimate(text), 1000)
        self.assertIn("бюджет", text)
        self.assertIn("````text", text)
        self.assertIn("КонецПроцедуры", text)
        self.assertNotIn("а" * 30, text)
        with self.assertRaisesRegex(Problem, "BUDGET"):
            self.draft(tokens=1000, method=None)
        with self.assertRaisesRegex(Problem, "SELECTION"):
            self.draft(depth=-1)
        with self.assertRaisesRegex(Problem, "NO_CODE"):
            self.draft(method=9999999)

    def test_bad_cache_row_is_discarded(self) -> None:
        self.make()
        draft = self.draft()
        path = self.snapshot / "graph-v1/hints.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE hints SET payload=x'02'")
            db.commit()
        repaired = self.draft()
        self.assertEqual(repaired.packet.hits, 0)
        self.assertEqual(repaired.packet.text, draft.packet.text)

    def test_unrelated_or_unsafe_cache_not_modified(self) -> None:
        self.make()
        folder = self.snapshot / "graph-v1"
        folder.mkdir()
        target = folder / "hints.sqlite"
        target.write_bytes(b"belongs to someone else")
        self.assertTrue(self.draft().packet.text)
        self.assertEqual(target.read_bytes(), b"belongs to someone else")
        self.assertEqual(list(folder.iterdir()), [target])


class Publication(GraphCase):
    def test_fragment_offsets_match_whole_stream_for_unicode_and_line_breaks(self) -> None:
        rng = random.Random(72)
        folder = self.root / "base"
        folder.mkdir()
        original = (
            "".join(
                ("Юникод🙂" * rng.randrange(0, 8)) + rng.choice(["\r", "\r\n", "\n"])
                for _ in range(120)
            )
            + "Конец"
        )
        raw = original.encode("utf-8-sig")
        (folder / "test.bsl").write_bytes(raw)
        expected = original.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        file = CheckedFile("base", "test.bsl", len(raw), hashlib.sha256(raw).hexdigest())
        with patch("onec_context.context_source._CHUNK", 37):
            pool = Bodies(self.root, Progress())
            for _ in range(50):
                a = rng.randrange(1, len(expected) + 1)
                b = rng.randrange(a, len(expected) + 1)
                self.assertEqual(pool.read(file, a, b), "\n".join(expected[a - 1 : b]))
            with self.assertRaisesRegex(Problem, "INTEGRITY"):
                pool.read(file, 1, len(expected) + 1)

    def test_second_range_is_verified_even_after_eviction_and_restored_mtime(self) -> None:
        folder = self.root / "base"
        folder.mkdir()
        path = folder / "test.bsl"
        raw = b"abc\n" * 200
        path.write_bytes(raw)
        file = CheckedFile("base", "test.bsl", len(raw), hashlib.sha256(raw).hexdigest())
        with patch("onec_context.context_source._CHUNK", 13):
            pool = Bodies(self.root, Progress())
            self.assertEqual(pool.read(file, 1, 1), "abc")
            self.assertEqual(pool.read(file, 1, 1), "abc")
            self.assertEqual(pool.bytes_read, len(raw))
            st = path.stat()
            path.write_bytes(raw[:-4] + b"xyz\n")
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            with self.assertRaisesRegex(Problem, "INTEGRITY"):
                pool.read(file, 200, 200)

    def test_cli_writes_only_the_chosen_method_no_code_in_diagnostics(self) -> None:
        self.make()
        args = [
            "context",
            "--cf",
            str(self.cf),
            "--cfe",
            str(self.cfe),
            "--work",
            str(self.work),
            "--run-id",
            self.lib.run,
            "--index-id",
            self.lib.index_id,
            "--output",
            str(self.out),
            "--module-id",
            str(self.module),
            "--method-id",
            str(self.method),
            "--no-changes",
            "--depth",
            "0",
            "--tokens",
            "4000",
            "--question-stdin",
        ]
        log = io.StringIO()
        stream = io.TextIOWrapper(io.BytesIO("Проверить итог".encode()))
        with patch("sys.stdin", stream), redirect_stdout(log), redirect_stderr(log):
            self.assertEqual(main(args), 0)
        self.assertIn("blocks=1", log.getvalue())
        self.assertNotIn("Проверить итог", log.getvalue())
        self.assertNotIn("Начало", log.getvalue())
        raw = next(self.out.glob("c*/CONTEXT.md")).read_text("utf8")
        self.assertIn("Проверить итог", raw)
        self.assertNotIn("Расш_После", raw)

    def test_index_replacement_prevents_publish(self) -> None:
        self.make()
        draft = self.draft()
        with (self.index / "index.sqlite").open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaises(Problem):
            context.publish(draft, self.out)
        self.assertFalse(self.out.exists())

    def test_preview_has_no_release_publish_is_private_repeatable_and_new(self) -> None:
        self.make()
        draft = self.draft(question="Проверка формулы")
        self.assertFalse(self.out.exists())
        a = context.publish(draft, self.out)
        b = context.publish(draft, self.out)
        self.assertNotEqual(a.root, b.root)
        for release in (a, b):
            file = release.root / context.FILE
            self.assertEqual(list(release.root.iterdir()), [file])
            self.assertEqual(file.read_bytes(), draft.packet.text.encode())
            self.assertNotIn(str(self.root), draft.packet.text)
        self.assertEqual(self.cf.read_bytes(), b"synthetic CF")
        self.assertEqual(self.cfe.read_bytes(), b"synthetic CFE")

    def test_only_selected_sources_verified_and_rechecked(self) -> None:
        self.make()
        unused = self.snapshot / "base" / MODULE
        unused.write_bytes(b"unused")
        draft = self.draft(depth=0, changes=False)
        self.assertEqual(len(draft.files), 1)
        with self.assertRaisesRegex(Problem, "INTEGRITY"):
            self.draft(depth=1)
        file = self.snapshot / "base" / BODY
        file.write_bytes(b"x" * file.stat().st_size)
        with self.assertRaisesRegex(Problem, "INTEGRITY"):
            context.publish(draft, self.out)
        self.assertFalse(self.out.exists())

    def test_changed_input_or_index(self) -> None:
        self.make()
        draft = self.draft()
        self.cf.write_bytes(b"different")
        with self.assertRaises(Problem):
            context.publish(draft, self.out)
        with self.assertRaisesRegex(Problem, "INPUT_CHANGED"):
            open_library(self.request, self.snapshot.name, self.index.name)
        self.assertFalse(self.out.exists())

    def test_cancel_and_unsafe_output(self) -> None:
        self.make()
        draft = self.draft()
        stopped = Progress()
        stopped.cancel()
        with self.assertRaisesRegex(Problem, "CANCELLED"):
            context.preview(self.lib, self.options, stopped)
        with self.assertRaisesRegex(Problem, "CANCELLED"):
            context.publish(draft, self.out, stopped)
        for bad in (self.work, self.cf.parent, self.snapshot / "base"):
            with self.assertRaises(Problem):
                context.publish(draft, bad)
        self.assertFalse(self.out.exists())

    def test_stream_range_with_bom_crlf_and_huge_unrelated_line(self) -> None:
        folder = self.root / "base"
        folder.mkdir()
        raw = b"\xef\xbb\xbf" + b"x" * (2**20 - 4) + b"\r\n" + "Кириллица\rТест\n".encode()
        (folder / "test.bsl").write_bytes(raw)
        file = CheckedFile("base", "test.bsl", len(raw), hashlib.sha256(raw).hexdigest())
        pool = Bodies(self.root, Progress())
        self.assertEqual(pool.read(file, 2, 3), "Кириллица\nТест")
        self.assertIsNone(pool.read(file, 1, 1))
        for bad in ("../test.bsl", "/test.bsl", "D:test.bsl", r"other\test.bsl"):
            with self.assertRaises(Problem):
                pool.read(replace(file, relative=bad), 1, 1)
