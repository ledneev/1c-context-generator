"""Stable addresses and cross-references in the private publication register."""

import sqlite3
from collections import Counter
from collections.abc import Iterator

from .pages import Book, data, key, link, short, valid

LAYERS = {"base": "Основа", "extension": "Расширение"}
TREES = {"base": "base", "extension": "ext/001"}
STATUS = {
    "confirmed": "заимствование подтверждено",
    "root": "корни сопоставлены структурно",
    "candidate_name": "кандидат по имени",
    "probable_own": "вероятное добавление",
    "matched": "единственная согласованная цель",
    "conflict": "противоречие",
    "conditional": "условное объявление",
    "insufficient": "недостаточно сведений",
    "ambiguous": "несколько вариантов",
    "not_found": "цель не найдена",
    "unavailable": "текст недоступен",
}

MODULE = """
    SELECT m.*,o.qualified_name,o.name,o.kind,f.path,v.line AS version_line,
        v.raw_id,v.name AS version_name,vf.path AS version_path
    FROM modules m LEFT JOIN objects o ON o.id=m.object_id LEFT JOIN files f ON f.id=m.file_id
    LEFT JOIN versions v ON v.id=m.version_id LEFT JOIN files vf ON vf.id=v.file_id
"""

CHANGE = """
    SELECT c.*,a.kind,a.name AS annotation,a.line AS annotation_line,a.target,
        m.object_id AS source_object_id,m.id AS source_module_id,d.id AS source_method_id,
        d.file_id,d.line,d.end_line,d.name,o.qualified_name,f.path,m.role
    FROM changes c JOIN annotations a ON a.id=c.annotation_id
    JOIN methods d ON d.id=a.method_id JOIN modules m ON m.file_id=d.file_id
    JOIN files f ON f.id=m.file_id LEFT JOIN objects o ON o.id=m.object_id
    ORDER BY c.annotation_id
"""


def status(value: str) -> str:
    return f"{STATUS[value]} {data(value)}"


def identity(path: str) -> str:
    return path.rsplit("/", 1)[-1].removesuffix(".md")


def lines(first: int, last: int | None) -> str:
    return f"{first}–{last if last is not None else '?'}"


