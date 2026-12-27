"""Events must describe exactly the bytes checked by the snapshot reader."""

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from onec_context.errors import Problem
from onec_context.integrity import inspect_tree
from onec_context.pipeline import export, open_snapshot, reuse
from onec_context.progress import Progress
from tests.synthetic import DUMP, MD, MODULE, OBJECT, Sandbox, make_tree


class Recorder:
    def __init__(self) -> None:
        self.files: dict[str, tuple[int, bytes]] = {}
        self.tags: list[tuple[str, int]] = []
        self.bodies: list[str] = []
        self.ends: list[str] = []
        self.chunks: list[str] = []

    def bsl(self, data: str) -> None:
        self.chunks.append(data)

    def xml(self, path: str, root: str, attrs: dict[str, str], line: int) -> "Recorder | None":
        self.tags.append((root, line))
        return self if root.startswith(MD + "|") else None

    def start(self, tag: str, attrs: dict[str, str], line: int) -> None:
        self.tags.append((tag, line))

    def text(self, data: str) -> None:
        self.bodies.append(data)

    def end(self, tag: str) -> None:
        self.ends.append(tag)

    def file(self, path: str, size: int, digest: bytes) -> None:
        self.files[path] = (size, digest)


class SnapshotTests(Sandbox):
    def test_consumers_share_verification_pass(self) -> None:
        base = self.root / "base"
        make_tree(base)
        (base / "extra.xml").write_bytes(b"<other><hidden/></other>")
        xml = base / f"CommonModules/{OBJECT}.xml"
        data = xml.read_bytes().replace(b"<Name>", b"\n<Name>")
        xml.write_bytes(data)
        expected = inspect_tree(base, "base", Progress())
        reader = Recorder()
        read = Path.open
        with patch.object(Path, "open", autospec=True, side_effect=read) as opening:
            actual = inspect_tree(base, "base", Progress(), reader)
        self.assertEqual(opening.call_count, expected["files"])
        self.assertEqual("".join(reader.chunks), (base / MODULE).read_bytes().decode("utf-8-sig"))
        self.assertEqual(expected, actual)
        self.assertEqual(len(reader.files), expected["files"])
        self.assertEqual(
            reader.files[xml.relative_to(base).as_posix()],
            (len(data), hashlib.sha256(data).digest()),
        )
        self.assertIn((MD + "|Name", 2), reader.tags)
        self.assertIn((DUMP + "|ConfigDumpInfo", 1), reader.tags)
        self.assertNotIn(("hidden", 1), reader.tags)
        self.assertIn(MD + "|ChildObjects", reader.ends)
        self.assertIn(OBJECT, "".join(reader.bodies))

    def test_sealed_stage_two_snapshot_is_read_only(self) -> None:
        self.simulate()
        run = export(self.request)
        manifest = self.last_manifest()
        manifest["tool_version"] = "0.2.0"
        data = json.dumps(manifest).encode()
        (run / "run.json").write_bytes(data)
        (run / "complete.sha256").write_text(hashlib.sha256(data).hexdigest(), encoding="ascii")
        self.select.reset_mock()
        self.invoke.reset_mock()
        collectors = {"base": Recorder(), "extension": Recorder()}
        with open_snapshot(self.request, run.name, Progress()) as snapshot:
            snapshot.inspect(collectors.__getitem__)
        self.assertIn(MODULE.as_posix(), collectors["extension"].files)
        self.assertIn(MODULE.as_posix(), collectors["base"].files)
        self.assertEqual(reuse(self.request, run.name), run)
        self.assertEqual((run / "run.json").read_bytes(), data)
        self.select.assert_not_called()
        self.invoke.assert_not_called()

    def test_input_change_before_consumer_finishes(self) -> None:
        self.simulate()
        run = export(self.request)
        with (
            self.assertRaisesRegex(Problem, "INPUT_CHANGED"),
            open_snapshot(self.request, run.name, Progress()) as snapshot,
        ):
            snapshot.inspect()
            self.cfe.write_bytes(b"synthetic new data")

    def test_consumers_cannot_finish_without_checks(self) -> None:
        self.simulate()
        run = export(self.request)
        with (
            self.assertRaisesRegex(Problem, "INTEGRITY"),
            open_snapshot(self.request, run.name, Progress()),
        ):
            pass

    def test_unknown_export_version_rejected_before_visiting(self) -> None:
        self.simulate()
        run = export(self.request)
        manifest = self.last_manifest()
        manifest["layers"]["base"]["xml_version"] = "unknown"
        data = json.dumps(manifest).encode()
        (run / "run.json").write_bytes(data)
        (run / "complete.sha256").write_text(hashlib.sha256(data).hexdigest(), encoding="ascii")
        with (
            self.assertRaisesRegex(Problem, "MANIFEST"),
            open_snapshot(self.request, run.name, Progress()),
        ):
            self.fail("An incompatible format reached the consumer")
