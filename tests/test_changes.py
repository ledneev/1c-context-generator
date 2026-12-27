"""Extension annotations are separate from borrowed object identities."""

import sqlite3
from contextlib import closing
from uuid import UUID

from onec_context import navigation
from onec_context.changes import relate_changes
from onec_context.index import SCHEMA
from onec_context.integrity import inspect_tree
from onec_context.inventory import Inventory, verify_database
from onec_context.mapping import relate_objects
from onec_context.modules import Modules
from onec_context.progress import Progress
from tests.synthetic import MODULE, OBJECT, Sandbox, make_tree
from tests.test_modules import insert, write

BASE = "&НаКлиенте\nПроцедура МодельТеста(Знач Аргумент = 1) Экспорт\nКонецПроцедуры\n"
HOOK = '&AtClient\n&Before("модельтеста")\nProcedure NewHook(Val TestArg = 1)\nEndProcedure\n'


class ChangeTests(Sandbox):
    def compare(
        self,
        base: str | None = BASE,
        ext: str = HOOK,
        *,
        key: int = 3,
        duplicate: bool = False,
        different_roles: bool = False,
    ) -> sqlite3.Connection:
        sql = self.enterContext(closing(sqlite3.connect(":memory:")))
        progress = Progress()
        modules = Modules(sql, progress, Inventory(sql, progress))
        counts = {}
        for layer, body in (("base", base), ("extension", ext)):
            root = self.root / layer
            make_tree(root, layer == "extension")
            path = root / MODULE
            if different_roles:
                role = "SessionModule" if layer == "base" else "ManagedApplicationModule"
                path = root / "Ext" / (role + ".bsl")
            if body is None:
                path = path.rename(path.with_suffix(".bin"))
                path.write_bytes(b"\xff\x80")
            else:
                write(path, body)
            if layer == "extension":
                insert(
                    root / f"CommonModules/{OBJECT}.xml",
                    "</Properties>",
                    "<ObjectBelonging>Adopted</ObjectBelonging>"
                    f"<ExtendedConfigurationObject>{UUID(int=key)}</ExtendedConfigurationObject>",
                )
            elif duplicate:
                path.with_suffix(".bin").write_bytes(b"\xfe")
            counts[layer] = inspect_tree(root, layer, progress, modules.layer(layer))
        modules.finish(counts)
        relate_objects(sql, progress)
        relate_changes(sql, progress)
        sql.execute(f"PRAGMA user_version={SCHEMA}")
        verify_database(sql, progress)
        return sql

    def outcome(self, **args) -> tuple:
        sql = self.compare(**args)
        return sql.execute("SELECT status,reason,base_method_id FROM changes").fetchone()

    def test_confirmed_target_and_separate_annotation(self) -> None:
        sql = self.compare()
        row = sql.execute("""
            SELECT c.status,a.kind,a.line,src.name,dst.name,dst.line,
                   k.context_ok,k.signature_ok,k.names_equal,k.export_equal
            FROM changes c JOIN annotations a ON a.id=c.annotation_id
            JOIN methods src ON src.id=a.method_id
            JOIN methods dst ON dst.id=c.base_method_id
            JOIN method_candidates k ON k.annotation_id=a.id
        """).fetchone()
        self.assertEqual(row, ("matched", "before", 2, "NewHook", "МодельТеста", 2, 1, 1, 0, 0))
        self.assertEqual(sql.execute("SELECT count(*) FROM changes").fetchone(), (1,))

    def test_conditional_alternatives_preserve_all_candidates(self) -> None:
        sql = self.compare("#If Test Then\n" + BASE + "#Else\n" + BASE + "#EndIf\n")
        self.assertEqual(
            sql.execute("SELECT status,base_method_id FROM changes").fetchone(), ("ambiguous", None)
        )
        self.assertEqual(
            sql.execute("SELECT conditional FROM method_candidates").fetchall(), [(1,), (1,)]
        )

    def test_single_conditional_definition_needs_a_runtime_context(self) -> None:
        self.assertEqual(
            self.outcome(base="#Если Тест Тогда\n" + BASE + "#КонецЕсли\n"),
            ("conditional", "conditional_declaration", None),
        )

    def test_mismatch_and_unavailable_sources(self) -> None:
        checks: list[tuple[dict, str, str]] = [
            ({"base": None}, "unavailable", "binary"),
            ({"base": ""}, "unavailable", "bom_only"),
            ({"base": "// module\n"}, "not_found", "missing_method"),
            ({"base": "Procedure Broken(\n" + BASE}, "insufficient", "partial_module"),
            ({"base": BASE.replace("&НаКлиенте\n", "")}, "insufficient", "unspecified_context"),
            ({"base": BASE.replace("Клиенте", "Сервере")}, "conflict", "different_context"),
            ({"base": BASE.replace("Знач ", "")}, "conflict", "different_signature"),
            ({"base": BASE.replace("= 1", "= 2")}, "conflict", "different_signature"),
            ({"base": BASE.replace("КонецПроцедуры", "")}, "insufficient", "partial_declaration"),
            ({"key": 543}, "insufficient", "unverified_owner"),
            ({"duplicate": True}, "ambiguous", "multiple_modules"),
            ({"ext": HOOK.replace('"модельтеста"', "0")}, "insufficient", "invalid_target"),
        ]
        root = self.root
        for position, (args, status, reason) in enumerate(checks):
            with self.subTest(case=position):
                self.root = root / str(position)
                self.root.mkdir()
                self.assertEqual(self.outcome(**args), (status, reason, None))

    def test_same_name_in_another_role_is_not_a_target(self) -> None:
        self.assertEqual(
            self.outcome(different_roles=True), ("unavailable", "missing_module", None)
        )

    def test_signature_conflict_explains_parameter_position_in_either_direction(self) -> None:
        db = self.compare(ext=HOOK.replace("Val TestArg = 1", "TestArg"))
        db.row_factory = sqlite3.Row
        for row in db.execute("SELECT id FROM methods ORDER BY id"):
            detail = list(navigation.method(db, row["id"]))
            evidence = next(r for r in detail if r["record"] == "method_candidate")
            self.assertEqual(evidence["signature_ok"], 0)
            self.assertEqual(
                evidence["signature_differences"],
                [
                    {"field": "by_value", "parameter": 1},
                    {"field": "default", "parameter": 1},
                ],
            )
            self.assertIsNone(next(r["base_method_id"] for r in detail if r["record"] == "change"))

    def test_kinds_and_locations_of_separate_changes(self) -> None:
        kinds = ["Перед", "After", "Вместо", "ИзменениеИКонтроль"]
        body = "".join(
            HOOK.replace("Before", kind).replace("NewHook", "NewHook" + str(i))
            for i, kind in enumerate(kinds)
        )
        sql = self.compare(ext=body)
        self.assertEqual(
            sql.execute("""
            SELECT a.kind,a.line,c.status FROM changes c JOIN annotations a ON a.id=c.annotation_id
            ORDER BY a.id
        """).fetchall(),
            [
                ("before", 2, "matched"),
                ("after", 6, "matched"),
                ("instead", 10, "matched"),
                ("change_and_validate", 14, "matched"),
            ],
        )
