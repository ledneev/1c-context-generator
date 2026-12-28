"""A tiny in-memory example for --demo. Same BSL scanner, traversal and budget as real data."""

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .changes import relate_changes
from .context import Preview
from .context_pack import Selection, compose
from .context_source import LAYERS, CheckedFile, Choice, Library
from .graph import Graph
from .graph_cache import Cache
from .gui_model import Build
from .inventory import Inventory
from .modules import Modules
from .pipeline import Request
from .progress import Progress

_ORDER = """Процедура РассчитатьИтог(Знач Сумма, Итог) Экспорт
    Итог = Сумма - Скидки.РазмерСкидки(Сумма);
    ОкруглитьИтог(Итог);
КонецПроцедуры

Процедура ОкруглитьИтог(Итог)
    Итог = Окр(Итог, 2);
КонецПроцедуры"""
_DISCOUNT = """Функция РазмерСкидки(Сумма) Экспорт
    Возврат Сумма * Ставка(Сумма);
КонецФункции

Функция Ставка(Сумма)
    Возврат ?(Сумма >= 10000, 0.1, 0);
КонецФункции"""
_ADJUST = """&После("РассчитатьИтог")
Процедура Пример_ПослеРасчёта(Знач Сумма, Итог)
    Если Сумма >= 10000 Тогда
        Итог = Итог * 0.9;
    КонецЕсли;
КонецПроцедуры"""
_DATA = (
    ("base", "Document", "Заказ", "Documents/Заказ/Ext/ObjectModule.bsl", _ORDER),
    ("base", "CommonModule", "Скидки", "CommonModules/Скидки/Ext/Module.bsl", _DISCOUNT),
    ("extension", "Document", "Заказ", "Documents/Заказ/Ext/ObjectModule.bsl", _ADJUST),
)


class _Reader:
    def read(self, file: CheckedFile, start: int, end: int) -> str:
        value = next(
            data
            for layer, _, _, path, data in _DATA
            if (layer, path) == (file.layer, file.relative)
        )
        return "\n".join(value.split("\n")[start - 1 : end])


class Sample(Library):
    @contextmanager
    def connect(self, progress: Progress) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(":memory:")) as sql:
            modules = Modules(sql, progress, Inventory(sql, progress))
            sql.execute("CREATE TABLE mappings(object_id INTEGER,base_id INTEGER)")
            for i, (layer, kind, name, path, text) in enumerate(_DATA[: len(self.modules)], 1):
                reader = modules.layer(layer)
                reader.bsl(text)
                raw = text.encode()
                reader.file(path, len(raw), hashlib.sha256(raw).digest())
                meta = path.partition("/Ext/")[0] + ".xml"
                sql.execute(
                    "INSERT INTO files(id,layer,path,bytes,suffix,sha256,category) "
                    "VALUES(?,?,?,1,'.xml','','metadata')",
                    (10 + i, layer, meta),
                )
                sql.execute(
                    "INSERT INTO objects VALUES(?,?,?,NULL,0,1,?,'',?,?,'core')",
                    (i, layer, 10 + i, kind, name, kind + "." + name),
                )
                sql.execute("UPDATE modules SET object_id=?,binding='path' WHERE file_id=?", (i, i))
            if self.request.cfe:
                sql.execute("INSERT INTO mappings VALUES(3,1)")
            relate_changes(sql, progress)
            sql.row_factory = sqlite3.Row
            yield sql


def sample(build: Build) -> Library:
    build.begin(2)
    build.progress.update(step="context_modules")
    request = Request(Path("demo.cf"), Path("demo.cfe") if build.form.cfe else None)
    options = tuple(
        Choice(i, f"{kind}.{name}   ·   {LAYERS[layer]}")
        for i, (layer, kind, name, _, _) in enumerate(_DATA, 1)
        if layer == "base" or request.cfe
    )
    return Sample(request, "", "", options, ())


def illustrate(library: Library, options: Selection, progress: Progress) -> Preview:
    assert isinstance(library, Sample)
    with library.connect(progress) as sql:
        packet = compose(Graph(sql, _Reader(), Cache()), options, progress)
        return Preview(packet, library, (), 0)
