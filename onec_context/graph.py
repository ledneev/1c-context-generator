"""Resolve a small frontier against the immutable index, never a global call graph."""

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from .calls import MANAGERS, Reference
from .context_source import LAYERS, CheckedFile
from .errors import require
from .graph_cache import Cache

Key = tuple[str, int]


class Reader(Protocol):
    def read(self, file: CheckedFile, start: int, end: int) -> str | None: ...


@dataclass(frozen=True)
class Node:
    key: Key
    layer: str
    title: str
    path: str
    first: int
    end: int
    code: str | None
    owner: int | None
    file_id: int
    warning: str = ""

    @property
    def label(self) -> str:
        return LAYERS[self.layer] + " · " + self.title


@dataclass(frozen=True)
class Link:
    kind: str
    hint: str
    line: int
    target: Key | None = None
    issue: str = ""


class Graph:
    def __init__(self, sql: sqlite3.Connection, reader: Reader, cache: Cache):
        self.sql = sql
        self.reader = reader
        self.cache = cache
        self.objects: dict[tuple[str, str], dict[str, int | None]] = {}
        self.whole: tuple[int, Key] | None = None

    def root(self, module: int, method: int | None) -> Key:
        row = self.sql.execute(
            "SELECT file_id FROM modules WHERE id=? AND content='text'", (module,)
        ).fetchone()
        require(row, "NO_CODE", "Нужен текстовый модуль из выбранного индекса.")
        if method is None:
            self.whole = row[0], ("module", module)
            return self.whole[1]
        require(
            self.sql.execute(
                "SELECT 1 FROM methods WHERE id=? AND file_id=?", (method, row[0])
            ).fetchone(),
            "NO_CODE",
            "Метод не принадлежит выбранному модулю.",
        )
        return "method", method

    def _method(self, method: int, file: int) -> Key:
        return self.whole[1] if self.whole and file == self.whole[0] else ("method", method)

    def load(self, key: Key) -> Node:
        kind, ident = key
        if kind == "object":
            return self._metadata(ident)
        method = None
        if kind == "method":
            method = self.sql.execute(
                """
                SELECT file_id,name,line,end_line,partial,conditions,
                 (SELECT min(line) FROM annotations a WHERE a.method_id=d.id) AS annotation
                FROM methods d WHERE id=?
            """,
                (ident,),
            ).fetchone()
            require(method and method["end_line"], "NO_CODE", "Нет полных границ метода.")
        clause = "m.file_id=?" if method else "m.id=?"
        row = self.sql.execute(
            """
            SELECT m.layer,m.object_id,m.lines,m.binding,m.role,f.path,f.bytes,f.id,f.sha256,
             coalesce(o.qualified_name,f.path) AS owner
            FROM modules m JOIN files f ON f.id=m.file_id LEFT JOIN objects o ON o.id=m.object_id
            WHERE m.content='text' AND f.layer=m.layer AND """
            + clause,
            (method["file_id"] if method else ident,),
        ).fetchone()
        require(row and row["lines"], "NO_CODE", "Нет текста модуля.")
        first = (method["annotation"] or method["line"]) if method else 1
        end = method["end_line"] if method else row["lines"]
        name = row["owner"] + " · " + (row["role"] or "module")
        if method:
            name += " · " + method["name"] + "()"
        require(1 <= first <= end <= row["lines"], "INDEX", "Неверные границы метода.")
        file = CheckedFile(row["layer"], row["path"], row["bytes"], row["sha256"])
        text = self.reader.read(file, first, end)
        notes = []
        if row["binding"] not in ("path", "verified"):
            notes.append("владелец не подтверждён")
        if method and (method["partial"] or method["conditions"] != "[]"):
            notes.append("неполное или условное объявление")
        if self.sql.execute(
            "SELECT 1 FROM bsl_issues WHERE file_id=? LIMIT 1", (row["id"],)
        ).fetchone():
            notes.append("в модуле есть замечания к разбору")
        return Node(
            key,
            row["layer"],
            name,
            row["path"],
            first,
            end,
            text,
            row["object_id"],
            row["id"],
            ", ".join(notes),
        )

    def _metadata(self, oid: int) -> Node:
        row = self.sql.execute(
            """
            SELECT o.layer,o.line,o.qualified_name,o.name,o.kind,o.file_id,f.path,o.coverage
            FROM objects o JOIN files f ON f.id=o.file_id WHERE o.id=?
        """,
            (oid,),
        ).fetchone()
        require(row, "INDEX", "Нет объекта индекса.")
        children = self.sql.execute(
            """
            SELECT c.kind,c.name,c.line,cf.path, (SELECT group_concat(x.target, ', ') FROM (
              SELECT target FROM links WHERE object_id=c.id AND relation='type' ORDER BY id LIMIT 4
            ) x) AS types
            FROM objects c JOIN files cf ON cf.id=c.file_id WHERE c.owner_id=? ORDER BY c.id LIMIT 41
        """,
            (oid,),
        ).fetchall()
        details = [
            f"{kind}.{name}"
            + (f" · {path}" if path != row["path"] else "")
            + f" · строка {line}"
            + (f" · {types[:240]}" if types else "")
            for kind, name, line, path, types in children[:40]
        ]
        note = "первые 40 дочерних элементов" if len(children) > 40 else ""
        return Node(
            ("object", oid),
            row["layer"],
            row["qualified_name"] or row["kind"],
            row["path"],
            row["line"],
            row["line"],
            "\n".join(details) or "В индексе нет дочерних элементов.",
            oid,
            row["file_id"],
            note,
        )

    def _find(self, layer: str, kind: str, name: str) -> int | None:
        # SQLite NOCASE is ASCII-only. Fold just the requested kind, once per traversal.
        key = layer, kind
        if key not in self.objects:
            names: dict[str, int | None] = {}
            for oid, title in self.sql.execute(
                """
                SELECT id,name FROM objects WHERE layer=? AND kind=? AND inline=0 AND name IS NOT NULL
            """,
                key,
            ):
                folded = title.casefold()
                names[folded] = oid if folded not in names else None
            self.objects[key] = names
        by_name = self.objects[key]
        folded = name.casefold()
        if folded not in by_name and layer == "extension":
            return self._find("base", kind, name)
        return by_name.get(folded)

    def _resolve(self, node: Node, ref: Reference, params: set[str]) -> Link:
        parts = ref.path.casefold().split(".")
        hint, line = ref.path, ref.line
        if ref.kind == "dynamic" or (len(parts) > 1 and parts[0] in params):
            return Link("вызов", hint, line, issue="динамический вызов или переменная")
        if ref.kind == "object":
            oid = self._find(node.layer, MANAGERS[parts[0]], parts[1])
            return Link(
                "метаданные",
                hint,
                line,
                ("object", oid) if oid else None,
                "" if oid else "нет единственного объекта",
            )
        local = len(parts) == 1
        file_id = node.file_id
        if not local:
            if len(parts) == 2 and parts[0] not in MANAGERS:
                oid = self._find(node.layer, "CommonModule", parts[0])
                role = "common"
            elif len(parts) == 3 and parts[0] in MANAGERS:
                oid = self._find(node.layer, MANAGERS[parts[0]], parts[1])
                role = "manager"
            else:
                return Link("вызов", hint, line, issue="не определён тип получателя")
            candidates = self.sql.execute(
                """
                SELECT file_id,binding,content FROM modules WHERE object_id=? AND role=? LIMIT 2
            """,
                (oid, role),
            ).fetchall()
            if (
                len(candidates) != 1
                or candidates[0][1] not in ("verified", "path")
                or candidates[0][2] != "text"
            ):
                return Link("вызов", hint, line, issue="нет однозначного текстового модуля")
            file_id = candidates[0][0]
        rows = self.sql.execute(
            """
            SELECT id,end_line,partial,conditions,exported FROM methods
            WHERE file_id=? AND name_key=? LIMIT 2
        """,
            (file_id, parts[-1]),
        ).fetchall()
        if not rows:
            return Link("вызов", hint, line, issue="нет объявления в области поиска")
        if len(rows) != 1:
            return Link("вызов", hint, line, issue="несколько объявлений")
        mid, end, partial, conditions, exported = rows[0]
        if partial or not end or conditions != "[]":
            return Link("вызов", hint, line, issue="условное или неполное объявление")
        if not local and not exported:
            return Link("вызов", hint, line, issue="метод без Экспорт")
        return Link("вызов", hint, line, self._method(mid, file_id))

    def _changes(self, node: Node) -> Iterator[Link]:
        method = node.key[0] == "method"
        test = "d.id=?" if method else "d.file_id=?"
        value = node.key[1] if method else node.file_id
        if node.layer == "extension":
            rows = self.sql.execute(
                """
                SELECT a.name,a.target,a.line,c.status,c.base_method_id,m.file_id
                FROM methods d JOIN annotations a ON a.method_id=d.id
                JOIN changes c ON c.annotation_id=a.id LEFT JOIN modules m ON m.id=c.base_module_id
                WHERE """
                + test
                + " ORDER BY a.id",
                (value,),
            )
        else:
            rows = self.sql.execute(
                """
                SELECT a.name,a.target,d.line,c.status,a.method_id,e.file_id
                FROM methods d JOIN method_candidates k ON k.base_method_id=d.id
                JOIN changes c ON c.annotation_id=k.annotation_id
                JOIN annotations a ON a.id=c.annotation_id JOIN methods e ON e.id=a.method_id
                WHERE """
                + test
                + " ORDER BY a.id",
                (value,),
            )
        for name, target, line, status, mid, fid in rows:
            hint = f"&{name}({target or '?'})"
            if status == "matched" and mid and fid:
                yield Link("изменение", hint, line, self._method(mid, fid))
            else:
                yield Link("изменение", hint, line, issue="связь с основой · " + status)

    def links(self, node: Node, *, changes: bool, metadata: bool, calls: bool) -> Iterator[Link]:
        if node.key[0] == "object":
            if metadata:
                yield from self._types(node)
            return
        if changes:
            yield from self._changes(node)
        if metadata and node.owner is not None:
            yield Link("владелец", node.title, 0, ("object", node.owner))
        if not (calls or metadata) or not node.code:
            return
        params: set[str] = set()
        if node.key[0] == "method":
            row = self.sql.execute(
                "SELECT params FROM methods WHERE id=?", (node.key[1],)
            ).fetchone()
            params = {p["name"].casefold() for p in json.loads(row[0])}
        refs = self.cache.references(node.code, node.first)
        for ref in refs.items:
            enabled = metadata if ref.kind == "object" else calls
            if enabled and node.key[0] == "module" and "." in ref.path:
                scope = self.sql.execute(
                    """
                    SELECT end_line,params FROM methods WHERE file_id=? AND line<=?
                    ORDER BY line DESC LIMIT 1
                """,
                    (node.file_id, ref.line),
                ).fetchone()
                params = (
                    {p["name"].casefold() for p in json.loads(scope[1])}
                    if scope and scope[0] and ref.line <= scope[0]
                    else set()
                )
            if enabled:
                yield self._resolve(node, ref, params)
        if refs.truncated:
            yield Link("лимит", node.title, 0, issue="достигнут предел ссылок в блоке")

    def _types(self, node: Node) -> Iterator[Link]:
        rows = self.sql.execute(
            """
            SELECT DISTINCT l.target,l.line FROM objects o
            JOIN links l ON l.object_id=o.id AND l.relation='type'
            WHERE o.owner_id=? AND o.file_id=? ORDER BY l.line,l.target LIMIT 81
        """,
            (node.owner, node.file_id),
        )
        for n, (target, line) in enumerate(rows):
            if n == 80:
                yield Link("лимит", node.title, 0, issue="достигнут предел типов")
                break
            kind, _, name = target.removeprefix("cfg:").partition(".")
            if not name or not kind.endswith("Ref"):
                continue
            oid = self._find(node.layer, kind[:-3], name)
            yield Link(
                "тип",
                target,
                line,
                ("object", oid) if oid else None,
                "" if oid else "неоднозначный или неизвестный тип",
            )
