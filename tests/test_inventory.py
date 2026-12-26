"""Compare a synthetic tree with independent expectations and original file bytes."""

import hashlib
import json
import sqlite3
from pathlib import Path
from uuid import UUID

from onec_context.errors import Problem
from onec_context.integrity import inspect_tree
from onec_context.inventory import Inventory
from onec_context.progress import Progress
from tests.synthetic import MD, MODULE, Sandbox, add_metadata, make_tree


class InventoryTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.base = self.root / "base"
        self.ext = self.root / "extension"
        for root in (self.base, self.ext):
            make_tree(root, root == self.ext)
            add_metadata(root)
        self.sql = sqlite3.connect(":memory:")
        self.addCleanup(self.sql.close)
        self.progress = Progress()
        self.db = Inventory(self.sql, self.progress)

    def build(self, *roots: Path) -> None:
        expected = {}
        for root in roots or (self.base,):
            layer = root.name
            expected[layer] = inspect_tree(root, layer, self.progress, self.db.layer(layer))
        self.db.finish(expected)

    def rows(self, query: str, *args: object) -> list[tuple]:
        return self.sql.execute(query, args).fetchall()

    def test_inventory_all_files_exact_hash_size_and_layer(self) -> None:
        self.build(self.base, self.ext)
        for root in (self.base, self.ext):
            expected = []
            for p in root.rglob("*"):
                if p.is_file():
                    expected.append(
                        (
                            p.relative_to(root).as_posix(),
                            p.stat().st_size,
                            p.suffix.lower(),
                            hashlib.sha256(p.read_bytes()).hexdigest(),
                        )
                    )
            actual = self.rows(
                "SELECT path,bytes,suffix,sha256 FROM files WHERE layer=?", root.name
            )
            self.assertCountEqual(expected, actual)
            self.assertIn(
                ("resource",), self.rows("SELECT category FROM files WHERE suffix='.dat'")
            )
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])

    def test_separate_description_layout_and_module(self) -> None:
        self.build()
        self.assertEqual(
            self.rows(
                "SELECT category,role,content FROM files WHERE path LIKE '%/Forms/%' ORDER BY path"
            ),
            [("metadata", None, None), ("form_layout", None, None), ("bsl", "form", "bom_only")],
        )
        self.assertEqual(
            self.rows("SELECT category,role,content FROM files WHERE suffix='.bin'"),
            [("binary_module", "object", "binary")],
        )
        self.assertEqual(
            self.rows("SELECT role,content FROM files WHERE path=?", MODULE.as_posix()),
            [("common", "text")],
        )

    def test_ownership_and_layer_disambiguate_repeated_names(self) -> None:
        self.build(self.base, self.ext)
        for layer in ("base", "extension"):
            self.assertCountEqual(
                self.rows(
                    """SELECT o.name,p.kind FROM objects o JOIN objects p ON p.id=o.owner_id
                             WHERE o.kind='Attribute' AND o.layer=? AND p.layer=o.layer""",
                    layer,
                ),
                [("SpecField", owner) for owner in ("Catalog", "TabularSection", "Document")],
            )
            self.assertEqual(
                self.rows(
                    """SELECT p.kind,f.path,o.line FROM objects o JOIN objects p ON p.id=o.owner_id
                              JOIN files f ON f.id=o.file_id WHERE o.kind='Form' AND o.layer=?""",
                    layer,
                ),
                [("Catalog", "Catalogs/SpecCatalog/Forms/SpecForm.xml", 1)],
            )
        self.assertEqual(
            self.rows("SELECT count(*) FROM objects WHERE uuid=?", str(UUID(int=10))), [(2,)]
        )
        self.assertEqual(self.rows("SELECT count(*) FROM objects"), [(20,)])
        self.assertEqual(
            self.rows("SELECT DISTINCT kind FROM objects WHERE coverage='generic'"),
            [("FutureKind",)],
        )

    def test_index_preserves_version_identity_and_declaration(self) -> None:
        self.build()
        self.assertEqual(self.rows("SELECT count(*) FROM versions"), [(11,)])
        self.assertEqual(
            self.rows("SELECT config_version FROM versions WHERE raw_id='part.1'"), [("z",)]
        )
        self.assertEqual(
            self.rows("""SELECT a.config_version,b.name FROM versions a JOIN versions b ON b.id=a.parent_id
                         WHERE a.name LIKE '%.TabularSection.%.Attribute.%'"""),
            [(None, "Catalog.SpecCatalog")],
        )
        self.assertEqual(
            self.rows("""SELECT l.name,l.target FROM links l JOIN objects o ON o.id=l.object_id
                         WHERE o.kind='Catalog' AND l.relation='child'"""),
            [("Form", "SpecForm")],
        )
        self.assertEqual(self.rows("SELECT count(*) FROM links WHERE relation='child'"), [(5,)])
        self.assertEqual(
            self.rows("SELECT count(*) FROM issues WHERE reason='version_mismatch'"), [(0,)]
        )

    def test_property_states_and_foreign_namespace(self) -> None:
        self.build()
        rows = self.rows("""SELECT p.name,p.state,p.value,p.line FROM properties p
                            JOIN objects o ON o.id=p.object_id WHERE o.kind='Catalog'""")
        fields = {name: (state, value, line) for name, state, value, line in rows}
        self.assertEqual(fields["Name"], ("value", "SpecCatalog", 2))
        self.assertNotIn("Absent", fields)
        self.assertEqual(fields["EmptyValue"][:2], ("nil", None))
        self.assertEqual(fields["Comment"][:2], ("empty", ""))
        self.assertEqual(fields["NewProperty"][:2], ("unsupported", None))
        self.assertEqual(fields["Synonym"][0], "structured")
        self.assertEqual(json.loads(fields["Synonym"][1])[0]["children"][1]["value"], "Образец")
        reasons = {r[0] for r in self.rows("SELECT reason FROM issues")}
        self.assertTrue({"foreign_node", "other_xml", "other_kind", "complex_property"} <= reasons)
        self.assertEqual(
            self.rows("SELECT target FROM links WHERE relation='type' ORDER BY id"),
            [("xs:string",), ("cfg:CatalogRef.SpecCatalog",)],
        )

    def test_extension_identifiers_stay_distinct(self) -> None:
        self.build(self.base, self.ext)
        self.assertEqual(
            self.rows("""SELECT o.layer,o.uuid,l.target FROM links l JOIN objects o ON o.id=l.object_id
                         WHERE l.name='ExtendedConfigurationObject'"""),
            [("extension", str(UUID(int=10)), str(UUID(int=100)))],
        )

    def test_unknown_subtree_is_not_a_second_object(self) -> None:
        path = self.base / "Catalogs/SpecCatalog.xml"
        data = path.read_text(encoding="utf-8-sig")
        data = data.replace(
            "<ChildObjects>",
            "<Additional><ChildObjects><Form>Decoy</Form></ChildObjects></Additional><ChildObjects>",
            1,
        )
        path.write_text(data, encoding="utf-8")
        self.build()
        self.assertEqual(self.rows("SELECT count(*) FROM objects"), [(10,)])
        self.assertFalse(self.rows("SELECT target FROM links WHERE target='Decoy'"))
        self.assertTrue(self.rows("SELECT line FROM issues WHERE reason='unknown_node'"))

    def test_large_value_is_marked_not_partially_interpreted(self) -> None:
        path = self.base / "Catalogs/SpecCatalog.xml"
        head, tail = path.read_bytes().split(b"<Comment/>")
        with path.open("wb") as stream:
            stream.write(head + b"<Comment>")
            for _ in range(128):
                stream.write(b"T" * 65536)
            stream.write(b"</Comment>" + tail)
        self.build()
        self.assertEqual(
            self.rows("SELECT state,value FROM properties WHERE name='Comment'"),
            [("omitted", None)],
        )
        self.assertTrue(self.rows("SELECT line FROM issues WHERE reason='value_limit'"))

    def test_unknown_version_of_nested_description_rejected(self) -> None:
        path = self.base / "Catalogs/SpecCatalog/Forms/SpecForm.xml"
        path.write_text(f'<MetaDataObject xmlns="{MD}" version="99"/>', encoding="utf-8")
        with self.assertRaisesRegex(Problem, "FORMAT"):
            self.build()

    def test_nested_version_without_id_rejected(self) -> None:
        index = self.base / "ConfigDumpInfo.xml"
        index.write_bytes(index.read_bytes().replace(f'id="{UUID(int=15)}"'.encode(), b""))
        with self.assertRaisesRegex(Problem, "METADATA"):
            self.build()

    def test_changed_nested_id_can_never_claim_a_name_match(self) -> None:
        index = self.base / "ConfigDumpInfo.xml"
        index.write_bytes(
            index.read_bytes().replace(str(UUID(int=15)).encode(), str(UUID(int=13)).encode())
        )
        self.build()
        self.assertEqual(
            self.rows("""SELECT count(*) FROM versions WHERE raw_id=?""", str(UUID(int=13))), [(2,)]
        )
        self.assertEqual(
            self.rows("""SELECT o.uuid FROM objects o JOIN issues i ON i.object_id=o.id
                         WHERE i.reason='version_mismatch'"""),
            [(str(UUID(int=15)),)],
        )

    def test_unmatched_form_and_child_are_visible(self) -> None:
        path = self.base / "Catalogs/SpecCatalog.xml"
        path.write_bytes(path.read_bytes().replace(b"<Form>SpecForm", b"<Form>Different"))
        self.build()
        self.assertEqual(self.rows("SELECT owner_id FROM objects WHERE kind='Form'"), [(None,)])
        self.assertCountEqual(
            self.rows(
                "SELECT reason FROM issues WHERE reason IN ('missing_description','unknown_owner')"
            ),
            [("missing_description",), ("unknown_owner",)],
        )

    def test_foreign_type_elements_do_not_create_references(self) -> None:
        path = self.base / "Catalogs/SpecCatalog.xml"
        path.write_bytes(path.read_bytes().replace(b"c:Type>", b"e:Type>"))
        self.build()
        self.assertFalse(self.rows("SELECT 1 FROM links WHERE relation='type'"))
        self.assertEqual(
            self.rows("SELECT state FROM properties WHERE name='Type'"), [("unsupported",)]
        )

    def test_declared_but_unavailable_file_is_diagnosed(self) -> None:
        (self.base / "Catalogs/SpecCatalog/Forms/SpecForm.xml").unlink()
        self.build()
        self.assertEqual(
            self.rows("SELECT tag FROM issues WHERE reason='missing_description'"), [("Form",)]
        )
