"""Tiny, invented inputs for testing the boundary with Designer."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from onec_context.designer import Command
from onec_context.discovery import Platform
from onec_context.pipeline import Request
from onec_context.progress import Progress

MD = "http://v8.1c.ru/8.3/MDClasses"
DUMP = "http://v8.1c.ru/8.3/xcf/dumpinfo"
OBJECT = "СинтетикаДляТеста"
MODULE = Path("CommonModules") / OBJECT / "Ext" / "Module.bsl"


def make_tree(root: Path, extension: bool = False) -> None:
    root.mkdir(exist_ok=True)
    name = "SyntheticLayer" if extension else "SyntheticBase"
    uid = UUID(int=1 + int(extension))
    oid = UUID(int=3 + int(extension))
    purpose = (
        "<ConfigurationExtensionPurpose>Customization</ConfigurationExtensionPurpose>"
        if extension
        else ""
    )
    header = f'<MetaDataObject xmlns="{MD}" version="2.20">'
    (root / "Configuration.xml").write_text(
        f'{header}<Configuration uuid="{uid}"><Properties><Name>{name}</Name>'
        f"{purpose}</Properties><ChildObjects><CommonModule>{OBJECT}</CommonModule>"
        "</ChildObjects></Configuration></MetaDataObject>",
        encoding="utf-8-sig",
    )
    (root / "ConfigDumpInfo.xml").write_text(
        f'<ConfigDumpInfo xmlns="{DUMP}" format="Hierarchical" version="2.20">'
        f'<ConfigVersions><Metadata name="Configuration.{name}" id="{uid}" configVersion="a"/>'
        f'<Metadata name="CommonModule.{OBJECT}" id="{oid}" configVersion="b"/>'
        "</ConfigVersions></ConfigDumpInfo>",
        encoding="utf-8-sig",
    )
    (root / MODULE).parent.mkdir(parents=True)
    (root / MODULE).write_text("// Synthetic\n", encoding="utf-8-sig")
    (root / f"CommonModules/{OBJECT}.xml").write_text(
        f'{header}<CommonModule uuid="{oid}"><Properties><Name>{OBJECT}</Name>'
        "</Properties></CommonModule></MetaDataObject>",
        encoding="utf-8-sig",
    )


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        source = self.root / "Мои примеры"
        source.mkdir()
        self.cf = source / "Вход файл.CF"
        self.cfe = source / "Мой тест.cfe"
        self.cf.write_bytes(b"synthetic CF")
        self.cfe.write_bytes(b"synthetic CFE")
        self.work = self.root / "work"
        self.request = Request(cf=self.cf, cfe=self.cfe, work=self.work)
        self.platform = Platform(
            self.root / "Installed software" / "1cv8t.exe", "8.3.27.1508", "x86"
        )
        self.calls: list[Command] = []

    def simulate(self) -> None:
        self.select = self.enterContext(
            patch("onec_context.pipeline.select_platform", return_value=self.platform)
        )
        self.invoke = self.enterContext(
            patch("onec_context.designer.invoke", side_effect=self.success)
        )
        self.enterContext(patch("onec_context.storage.free_bytes", return_value=100 << 30))
        self.enterContext(patch("onec_context.pipeline.check_length"))

    def success(
        self, command: Command, root: Path, progress: Progress, record: dict, timeout: float | None
    ) -> int:
        self.calls.append(command)
        command.log.write_bytes(b"\xef\xbb\xbf")
        command.result.write_text("0\n", encoding="utf-8-sig")
        args = command.args
        if args[1] == "CREATEINFOBASE":
            (root / "ib" / "1Cv8.1CD").write_bytes(b"synthetic database")
        if "/DumpConfigToFiles" in args:
            make_tree(Path(args[args.index("/DumpConfigToFiles") + 1]), "-Extension" in args)
        return 0

    def last_manifest(self) -> dict:
        manifests = list(self.work.glob("*/run.json"))
        self.assertEqual(len(manifests), 1)
        return json.loads(manifests[0].read_text(encoding="utf-8"))
