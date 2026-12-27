"""A small synthetic navigation route. No external files or application data."""

import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from onec_context.index import build_index
from onec_context.pipeline import export
from tests.synthetic import Sandbox, add_metadata, make_tree
from tests.test_modules import insert, write

BODY = "Catalogs/SpecCatalog/Ext/ObjectModule.bsl"
BASE = (
    "Процедура СинтетикаМаршрут(Знач Арг = 1) Экспорт\r\n"
    "// Здесь тестовый текст\r\nКонецПроцедуры\r\n"
    "#Если Тест Тогда\nФункция СпецУсловие()\nКонецФункции\n#КонецЕсли\n"
    "Procedure TestDifferent(Val X = 1)\rEndProcedure"
)
EXT = (
    '&Перед("СинтетикаМаршрут")\nПроцедура ТестВставки(Знач Передан = 1)\n'
    "#Вставка\n// дополнение\n#КонецВставки\nКонецПроцедуры\n"
    '&Instead("СпецУсловие")\nFunction TestVariant()\nEndFunction\n'
    '&After("TestDifferent")\nProcedure TestMismatch(Val X)\nEndProcedure\n'
)


def sample(root: Path, extension: bool, base: str = BASE, ext: str = EXT) -> None:
    make_tree(root, extension)
    add_metadata(root)
    write(root / BODY, ext if extension else base)
    path = root / "Catalogs/SpecCatalog.xml"
    if extension:
        text = path.read_text("utf-8-sig").replace(str(UUID(int=100)), str(UUID(int=10)))
        write(path, text)
        insert(
            path,
            "</ChildObjects></Catalog>",
            f'<Attribute uuid="{UUID(int=223)}"><Properties><Name>SpecAddition</Name>'
            "</Properties></Attribute>",
        )
        insert(
            root / "ConfigDumpInfo.xml",
            "</ConfigVersions>",
            f'<Metadata name="Catalog.SpecCatalog.Attribute.SpecAddition" id="{UUID(int=223)}"'
            ' configVersion="test"/>',
        )
    else:
        insert(
            root / "ConfigDumpInfo.xml",
            "</ConfigVersions>",
            f'<Metadata name="Catalog.SpecCatalog.ManagerModule" id="{UUID(int=10)}.part"'
            ' configVersion="test"/>',
        )


def links(root: Path, page: Path) -> list[Path]:
    """Only links in hand-picked simple fixtures. Independent of the renderer."""
    result = []
    for address in re.findall(r"\]\(([^)]+\.md)\)", page.read_text(encoding="utf-8")):
        path = (page.parent / address).resolve()
        assert path.is_relative_to(root) and path.is_file(), page.name
        result.append(path)
    return result


class MarkdownCase(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.simulate()
        self.out = self.root / "Итог 100% #1"

    def prepare(self, base: str = BASE, ext: str = EXT, *, paired: bool = True) -> None:
        def fixture(folder: Path, extension: bool) -> None:
            sample(folder, extension, base, ext)

        if not paired:
            self.request = replace(self.request, cfe=None)
        with patch("tests.synthetic.make_tree", side_effect=fixture):
            self.snapshot = export(self.request)
        self.index = build_index(self.request, self.snapshot.name)
        self.select.reset_mock()
        self.invoke.reset_mock()
