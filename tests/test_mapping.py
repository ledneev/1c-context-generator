"""Adversarial relationships in tiny, synthetic inventories."""

import sqlite3
import unittest
from contextlib import closing
from uuid import UUID

from onec_context.inventory import Inventory
from onec_context.mapping import relate_objects
from onec_context.progress import Progress


class MappingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sql = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.progress = Progress()
        self.inventory = Inventory(self.sql, self.progress)
        for layer in ("base", "extension"):
            self.sql.execute(
                "INSERT INTO sources VALUES(?,NULL,'synthetic','2.20',1,0,1)", (layer,)
            )
            self.inventory.layer(layer).file("Configuration.xml", 1, bytes(32))
        self.base = self.add(None, "Configuration", "SpecBase", 1)
        self.ext = self.add(None, "Configuration", "SpecExtension", 2)
        self.prop(self.ext, "KeepMappingToExtendedConfigurationObjectsByIDs", "true")
        self.prop(self.ext, "ObjectBelonging", "Adopted")

    def add(
        self,
        parent: int | None,
        kind: str,
        name: str,
        key: int,
        *,
        ref: int | None = None,
        adopted: bool = False,
        version: bool = True,
    ) -> int:
        layer = "base" if key == 1 else "extension"
        qualified = f"{kind}.{name}"
        if parent:
            layer, prefix, owner = self.sql.execute(
                "SELECT layer,qualified_name,kind FROM objects WHERE id=?", (parent,)
            ).fetchone()
            if owner != "Configuration":
                qualified = prefix + "." + qualified
        file_id = 1 if layer == "base" else 2
        uid = str(UUID(int=key))
        item = self.sql.execute(
            "INSERT INTO objects VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
            (
                layer,
                file_id,
                parent,
                int(parent is not None),
                key,
                kind,
                uid,
                name,
                qualified,
                "generic",
            ),
        ).lastrowid
        assert item is not None
        if version:
            self.sql.execute(
                "INSERT INTO versions VALUES(NULL,?,?,NULL,?,?,NULL,1)",
                (layer, file_id, qualified, uid),
            )
        if adopted or ref is not None:
            self.prop(item, "ObjectBelonging", "Adopted")
        if ref is not None:
            self.prop(item, "ExtendedConfigurationObject", str(UUID(int=ref)))
        return item

    def prop(self, key: int, name: str, value: str, state: str = "value") -> None:
        self.inventory.layer("extension").property(key, name, 23, state, value, {})

    def match(self) -> None:
        relate_objects(self.sql, self.progress)
        self.assertIsNone(self.sql.execute("PRAGMA foreign_key_check").fetchone())
        self.assertEqual(
            self.sql.execute("SELECT count(*) FROM mappings").fetchone(),
            self.sql.execute("SELECT count(*) FROM objects WHERE layer='extension'").fetchone(),
        )
        self.assertFalse(
            self.sql.execute(
                "SELECT 1 FROM mappings WHERE status NOT IN ('confirmed','root') AND base_id IS NOT NULL"
            ).fetchall()
        )

    def result(self, key: int) -> tuple:
        return self.sql.execute(
            "SELECT status,base_id,reason FROM mappings WHERE object_id=?", (key,)
        ).fetchone()

    def candidates(self, key: int) -> list:
        return self.sql.execute(
            """
            SELECT base_id,by_reference,by_name,by_identity FROM object_candidates
            WHERE object_id=? ORDER BY base_id
        """,
            (key,),
        ).fetchall()

    def test_explicit_and_unmarked_children_under_same_parent(self) -> None:
        base = self.add(self.base, "Catalog", "Sample", 10)
        attr = self.add(base, "Attribute", "AmountSpec", 11)
        ext = self.add(self.ext, "Catalog", "Sample", 20, ref=10)
        linked = self.add(ext, "Attribute", "AmountSpec", 21, ref=11)
        own = self.add(ext, "Attribute", "ExtraSpec", 22)
        table = self.add(ext, "TabularSection", "OwnTable", 23)
        child = self.add(table, "Attribute", "AmountSpec", 24)
        self.match()
        self.assertEqual(self.result(self.ext)[:2], ("root", self.base))
        self.assertEqual(self.result(ext)[:2], ("confirmed", base))
        self.assertEqual(self.result(linked)[:2], ("confirmed", attr))
        self.assertEqual(self.candidates(linked), [(attr, 1, 1, 0)])
        for k in (own, table, child):
            self.assertEqual(self.result(k)[0], "probable_own")
            self.assertEqual(self.candidates(k), [])
        self.assertEqual(
            self.sql.execute(
                """
            SELECT b.value,r.value,p.value,r.line FROM mappings m
            JOIN properties b ON b.id=m.belonging_id JOIN properties r ON r.id=m.reference_id
            JOIN properties p ON p.id=m.policy_id WHERE m.object_id=?
        """,
                (linked,),
            ).fetchone(),
            ("Adopted", str(UUID(int=11)), "true", 23),
        )

    def test_rename_and_divergent_id_name_keep_both_sides(self) -> None:
        a = self.add(self.base, "Catalog", "OldSpec", 10)
        b = self.add(self.base, "Catalog", "OtherSpec", 11)
        renamed = self.add(self.ext, "Catalog", "NewSpec", 20, ref=10)
        conflict = self.add(self.ext, "Catalog", "OtherSpec", 21, ref=10)
        missing = self.add(self.ext, "Catalog", "OldSpec", 22, ref=77)
        self.match()
        self.assertEqual(self.result(renamed)[0], "conflict")
        self.assertEqual(self.result(conflict)[0], "conflict")
        self.assertEqual(self.candidates(conflict), [(a, 1, 0, 0), (b, 0, 1, 0)])
        self.assertEqual(self.result(missing)[0], "not_found")
        self.assertEqual(self.candidates(missing), [(a, 0, 1, 0)])

    def test_owner_kind_and_ancestor_are_required(self) -> None:
        a = self.add(self.base, "Catalog", "SpecA", 10)
        b = self.add(self.base, "Catalog", "SpecB", 11)
        self.add(a, "Attribute", "SharedSpec", 12)
        self.add(b, "Attribute", "SharedSpec", 13)
        ext = self.add(self.ext, "Catalog", "SpecA", 20, ref=10)
        wrong = self.add(ext, "Attribute", "SharedSpec", 21, ref=13)
        typ = self.add(self.ext, "Document", "SpecA", 22, ref=10)
        parent = self.add(self.ext, "Catalog", "SpecB", 23, ref=10)
        inherited = self.add(parent, "Attribute", "SharedSpec", 24, ref=13)
        self.match()
        for key in (wrong, typ, parent, inherited):
            self.assertEqual(self.result(key)[0], "conflict")
        self.assertEqual(len(self.candidates(wrong)), 2)

    def test_adopted_without_reference_and_missing_name(self) -> None:
        a = self.add(self.base, "Catalog", "SpecA", 10)
        b = self.add(self.base, "Catalog", "SpecB", 11)
        target = self.add(a, "Attribute", "SampleField", 12)
        self.add(b, "Attribute", "SampleField", 13)
        ext = self.add(self.ext, "Catalog", "SpecA", 20, ref=10)
        field = self.add(ext, "Attribute", "SampleField", 21, adopted=True)
        other = self.add(ext, "Attribute", "UnknownField", 22, adopted=True)
        self.match()
        self.assertEqual(self.result(field)[0], "candidate_name")
        self.assertEqual(self.candidates(field), [(target, 0, 1, 0)])
        self.assertEqual(self.result(other)[0], "not_found")

    def test_duplicate_keys_and_missing_evidence(self) -> None:
        self.add(self.base, "Catalog", "SpecA", 10)
        self.add(self.base, "Catalog", "SpecB", 10)
        self.add(self.base, "Catalog", "SpecC", 11)
        self.add(self.base, "Catalog", "SpecC", 12)
        duplicate = self.add(self.ext, "Catalog", "SpecA", 21, ref=10)
        multi = self.add(self.ext, "Catalog", "SpecC", 22, adopted=True)
        both = self.add(self.ext, "Catalog", "SpecC", 23, ref=11)
        unsupported = self.add(self.ext, "Catalog", "SpecD", 24, version=False)
        self.match()
        for key in (duplicate, multi, both):
            self.assertEqual(self.result(key)[0], "ambiguous")
            self.assertEqual(len(self.candidates(key)), 2)
        self.assertEqual(self.result(unsupported)[0], "insufficient")

    def test_unmarked_collisions_and_unknown_markers_are_not_own(self) -> None:
        base = self.add(self.base, "Catalog", "ПримерТеста", 10)
        same_id = self.add(self.ext, "Catalog", "OtherSpec", 10)
        same_name = self.add(self.ext, "Catalog", "примерТеста", 21)
        opaque = self.add(self.ext, "Catalog", "SpecC", 22)
        self.prop(opaque, "ObjectBelonging", "", state="omitted")
        invalid = self.add(self.ext, "Catalog", "SpecD", 23, adopted=True)
        self.prop(invalid, "ExtendedConfigurationObject", "???")
        duplicate = self.add(self.ext, "Catalog", "ПримерТеста", 24, ref=10)
        self.prop(duplicate, "ExtendedConfigurationObject", str(UUID(int=10)))
        self.match()
        for key in (same_id, same_name, opaque, invalid, duplicate):
            self.assertEqual(self.result(key)[0], "insufficient")
        self.assertEqual(self.candidates(same_id), [(base, 0, 0, 1)])
        self.assertEqual(self.candidates(same_name), [(base, 0, 1, 0)])

    def test_policy_is_checked_without_silently_discarding_explicit_target(self) -> None:
        self.sql.execute("UPDATE properties SET value='false' WHERE name LIKE 'KeepMapping%'")
        obj = self.add(self.base, "Catalog", "SpecA", 10)
        ext = self.add(self.ext, "Catalog", "SpecA", 20, ref=10)
        self.match()
        self.assertEqual(self.result(ext)[0], "insufficient")
        self.assertEqual(self.candidates(ext), [(obj, 1, 1, 0)])

    def test_foreign_marker_is_not_evidence_of_an_addition(self) -> None:
        key = self.add(self.ext, "Catalog", "SpecNew", 30)
        self.sql.execute(
            "INSERT INTO issues VALUES(NULL,2,?,'foreign_node',?,8)",
            (key, "urn:synthetic|ExtendedConfigurationObject"),
        )
        self.match()
        self.assertEqual(self.result(key), ("insufficient", None, "invalid_marker"))
