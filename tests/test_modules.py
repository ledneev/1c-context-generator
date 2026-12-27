"""Module layout, owner proof, availability and streaming provenance."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from onec_context.integrity import inspect_tree
from onec_context.inventory import Inventory
from onec_context.modules import Modules
from onec_context.progress import Progress
from tests.synthetic import MODULE, OBJECT, Sandbox, add_metadata, make_tree


def insert(target: Path, before: str, data: str) -> None:
    text = target.read_text(encoding="utf-8-sig")
    assert before in text
    target.write_text(text.replace(before, data + before, 1), encoding="utf-8-sig")


def write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8-sig", newline="")


class ModuleTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.base = self.root / "base"
        make_tree(self.base)
        add_metadata(self.base)
        self.sql = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.progress = Progress()

    def version(self, name: str, uid: int) -> None:
        insert(
            self.base / "ConfigDumpInfo.xml",
            "</ConfigVersions>",
            f'<Metadata name="{name}" id="{UUID(int=uid)}.part" configVersion="m"/>',
        )

    def build(self) -> None:
        inventory = Inventory(self.sql, self.progress)
        modules = Modules(self.sql, self.progress, inventory)
        totals = inspect_tree(self.base, "base", self.progress, modules.layer("base"))
        modules.finish({"base": totals})
        self.assertIsNone(self.sql.execute("PRAGMA foreign_key_check").fetchone())

    def test_owner_paths_and_inline_command(self) -> None:
        write(self.base / "Ext/SessionModule.bsl", "Procedure Foo()\nEndProcedure")
        self.version("Configuration.SyntheticBase.SessionModule", 999)
        insert(
            self.base / "Catalogs/SpecCatalog.xml",
            "</ChildObjects></Catalog>",
            f'<Command uuid="{UUID(int=50)}"><Properties><Name>SpecGo</Name></Properties></Command>',
        )
        write(self.base / "Catalogs/SpecCatalog/Commands/SpecGo/Ext/CommandModule.bsl", "// text")
        self.version("Catalog.SpecCatalog.Command.SpecGo.CommandModule", 50)
        self.build()
        rows = self.sql.execute("""
            SELECT m.role,o.kind,m.content,m.binding,m.lines FROM modules m
            LEFT JOIN objects o ON o.id=m.object_id ORDER BY m.role
        """).fetchall()
        self.assertEqual(
            rows,
            [
                ("command", "Command", "text", "verified", 1),
                ("common", "CommonModule", "text", "path", 1),
                ("form", "Form", "bom_only", "version_conflict", 0),
                ("object", "Document", "binary", "path", None),
                ("session", "Configuration", "text", "verified", 2),
            ],
        )

    def test_missing_body_and_unrecognised_layout(self) -> None:
        self.version("Catalog.SpecCatalog.ManagerModule", 10)
        write(self.base / "Mystery/Ext/Module.bsl", "Procedure X()\nEndProcedure")
        write(self.base / "Other/Loose.bsl", "// only")
        self.build()
        missing = self.sql.execute("""
            SELECT m.file_id,m.role,m.binding,o.kind,v.line FROM modules m
            JOIN objects o ON o.id=m.object_id JOIN versions v ON v.id=m.version_id
            WHERE m.content='missing'
        """).fetchone()
        self.assertEqual(missing[:4], (None, "manager", "verified", "Catalog"))
        self.assertGreater(missing[4], 0)
        self.assertEqual(
            self.sql.execute(
                "SELECT count(*) FROM modules WHERE object_id IS NULL AND binding='unresolved'"
            ).fetchone(),
            (2,),
        )
        self.assertEqual(self.sql.execute("SELECT count(*) FROM methods").fetchone(), (1,))

    def test_module_version_conflict_and_duplicate_files(self) -> None:
        self.version(f"CommonModule.{OBJECT}.Module", 654)
        (self.base / MODULE.with_suffix(".bin")).write_bytes(b"synthetic")
        self.build()
        self.assertEqual(
            self.sql.execute(
                "SELECT binding,content FROM modules WHERE role='common' ORDER BY content"
            ).fetchall(),
            [("version_conflict", "binary"), ("version_conflict", "text")],
        )

    def test_impossible_role_does_not_inherit_owner_from_path_only(self) -> None:
        write(self.base / MODULE.with_name("ObjectModule.bsl"), "Procedure A()\nEndProcedure")
        self.build()
        self.assertEqual(
            self.sql.execute("""
            SELECT object_id,binding FROM modules WHERE role='object' AND content='text'
        """).fetchone(),
            (None, "unresolved"),
        )

    def test_scanner_events_are_bound_to_actual_file(self) -> None:
        text = (
            "//" + "я" * 32758 + "\r\n"
            '&НаСервере\n&Перед("Проба")\n'
            "Процедура СинтетикаГраницыБлоков(Знач Первый, Второй = 1) Экспорт\n"
            "#Вставка\n// body hidden\n#КонецВставки\nКонецПроцедуры\n"
            "Процедура Другая()\n"
        )
        write(self.base / MODULE, text)
        self.build()
        found = self.sql.execute("""
            SELECT f.path,d.name,d.line,d.header_end,d.end_line,d.partial,d.context,m.lines
            FROM methods d JOIN modules m ON m.file_id=d.file_id
            JOIN files f ON f.id=d.file_id ORDER BY d.id
        """).fetchall()
        self.assertEqual(
            found,
            [
                (MODULE.as_posix(), "СинтетикаГраницыБлоков", 4, 4, 8, 0, "server", 9),
                (MODULE.as_posix(), "Другая", 9, 9, None, 1, None, 9),
            ],
        )
        self.assertEqual(
            self.sql.execute("SELECT kind,line,target FROM annotations ORDER BY id").fetchall(),
            [("context", 2, None), ("before", 3, "Проба")],
        )
        self.assertEqual(
            self.sql.execute("SELECT kind,line,end_line,method_line FROM edits").fetchone(),
            ("insert", 5, 7, 4),
        )
        self.assertEqual(
            self.sql.execute("SELECT line,reason FROM bsl_issues").fetchone(), (9, "missing_end")
        )
        self.assertNotIn("body hidden", "\n".join(self.sql.iterdump()))