class Guide:
    def __init__(self, sql: sqlite3.Connection, book: Book) -> None:
        self.sql = sql
        self.book = book
        self.progress = book.progress
        self.db = book.db
        self.db.row_factory = sqlite3.Row
        self.paired = sql.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
        self.counts: Counter[str] = Counter()
        self.db.executescript("""
            CREATE TABLE cards(
                id INTEGER PRIMARY KEY, path TEXT UNIQUE, layer TEXT, kind TEXT, sort_name TEXT,
                duplicate INTEGER
            );
            CREATE INDEX by_name ON cards(sort_name,id);
            CREATE INDEX by_kind ON cards(kind,sort_name,id);
            CREATE TABLE references_xml(
                link_id INTEGER PRIMARY KEY, source INTEGER, target INTEGER
            );
            CREATE INDEX reverse_xml ON references_xml(target,link_id);
            CREATE TABLE units(id INTEGER PRIMARY KEY, path TEXT UNIQUE, sort_name TEXT);
            CREATE INDEX by_module ON units(sort_name,id);
            CREATE TABLE spans(
                file_id INTEGER, first INTEGER, last INTEGER, part INTEGER, path TEXT UNIQUE,
                PRIMARY KEY(file_id,last,part)
            ) WITHOUT ROWID;
            CREATE TABLE touched(
                scope TEXT, entity INTEGER, annotation_id INTEGER, path TEXT, status TEXT,
                PRIMARY KEY(scope,entity,annotation_id)
            ) WITHOUT ROWID;
        """)

    def prepare(self) -> None:
        self.progress.update(step="markdown_addresses")
        for row in self.sql.execute("""
            SELECT o.*,f.path,(SELECT count(*) FROM objects b
                WHERE b.layer=o.layer AND b.uuid=o.uuid)>1 AS duplicate
            FROM objects o JOIN files f ON f.id=o.file_id ORDER BY o.id
        """):
            self.progress.check()
            layer, kind = row["layer"], row["kind"]
            extra: tuple[str, ...] = ()
            if row["duplicate"]:
                extra = (row["path"], row["qualified_name"] or "", str(row["line"]), str(row["id"]))
            token = key(layer, kind, row["uuid"].lower(), *extra)
            path = f"{TREES[layer]}/objects/{token[:2]}/{token}.md"
            self._register(
                "INSERT OR IGNORE INTO cards VALUES(?,?,?,?,?,?)",
                (row["id"], path, layer, kind, (row["name"] or "").casefold(), row["duplicate"]),
            )
        for row in self.sql.execute(MODULE + " ORDER BY m.id"):
            self.progress.check()
            owner = self.card(row["object_id"]) if row["object_id"] else ""
            source = row["path"] or f"{row['version_name']}:{row['raw_id']}:{row['version_line']}"
            token = key(row["layer"], "module", owner, row["role"] or "", source)
            name = row["qualified_name"] or row["version_name"] or source
            self._register(
                "INSERT OR IGNORE INTO units VALUES(?,?,?)",
                (row["id"], f"modules/{token[:2]}/{token}.md", name.casefold()),
            )
        for row in self.sql.execute(CHANGE):
            self._touch(row)
        # A literal XML property can lead to one exact qualified name in its own layer.
        # Keep the original value even when there is no unique textual match.
        for row in self.sql.execute("""
            SELECT l.id,l.object_id,b.id FROM links l JOIN objects a ON a.id=l.object_id
            JOIN objects b ON b.layer=a.layer AND b.qualified_name=l.target
            WHERE l.relation='property' AND NOT EXISTS (
                SELECT 1 FROM objects c WHERE c.layer=a.layer AND c.qualified_name=l.target
                AND c.id!=b.id
            ) ORDER BY l.id
        """):
            self.db.execute("INSERT INTO references_xml VALUES(?,?,?)", tuple(row))
        self.db.commit()

    def _register(self, query: str, values: tuple) -> None:
        valid(self.db.execute(query, values).rowcount == 1)

    def _touch(self, row: sqlite3.Row) -> None:
        """Keep all candidate edges. Only one status denotes a confirmed method."""
        annotation = row["annotation_id"]
        token = key(self.unit(row["source_module_id"]), str(row["annotation_line"]), row["kind"])
        path = f"changes/c{token}.md"

        def add(scope: str, entity: int | None) -> None:
            if entity is not None:
                self.db.execute(
                    "INSERT OR IGNORE INTO touched VALUES(?,?,?,?,?)",
                    (scope, entity, annotation, path, row["status"]),
                )

        for scope in ("method", "module", "object"):
            add(scope, row[f"source_{scope}_id"])
            add(scope, row[f"base_{scope}_id"])
        for candidate in self.sql.execute(
            "SELECT base_method_id FROM method_candidates WHERE annotation_id=?", (annotation,)
        ):
            add("method", candidate[0])

    def changes(self, scope: str, item: int, source: str) -> Iterator[str]:
        if not self.paired:
            return
        for row in self.db.execute(
            "SELECT path,status FROM touched WHERE scope=? AND entity=? ORDER BY annotation_id",
            (scope, item),
        ):
            yield link(source, row["path"], "Изменение") + " · " + status(row["status"])

    def change(self, row: sqlite3.Row) -> str:
        return self.db.execute(
            "SELECT path FROM touched WHERE scope='method' AND entity=? AND annotation_id=?",
            (row["source_method_id"], row["annotation_id"]),
        ).fetchone()[0]

    def card(self, oid: int) -> str:
        return self.db.execute("SELECT path FROM cards WHERE id=?", (oid,)).fetchone()[0]

    def unit(self, mid: int) -> str:
        return self.db.execute("SELECT path FROM units WHERE id=?", (mid,)).fetchone()[0]

    def code(self, file_id: int, line: int) -> str:
        row = self.db.execute(
            """SELECT first,path FROM spans WHERE file_id=? AND last>=?
               ORDER BY last,part LIMIT 1""",
            (file_id, line),
        ).fetchone()
        valid(row is not None and row["first"] <= line)
        return row["path"]

    def module_origin(self, row: sqlite3.Row, source: str) -> str:
        title = row["qualified_name"] or row["version_name"]
        origin = f"{LAYERS[row['layer']]} · {short(title, 512)} · {data(row['role'])}"
        if row["object_id"]:
            origin += " · " + link(source, self.card(row["object_id"]), "Объект")
        else:
            origin += " · владелец не установлен"
        path = row["path"] or row["version_path"]
        where = (
            f"строка {row['version_line']}"
            if not row["path"]
            else f"строк {row['lines'] if row['lines'] is not None else '—'}"
        )
        return (
            origin + f"\n\nИсточник {short(path, 512)} · {where} · привязка {data(row['binding'])}"
            f" · ключ {data(identity(self.unit(row['id'])))}"
        )
