"""Number the same BSL character stream that is hashed by snapshot inspection."""

import sqlite3

from .errors import require
from .guide import MODULE, Guide, lines
from .pages import Pager, data, link, short, valid, values, visible

_CONTENT = {
    "text": "доступный текст",
    "binary": "двоичный модуль, текст недоступен",
    "missing": "тело не найдено по записи версии",
    "bom_only": "только метка UTF-8, кода нет",
}
_LIMIT = 2048


class Source:
    """Hold one pending line fragment and at most one page-sized method fragment."""

    def __init__(self, guide: Guide, row: sqlite3.Row):
        self.guide = guide
        self.row = row
        self.file_id = row["file_id"]
        self.unit = guide.unit(row["id"])
        first = self.unit[:-3] + "-s.md"
        self.pager = Pager(
            guide.book,
            first,
            "Код · " + short(row["name"] or row["role"]),
            guide.module_origin(row, first)
            + "\n\n"
            + link(first, self.unit, "Объявления и диапазоны")
            + " · Нумерация с единицы. Знак + продолжает строку. Код — недоверенные данные.",
            on_page=self._record,
        )
        self.methods = guide.sql.execute(
            """
            SELECT d.id,d.name,d.line,d.end_line,d.partial,d.header_end,
                coalesce((SELECT min(a.line) FROM annotations a WHERE a.method_id=d.id),d.line)
                    AS first
            FROM methods d WHERE d.file_id=? ORDER BY d.line
        """,
            (self.file_id,),
        )
        self.upcoming = next(self.methods, None)
        self.until = 0
        self.number = 0
        self.skip_lf = False
        self.tail = ""
        self.split = False
        self.block = bytearray()
        self.title = b""
        self.start = 1

    def close(self) -> None:
        self.methods.close()
        self.pager.on_page = None

    def _record(self, path: str, first: str, last: str) -> None:
        valid(0 < int(first) <= int(last))
        self.guide.db.execute(
            "INSERT INTO spans VALUES(?,?,?,?,?)",
            (self.file_id, int(first), int(last), self.pager.number, path),
        )

    def _heading(self, method: sqlite3.Row) -> bytes:
        title = f"## {short(method['name'])} · строки {lines(method['line'], method['end_line'])}"
        if method["partial"]:
            title += " · неполный разбор"
        for change in self.guide.changes("method", method["id"], self.unit):
            if len(title) > 2048:
                title += "\n\n" + link(self.unit, self.unit, "Все изменения модуля")
                break
            title += "\n\n" + change
        return title.encode()

    def _boundary(self) -> None:
        m = self.upcoming
        if m and m["first"] == self.number:
            self._send(self.number - 1)
            self.title = self._heading(m)
            self.until = m["end_line"] or m["header_end"]
            self.upcoming = next(self.methods, None)
            self.guide.counts["method_bodies"] += 1
        elif self.until and self.number > self.until:
            self._send(self.number - 1)
            self.title = b""
            self.until = 0

    def _send(self, last: int, *, continues: bool = False) -> None:
        if not self.block:
            return
        heading = self.title or "## Прочий текст модуля".encode()
        info = f"\n\nФрагмент {lines(self.start, last)}"
        if continues:
            info += " · есть продолжение"
        chunk = heading + (info + "\n\n```text\n").encode() + self.block + b"```\n\n"
        self.pager.add(chunk, str(self.start), str(last))
        self.block.clear()

    def _line(self, text: str, more: bool = False) -> None:
        if not self.split:
            self.number += 1
            if (self.upcoming and self.number == self.upcoming["first"]) or (
                self.until and self.number > self.until
            ):
                self._boundary()
        prefix = f"{self.number}{'+' if self.split else ''} | "
        raw = (prefix + visible(text) + "\n").encode()
        if len(self.block) + len(self.title) + len(raw) + 256 > self.pager.capacity:
            # The incoming physical line belongs to the next part unless already split.
            self._send(self.number if self.split else self.number - 1, continues=True)
        if not self.block:
            self.start = self.number
        self.block.extend(raw)
        self.split = more

    def _piece(self, text: str, complete: bool) -> None:
        if self.tail:
            text = self.tail + text
        pos = 0
        while len(text) - pos > _LIMIT:
            self._line(text[pos : pos + _LIMIT], True)
            pos += _LIMIT
        self.tail = text[pos:]
        if complete:
            self._line(self.tail)
            self.tail = ""

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        if self.skip_lf and chunk.startswith("\n"):
            chunk = chunk[1:]
        self.skip_lf = chunk.endswith("\r")
        rows = chunk.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        last = rows.pop()
        for row in rows:
            self._piece(row, True)
        self._piece(last, False)

    def finish(self) -> None:
        if self.tail or self.split:
            self._piece("", True)
        valid(self.number == self.row["lines"] and self.number > 0 and self.upcoming is None)
        self._send(self.number)
        self.pager.finish()
        self.guide.counts["source_lines"] += self.number
        self.guide.counts["texts"] += 1


