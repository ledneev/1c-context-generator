"""Privacy and navigation checks for streaming local JSON Lines."""

import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from onec_context.cli import main
from onec_context.index import build_index
from onec_context.pipeline import export
from tests.synthetic import MODULE, OBJECT, Sandbox, add_metadata, make_tree
from tests.test_modules import insert, write


class ReportTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.simulate()

        def metadata(root: Path, extension: bool) -> None:
            make_tree(root, extension)
            add_metadata(root)
            if extension:
                insert(
                    root / f"CommonModules/{OBJECT}.xml",
                    "</Properties>",
                    "<ObjectBelonging>Adopted</ObjectBelonging>"
                    f"<ExtendedConfigurationObject>{UUID(int=3)}</ExtendedConfigurationObject>",
                )
                write(
                    root / MODULE,
                    '&После("СчётТеста")\nПроцедура НоваяПроба()\n'
                    "#Вставка\n// synthetic body\n#КонецВставки\nКонецПроцедуры\n",
                )
            else:
                write(root / MODULE, "Процедура СчётТеста() Экспорт\nКонецПроцедуры\n")

        self.enterContext(patch("tests.synthetic.make_tree", side_effect=metadata))
        self.run_dir = export(self.request)
        self.folder = build_index(self.request, self.run_dir.name)
        self.args = [
            "--work",
            str(self.work),
            "--run-id",
            self.run_dir.name,
            "--index-id",
            self.folder.name,
        ]
        self.select.reset_mock()
        self.invoke.reset_mock()

    def report(self, command: str, *args: str, success: bool = True) -> list[dict]:
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([command, *self.args, *args])
        self.assertEqual(code, 0 if success else 1, err.getvalue())
        self.assertNotIn(str(self.root), out.getvalue() + err.getvalue())
        self.assertNotIn("SpecCatalog", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        if not success:
            self.assertEqual(out.getvalue(), "")
        self.invoke.assert_not_called()
        self.select.assert_not_called()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_stats_reconcile_suffixes_categories_and_coverage(self) -> None:
        rows = self.report("stats")
        for layer in ("base", "extension"):

            def select(key: str, current: str = layer) -> list[dict]:
                return [r for r in rows if r["record"] == key and r["layer"] == current]

            total = select("source")[0]
            self.assertNotIn("input_sha256", total)
            for column in ("bytes", "files"):
                for group in ("suffix", "category"):
                    self.assertEqual(total[column], sum(r[column] for r in select(group)))
            self.assertEqual(sum(r["objects"] for r in select("kind")), 10)
            self.assertEqual(sum(r["rows"] for r in select("versions")), 11)
            self.assertIn("complex_property", [r["reason"] for r in select("coverage")])

    def test_find_and_read_nested_attribute(self) -> None:
        rows = self.report(
            "find", "--layer", "extension", "--kind", "Attribute", "--name", "SpecField"
        )
        self.assertEqual(len(rows), 3)
        row = next(r for r in rows if "TabularSection" in r["qualified_name"])
        self.assertEqual(row["layer"], "extension")
        result = self.report("card", "--object-id", str(row["id"]))
        self.assertEqual(result[0]["path"], "Catalogs/SpecCatalog.xml")
        self.assertEqual(result[0]["line"], row["line"])
        self.assertEqual([r["kind"] for r in result if r["record"] == "owner"], ["TabularSection"])
        ver = next(r for r in result if r["record"] == "version")
        self.assertIsNone(ver["config_version"])
        self.assertTrue(ver["parent_id"])
        self.assertEqual(ver["raw_id"], row["uuid"])
        self.assertEqual(ver["path"], "ConfigDumpInfo.xml")

    def test_card_keeps_values_children_links_and_diagnostics(self) -> None:
        rows = self.report("find", "--kind", "Catalog")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["layer"], "base")
        records = self.report("card", "--object-id", str(rows[0]["id"]))
        fields = {r["name"]: r for r in records if r["record"] == "property"}
        self.assertIsNone(fields["EmptyValue"]["value"])
        self.assertEqual(fields["Synonym"]["value"][0]["children"][0]["value"], "ru")
        self.assertEqual(fields["Comment"]["value"], "")
        self.assertCountEqual(
            [r["kind"] for r in records if r["record"] == "child"],
            ["Form", "TabularSection", "Attribute"],
        )
        self.assertIn("foreign_node", [r["reason"] for r in records if r["record"] == "issue"])
        self.assertIn("SpecForm", [r["target"] for r in records if r["record"] == "link"])

    def test_query_limits_and_bound_parameters(self) -> None:
        result = self.report("find", "--kind", "Attribute")
        self.assertEqual(
            self.report("find", "--kind", "Attribute", "--limit", "1", "--offset", "1"), result[1:2]
        )
        self.assertEqual(self.report("find", "--kind", "Catalog' OR 1=1 --"), [])
        self.report("find", "--kind", "Catalog", "--limit", "-1", success=False)
        self.report("card", "--object-id", "0", success=False)
        self.report("card", "--object-id", "999", success=False)
        self.report("card", "--object-id", "9" * 32, success=False)

    def test_reader_refuses_unsealed_index_before_printing(self) -> None:
        (self.folder / "complete.json").write_bytes(b"{}")
        self.report("stats", success=False)

    def test_from_changes_to_source_and_back(self) -> None:
        rows = self.report("changes", "--status", "matched")
        self.assertEqual(len(rows), 1)
        change = rows[0]
        self.assertEqual(
            (change["kind"], change["source_line"], change["base_line"]), ("after", 2, 1)
        )
        self.assertEqual(change["source_path"], MODULE.as_posix())
        self.assertEqual(change["base_path"], MODULE.as_posix())
        for field in ("source_method_id", "base_method_id"):
            method = self.report("method", "--method-id", str(change[field]))
            self.assertEqual(method[0]["id"], change[field])
            self.assertEqual(method[0]["params"], [])
            self.assertEqual(method[0]["conditions"], [])
            self.assertEqual([x for x in method if x["record"] == "change"], rows)
            self.assertEqual(
                [x["signature_ok"] for x in method if x["record"] == "method_candidate"], [1]
            )
            self.assertNotIn("synthetic body", repr(method))
            if field == "source_method_id":
                self.assertEqual(
                    [x["kind"] for x in method if x["record"] == "annotation"], ["after"]
                )
                self.assertEqual([x["end_line"] for x in method if x["record"] == "edit"], [5])
        self.assertEqual(self.report("changes", "--status", "ambiguous"), [])

    def test_confirmed_and_unresolved_are_not_mixed_on_base_card(self) -> None:
        catalog = self.report("find", "--kind", "Catalog")[0]
        card = self.report("card", "--object-id", str(catalog["id"]))
        pending = [row for row in card if row["record"] == "mapping"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["status"], "not_found")
        self.assertIsNone(pending[0]["base_id"])
        self.assertEqual(pending[0]["candidates"], 1)
        self.assertTrue(all(row["layer"] == "base" for row in card if row["record"] == "child"))
        self.assertEqual(
            [row["by_name"] for row in card if row["record"] == "object_candidate"], [1]
        )

    def test_empty_and_unknown_queries(self) -> None:
        self.report("method", "--method-id", "9" * 40, success=False)
        self.report("module", "--module-id", "999", success=False)
        self.report("changes", "--object-id", "0", success=False)
        self.assertEqual(self.report("mappings", "--status", "' OR 1=1 --"), [])
        self.assertEqual(self.report("methods", "--name", "DoesNotExist"), [])

    def test_layer_module_and_method_filters(self) -> None:
        modules = self.report("modules", "--layer", "base", "--role", "common")
        self.assertEqual(len(modules), 1)
        m = modules[0]
        self.assertEqual((m["path"], m["methods"], m["lines"]), (MODULE.as_posix(), 1, 2))
        self.assertEqual(self.report("module", "--module-id", str(m["id"]))[0], m)
        methods = self.report("methods", "--layer", "base", "--module-id", str(m["id"]))
        self.assertEqual(self.report("methods", "--name", "сЧёТтеСТА"), methods)
        self.assertEqual(methods[0]["exported"], 1)
        self.assertEqual(self.report("methods", "--layer", "extension", "--name", "СчётТеста"), [])
        self.assertEqual(self.report("methods", "--name", "' OR 1=1 --"), [])
        self.assertEqual(len(self.report("modules", "--content", "binary")), 2)
        self.assertEqual(
            self.report("methods", "--limit", "1", "--offset", "1"), self.report("methods")[1:2]
        )
        self.report("module", "--module-id", "0", success=False)
        self.report("method", "--method-id", "5000", success=False)
        self.report("methods", "--module-id", "-1", success=False)
        self.report("mappings", "--offset", "-2", success=False)

    def test_mapping_both_cards_keep_layers_distinct(self) -> None:
        rows = self.report("mappings", "--kind", "CommonModule", "--status", "confirmed")
        self.assertEqual(len(rows), 1)
        relation = rows[0]
        self.assertEqual(relation["target_uuid"], str(UUID(int=3)))
        self.assertEqual(relation["uuid"], str(UUID(int=4)))
        for field in ("object_id", "base_id"):
            key = str(relation[field])
            card = self.report("card", "--object-id", key)
            self.assertEqual([x for x in card if x["record"] == "mapping"], rows)
            self.assertEqual(
                [x["same_owner"] for x in card if x["record"] == "object_candidate"], [1]
            )
            self.assertEqual(
                [x for x in card if x["record"] == "module"],
                self.report("modules", "--object-id", key),
            )
            self.assertEqual(
                [x for x in card if x["record"] == "change"],
                self.report("changes", "--object-id", key),
            )
        self.assertEqual(
            len(self.report("mappings", "--kind", "Catalog", "--status", "not_found")), 1
        )

    def test_navigation_totals_do_not_expose_method_names(self) -> None:
        rows = self.report("stats")
        self.assertEqual(sum(r["methods"] for r in rows if r["record"] == "method_stats"), 2)
        self.assertEqual(sum(r["changes"] for r in rows if r["record"] == "change_stats"), 1)
        self.assertEqual(sum(r["objects"] for r in rows if r["record"] == "mapping_stats"), 10)
        self.assertNotIn("СчётТеста", str(rows))
