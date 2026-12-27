"""Acceptance on a tiny portable book before scaling to the whole inventory."""

import re
import shutil
from itertools import pairwise
from pathlib import Path

from onec_context.markdown import build_markdown
from onec_context.pages import MAX_PAGE
from tests.markdown_sample import BASE, MarkdownCase, links


def content(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class MarkdownTests(MarkdownCase):
    def generate(self) -> Path:
        result = build_markdown(self.request, self.snapshot.name, self.index.name, self.out)
        self.assertEqual(result.root.parent, self.out)
        files = [p for p in result.root.rglob("*") if p.is_file()]
        self.assertEqual(result.pages, len(files))
        self.assertEqual(result.size, sum(p.stat().st_size for p in files))
        for path in files:
            self.assertEqual(path.suffix, ".md")
            self.assertLessEqual(path.stat().st_size, MAX_PAGE)
            text = content(path)
            self.assertNotIn(str(self.root), text)
            self.assertNotIn(self.snapshot.name, text)
            self.assertNotIn(self.index.name, text)
            self.assertNotIn("\ufeff", text)
        self.select.assert_not_called()
        self.invoke.assert_not_called()
        return result.root

    def test_move_read_and_return_through_extension(self) -> None:
        self.prepare()
        root = self.generate().rename(self.root / "Перенос выдачи")
        entry = root / "index.md"
        names = root / "by-name/index.md"
        by_kind = root / "by-kind/index.md"
        for page in [
            names,
            by_kind,
            root / "modules/index.md",
            root / "changes/index.md",
            root / "coverage.md",
        ]:
            self.assertIn(page, links(root, entry))
        reachable = {entry}
        todo = [entry]
        while todo:
            for path in links(root, todo.pop()):
                if path not in reachable:
                    todo.append(path)
                    reachable.add(path)
        self.assertEqual(reachable, set(root.rglob("*.md")))

        def find(parent: Path, segment: str, text: str) -> Path:
            return next(
                p for p in links(root, parent) if segment in p.as_posix() and text in content(p)
            )

        items = find(names, "/by-name/", "SpecCatalog")
        card = find(items, "/base/objects/", "`Catalog.SpecCatalog`")
        self.assertIn("Образец", content(card))
        field = find(card, "/base/objects/", "Catalog.SpecCatalog.Attribute.SpecField")
        self.assertIn("xs:string", content(field))
        self.assertIn(card, links(root, field))
        extra = find(card, "/ext/", "Catalog.SpecCatalog.Attribute.SpecAddition")
        self.assertIn("probable_own", content(extra))
        self.assertIn("confirmed", content(card))
        module = find(card, "/modules/", "СинтетикаМаршрут")
        self.assertIn(card, links(root, module))
        code = find(module, "/modules/", "1 | Процедура СинтетикаМаршрут")
        change = find(code, "/changes/c", "matched")
        other = find(change, "/modules/", "2 | Процедура ТестВставки")
        self.assertIn(change, links(root, other))
        self.assertIn(code, links(root, change))
        for page in [module, code, change, other]:
            self.assertIn("Catalog.SpecCatalog", content(page))
            self.assertIn("ObjectModule.bsl", content(page))
        # Transfer only the explicitly selected route. Unselected links are intentionally absent.
        small = self.root / "Подборка"
        route = (entry, names, items, card, field, card, module, code, change, other, change, code)
        for p in route:
            copy = small / p.relative_to(root)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, copy)
        for previous, following in pairwise(route):
            self.assertIn(
                following.relative_to(root).as_posix(),
                [
                    (small / previous.relative_to(root).parent / dest)
                    .resolve()
                    .relative_to(small)
                    .as_posix()
                    for dest in re.findall(
                        r"\]\(([^)]+\.md)\)", content(small / previous.relative_to(root))
                    )
                ],
            )
            self.assertTrue((small / following.relative_to(root)).is_file())

    def test_candidates_missing_and_empty_modules_are_explicit(self) -> None:
        self.prepare()
        root = self.generate()
        changes = [content(p) for p in (root / "changes").glob("c*.md")]
        self.assertEqual(len(changes), 3)
        conflict = next(s for s in changes if "different_signature" in s)
        self.assertIn("default", conflict)
        self.assertIn("параметр 1", conflict)
        for text in [conflict, next(s for s in changes if "conditional_declaration" in s)]:
            self.assertIn("Кандидат", text)
            self.assertNotIn("Подтверждённая цель", text)
        modules = "\n".join(content(p) for p in (root / "modules").rglob("*.md"))
        for token in ("binary", "bom_only", "missing", "version_conflict", "insert"):
            self.assertIn(token, modules)
        self.assertNotIn("synthetic binary placeholder", modules)

    def test_no_extension_and_reproducibility(self) -> None:
        self.prepare(paired=False)
        one, two = self.generate(), self.generate()
        self.assertNotEqual(one, two)
        self.assertFalse((one / "ext").exists())
        self.assertFalse((one / "changes").exists())
        self.assertIn("без расширения", content(one / "index.md"))

        def read(root: Path) -> dict[Path, bytes]:
            return {p.relative_to(root): p.read_bytes() for p in root.rglob("*.md")}

        self.assertEqual(read(one), read(two))

    def test_unicode_long_line_and_untrusted_markdown(self) -> None:
        part = "🌍" * 80000
        attack = "```\n![bad](https://invalid.test/x)\n<script>bad()</script>\n```"
        body = BASE.replace("// Здесь тестовый текст", "// " + part + "\r\n// конец\n" + attack)
        self.prepare(body)
        root = self.generate()
        code = [content(p) for p in (root / "modules").rglob("*.md") if "🌍" in content(p)]
        self.assertGreater(len(code), 4)
        self.assertEqual(sum(s.count("🌍") for s in code), len(part))
        self.assertTrue(all("СинтетикаМаршрут" in s for s in code))
        self.assertTrue(any("2+ | " in s for s in code))
        self.assertTrue(any("3 | // конец" in s for s in code))
