from pathlib import Path

from onec_context.errors import Problem
from onec_context.integrity import inspect_tree
from onec_context.progress import Progress
from tests.synthetic import MODULE, OBJECT, Sandbox, make_tree


class IntegrityTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.base = self.root / "base"
        make_tree(self.base)

    def verify(self, path: Path | None = None, layer: str = "base") -> dict:
        return inspect_tree(path or self.base, layer, Progress())

    def test_streamed_digest_and_bom_only_bsl(self) -> None:
        a = self.verify()
        self.assertEqual(a["files"], 4)
        self.assertEqual(a["xml"], 3)
        self.assertEqual(a["bsl"], 1)
        self.assertEqual(a, self.verify())
        (self.base / MODULE).write_bytes(b"\xef\xbb\xbf")
        self.assertNotEqual(a["sha256"], self.verify()["sha256"])

    def test_truncated_bom_and_invalid_utf8_are_not_empty_modules(self) -> None:
        for data in (b"\xef", b"\xef\xbb", b"\xff", b"prefix\xd0"):
            (self.base / MODULE).write_bytes(data)
            with self.subTest(data=data), self.assertRaisesRegex(Problem, "BSL_ENCODING"):
                self.verify()

    def test_empty_or_incomplete_tree(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(Problem):
            self.verify(empty)
        for file in ("Configuration.xml", "ConfigDumpInfo.xml", f"CommonModules/{OBJECT}.xml"):
            with self.subTest(file=file):
                p = self.base / file
                data = p.read_bytes()
                p.unlink()
                with self.assertRaises(Problem):
                    self.verify()
                p.write_bytes(data)

    def test_wrong_role(self) -> None:
        with self.assertRaises(Problem):
            self.verify(layer="extension")
        ext = self.root / "ext"
        make_tree(ext, extension=True)
        self.verify(ext, "extension")
        with self.assertRaises(Problem):
            self.verify(ext)

    def test_explicit_module_requires_text_or_binary_body(self) -> None:
        index = self.base / "ConfigDumpInfo.xml"
        row = f'<Metadata name="CommonModule.{OBJECT}.Module" id="part.1" configVersion="a"/>'
        text = index.read_text(encoding="utf-8-sig")
        index.write_text(
            text.replace("</ConfigVersions>", row + "</ConfigVersions>"), encoding="utf-8"
        )
        self.verify()
        module = self.base / MODULE
        module.unlink()
        with self.assertRaises(Problem):
            self.verify()
        module.with_suffix(".bin").write_bytes(b"synthetic binary")
        self.verify()

    def test_no_nested_external_document_declarations(self) -> None:
        (self.base / "extra.xml").write_text(
            '<!DOCTYPE x [<!ENTITY nested "synthetic">]><x>&nested;</x>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(Problem, "XML"):
            self.verify()

    def test_invalid_xml_bsl_and_dtd(self) -> None:
        for i, data in enumerate([b"<Broken>", b"<!DOCTYPE root><root/>", b"\xff", b""]):
            extra = self.base / ("extra.bsl" if i == 2 else "extra.xml")
            with self.subTest(i=i):
                extra.write_bytes(data)
                with self.assertRaises(Problem):
                    self.verify()
                extra.unlink()

    def test_index_must_describe_the_tree(self) -> None:
        index = self.base / "ConfigDumpInfo.xml"
        text = index.read_text(encoding="utf-8-sig")
        for changed in (
            text.replace("2.20", "9.99"),
            text.replace("Hierarchical", "Flat"),
            text.replace(OBJECT, "Unrelated"),
            text.replace("SyntheticBase", "Test"),
            text.replace("dumpinfo", "other"),
            text.replace("Metadata", "Missing"),
        ):
            with self.subTest():
                index.write_text(changed, encoding="utf-8")
                with self.assertRaises(Problem):
                    self.verify()

    def test_large_text_is_not_read_as_one_string(self) -> None:
        extra = self.base / "asset.xml"
        with extra.open("wb") as stream:
            stream.write(b"<root>")
            for _ in range(128):
                stream.write(b"T" * 65536)
            stream.write(b"</root>")
        self.assertGreater(self.verify()["bytes"], 8 << 20)

    def test_module_character_spanning_a_block_boundary(self) -> None:
        file = self.base / MODULE
        file.write_bytes(b"/" * 65535 + "Я".encode())
        self.verify()
        file.write_bytes(b"/" * 65535 + "Я".encode()[:1])
        with self.assertRaisesRegex(Problem, "BSL_ENCODING"):
            self.verify()

    def test_limit_pending_xml_token_but_allow_large_text_and_cdata(self) -> None:
        extra = self.base / "asset.xml"
        for start, end in (
            (b'<root attr="', b'"/>'),
            (b"<root><!--", b"--></root>"),
            (b"<root><![CDATA[", b"]]></root>"),
        ):
            with extra.open("wb") as stream:
                stream.write(start)
                for _ in range(80):
                    stream.write(b"T" * 65536)
                stream.write(end)
            if b"CDATA" in start:
                self.verify()
            else:
                with self.assertRaisesRegex(Problem, "XML_LIMIT"):
                    self.verify()
