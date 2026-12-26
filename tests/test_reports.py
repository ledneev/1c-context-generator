"""Privacy and navigation checks for streaming local JSON Lines."""

import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from onec_context.cli import main
from onec_context.index import build_index
from onec_context.pipeline import export
from tests.synthetic import Sandbox, add_metadata, make_tree


class ReportTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.simulate()

        def metadata(root: Path, extension: bool) -> None:
            make_tree(root, extension)
            add_metadata(root)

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
