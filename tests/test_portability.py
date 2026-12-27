"""Adversarial metadata, competing targets and pagination outside module text."""

from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from onec_context.errors import Problem
from onec_context.markdown import build_markdown
from onec_context.pages import MAX_PAGE, targets
from onec_context.storage import check_work
from tests.markdown_sample import BASE, BODY, MarkdownCase, links, sample
from tests.test_modules import insert


class PortabilityTests(MarkdownCase):
    def generate(self) -> Path:
        return build_markdown(self.request, self.snapshot.name, self.index.name, self.out).root

    def metadata(self, extra: str, children: str = "") -> Path:
        def add(root: Path, extension: bool, base: str, ext: str) -> None:
            sample(root, extension, base, ext)
            path = root / "Catalogs/SpecCatalog.xml"
            insert(path, "</Properties>", extra)
            insert(path, "</ChildObjects></Catalog>", children)

        with patch("tests.markdown_sample.sample", side_effect=add):
            self.prepare(paired=False)
        return self.generate()

    def test_exact_xml_property_has_two_directions(self) -> None:
        root = self.metadata(
            "<DefaultObjectForm>Catalog.SpecCatalog.Form.SpecForm</DefaultObjectForm>"
        )
        pages = {p: p.read_text("utf8") for p in (root / "base").rglob("*.md")}
        (owner,) = [p for p, s in pages.items() if "Совпадение полного имени" in s]
        (form,) = [p for p, s in pages.items() if "Упоминания полного имени" in s]
        self.assertIn(owner, links(root, form))
        self.assertIn(form, links(root, owner))

    def test_duplicate_uuid_and_qualified_name_never_merge_cards(self) -> None:
        child = (
            f'<Attribute uuid="{UUID(int=13)}"><Properties><Name>SpecField</Name>'
            "</Properties></Attribute>"
        )
        root = self.metadata(
            "<DefaultObjectForm>Catalog.SpecCatalog.Attribute.SpecField</DefaultObjectForm>", child
        )
        docs = [p.read_text("utf8") for p in (root / "base").rglob("*.md")]
        self.assertEqual(sum("UUID повторяется" in s for s in docs), 2)
        self.assertFalse(any("Совпадение полного имени" in s for s in docs))
        self.assertFalse(any("Упоминания полного имени" in s for s in docs))

    def test_long_multibyte_values_and_hostile_inline_markup(self) -> None:
        long = "ю😀" * 28000
        tag = "&lt;img src='https://invalid.test/a'&gt; `\n![img](fake.md)"
        root = self.metadata(f"<SpecLong>{long}</SpecLong><SpecText>{tag}</SpecText>")
        texts = []
        for path in (root / "base").rglob("*.md"):
            self.assertLessEqual(path.stat().st_size, MAX_PAGE)
            text = path.read_text("utf8")
            self.assertNotIn("fake.md", list(targets(path.relative_to(root).as_posix(), text)))
            if "😀" in text:
                texts.append(text)
                self.assertIn("Catalog.SpecCatalog", text)
                self.assertIn("SpecLong", text)
        self.assertGreater(len(texts), 2)
        self.assertEqual(sum(t.count("ю😀") for t in texts), 28000)
        self.assertTrue(any("⟨U+0060⟩" in s for s in texts))

    def test_many_children_and_repeated_local_names_remain_reachable(self) -> None:
        children = "".join(
            f'<Attribute uuid="{UUID(int=1000 + i)}"><Properties><Name>SpecAlpha{i:04}</Name>'
            "</Properties></Attribute>"
            for i in range(1000)
        )
        root = self.metadata("", children)
        for folder in ("by-name", "by-kind", "base", "coverage"):
            self.assertTrue(any((root / folder).rglob("*-p2.md")), folder)
        found = set()
        for path in (root / "by-name").glob("*-list*.md"):
            for dest in links(root, path):
                if dest.is_relative_to(root / "base"):
                    found.add(dest)
        self.assertEqual(len(found), 1010)

    def test_unavailable_method_and_ambiguous_alternatives(self) -> None:
        self.prepare(BASE + "\n" + BASE)
        root = self.generate()
        pages = [p.read_text("utf8") for p in (root / "changes").glob("c*.md")]
        self.assertEqual(len(pages), 3)
        for doc in pages:
            self.assertIn("multiple_methods", doc)
            self.assertEqual(doc.count("Кандидат в основе"), 2)
            self.assertNotIn("Подтверждённая цель", doc)

        def binary(root: Path, extension: bool, base: str, ext: str) -> None:
            sample(root, extension, base, ext)
            if not extension:
                path = root / BODY
                path.rename(path.with_suffix(".bin"))

        with patch("tests.markdown_sample.sample", side_effect=binary):
            self.prepare()
        root = self.generate()
        for path in (root / "changes").glob("c*.md"):
            text = path.read_text("utf8")
            self.assertIn("unavailable", text)
            self.assertIn("binary", text)
            self.assertNotIn("Подтверждённая цель", text)

    def test_repeated_builds_of_independent_runs_are_identical(self) -> None:
        self.prepare()
        first = self.generate()
        old_run = self.snapshot.name
        self.prepare()
        self.assertNotEqual(old_run, self.snapshot.name)
        second = self.generate()

        def tree(root: Path) -> dict[Path, bytes]:
            return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.md")}

        self.assertEqual(tree(first), tree(second))

    def test_real_address_collision_cannot_publish(self) -> None:
        self.prepare()
        with (
            patch("onec_context.guide.key", return_value="a" * 20),
            self.assertRaisesRegex(Problem, "MARKDOWN"),
        ):
            self.generate()
        self.assertFalse(list(self.out.glob("p*")))

    def test_originals_index_and_export_are_read_only(self) -> None:
        self.prepare()

        def stamp(path: Path) -> tuple[bytes, int]:
            return path.read_bytes(), path.stat().st_mtime_ns

        before = {
            p: stamp(p) for p in (self.cf, self.cfe, *self.snapshot.rglob("*")) if p.is_file()
        }
        self.generate()
        self.assertTrue(all(stamp(p) == value for p, value in before.items()))

    def test_disallow_workspaces_inside_custom_output(self) -> None:
        self.prepare()
        release = self.generate()
        with self.assertRaisesRegex(Problem, "PATH"):
            check_work(release / "separate", create=True)
        self.assertFalse((release / "separate").exists())