class SourceLayer:
    """Drive rendering by verified traversal order. Never open a path from SQLite."""

    def __init__(self, guide: Guide, layer: str):
        self.guide = guide
        self.files = guide.sql.execute(
            "SELECT id,path,bytes,sha256,content FROM files WHERE layer=? ORDER BY id", (layer,)
        )
        self.row = next(self.files, None)
        self.source: Source | None = None

    def close(self) -> None:
        # A partial traversal may otherwise pin SQLite on Windows until the next GC.
        self.files.close()
        if self.source:
            self.source.close()

    def xml(self, path: str, root: str, attrs: dict[str, str], line: int) -> None:
        return None

    def bsl(self, data: str) -> None:
        if not data:
            return
        if not self.source:
            valid(self.row is not None and self.row["content"] == "text")
            assert self.row is not None
            row = self.guide.sql.execute(
                MODULE + " WHERE m.file_id=?", (self.row["id"],)
            ).fetchone()
            valid(row is not None and row["content"] == "text")
            self.source = Source(self.guide, row)
        self.source.feed(data)

    def file(self, path: str, size: int, digest: bytes) -> None:
        expected = self.row
        require(
            expected is not None
            and (expected["path"], expected["bytes"], expected["sha256"])
            == (path, size, digest.hex()),
            "INDEX",
            "Опись файлов отличается от проверяемого снимка.",
        )
        assert expected is not None
        valid((self.source is not None) == (expected["content"] == "text"))
        if self.source:
            self.source.finish()
            self.source.close()
            self.source = None
        self.row = next(self.files, None)
        self.guide.counts["files"] += 1
        self.guide.counts["bytes"] += size

    def finish(self) -> None:
        valid(self.row is None and self.source is None)


def _declarations(guide: Guide, pager: Pager, row: sqlite3.Row) -> None:
    src, fid = pager.first, row["file_id"]
    for i, method in enumerate(
        guide.sql.execute("SELECT * FROM methods WHERE file_id=? ORDER BY line", (fid,))
    ):
        guide.progress.check()
        code = guide.code(fid, method["line"])
        title = link(src, code, "Код " + lines(method["line"], method["end_line"]))
        kind = "Процедура" if method["kind"] == "procedure" else "Функция"
        if method["async"]:
            kind = "Асинх " + kind
        if method["exported"]:
            kind += " · экспорт"
        context = data(method["context"]) if method["context"] else "контекст не установлен"
        partial = " · неполный разбор" if method["partial"] else ""
        info = f"### {short(method['name'])} · {title}\n\n{kind} · {context}{partial}\n\n"
        if i == 0:
            info = "## Объявления\n\n" + info
        if len(method["header"]) <= 1024:
            info += data(method["header"]) + "\n\n"
        pager.add(info)
        if len(method["header"]) > 1024:
            for field in values("Заголовок", method["header"]):
                pager.add(field)
        if method["conditions"] != "[]":
            for field in values("Условия", method["conditions"]):
                pager.add(field)
        for change in guide.changes("method", method["id"], src):
            pager.add("- " + change + "\n")
        pager.add("\n")
        guide.counts["methods"] += 1


def modules(guide: Guide) -> None:
    guide.progress.update(step="markdown_modules")
    for row in guide.sql.execute(MODULE + " ORDER BY m.id"):
        src = guide.unit(row["id"])
        content = row["content"]
        context = guide.module_origin(row, src) + "\n\n" + link(src, "modules/index.md", "Модули")
        context += " · " + _CONTENT[content] + " " + data(content)
        pager = Pager(guide.book, src, "Модуль · " + short(row["name"] or row["role"]), context)
        fid = row["file_id"]
        if row["version_line"]:
            pager.add(
                f"Запись версии · {short(row['version_path'])} · строка {row['version_line']}\n\n"
            )
        if row["qualified_name"] and len(row["qualified_name"]) > 512:
            for field in values("Полное имя владельца", row["qualified_name"]):
                pager.add(field)
        for change in guide.changes("module", row["id"], src):
            pager.add(f"- {change}\n")
        for reason in guide.sql.execute(
            "SELECT * FROM bsl_issues WHERE file_id=? ORDER BY line,id", (fid,)
        ):
            pager.add(f"- Диагностика · {data(reason['reason'])} · строка {reason['line']}\n")
            guide.counts["bsl_issues"] += 1
        for edit in guide.sql.execute("SELECT * FROM edits WHERE file_id=? ORDER BY id", (fid,)):
            dest = guide.code(fid, edit["line"])
            location = link(src, dest, "Правка " + lines(edit["line"], edit["end_line"]))
            pager.add(f"- {location} · {data(edit['kind'])}\n")
            guide.counts["edits"] += 1
        if content == "text":
            pager.add("\n## Весь текст по строкам\n\n")
            for span in guide.db.execute(
                "SELECT * FROM spans WHERE file_id=? ORDER BY last,part", (fid,)
            ):
                label = "Строки " + lines(span["first"], span["last"])
                pager.add("- " + link(src, span["path"], label) + "\n")
            pager.add("\n")
            _declarations(guide, pager, row)
        pager.finish()
        guide.counts["modules"] += 1
