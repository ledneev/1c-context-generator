"""Private, paged BSL and cross-layer reports. Query structure is never taken from input."""

import json
import sqlite3
from collections.abc import Iterator

from .changes import signature_differences
from .errors import require
from .index import SCHEMA

_MODULES = """
    SELECT m.id,m.layer,m.object_id,o.qualified_name,m.role,m.content,m.binding,m.lines,
           m.file_id,f.path,m.version_id,v.line AS version_line,vf.path AS version_path,
           (SELECT count(*) FROM methods d WHERE d.file_id=m.file_id) AS methods,
           (SELECT count(*) FROM bsl_issues i WHERE i.file_id=m.file_id) AS issues
    FROM modules m LEFT JOIN files f ON f.id=m.file_id LEFT JOIN objects o ON o.id=m.object_id
    LEFT JOIN versions v ON v.id=m.version_id LEFT JOIN files vf ON vf.id=v.file_id
"""
_METHODS = """
    SELECT d.id,m.id AS module_id,m.layer,m.role,m.object_id,o.qualified_name,f.path,
           d.name,d.kind,d.line,d.header_end,d.end_line,d.header,d.params,
           d.async,d.exported,d.context,d.conditions,d.partial
    FROM methods d JOIN modules m ON m.file_id=d.file_id
    JOIN files f ON f.id=d.file_id LEFT JOIN objects o ON o.id=m.object_id
"""
_MAPPINGS = """
    SELECT x.object_id,x.base_id,x.status,x.reason,o.kind,o.qualified_name,o.uuid,f.path,o.line,
           o.owner_id,b.qualified_name AS base_name,b.uuid AS base_uuid,bf.path AS base_path,
           b.line AS base_line,t.value AS belonging,t.line AS belonging_line,
           r.value AS target_uuid,r.line AS reference_line,p.value AS keep_ids,p.line AS policy_line,
           (SELECT count(*) FROM object_candidates z WHERE z.object_id=x.object_id) AS candidates
    FROM mappings x JOIN objects o ON o.id=x.object_id JOIN files f ON f.id=o.file_id
    LEFT JOIN objects b ON b.id=x.base_id LEFT JOIN files bf ON bf.id=b.file_id
    LEFT JOIN properties t ON t.id=x.belonging_id LEFT JOIN properties r ON r.id=x.reference_id
    LEFT JOIN properties p ON p.id=x.policy_id
"""
_OBJECT_CANDIDATES = """
    SELECT z.*,b.kind,b.uuid,b.qualified_name,b.owner_id,f.path,b.line
    FROM object_candidates z JOIN objects b ON b.id=z.base_id JOIN files f ON f.id=b.file_id
    WHERE z.object_id=? ORDER BY z.base_id
"""
_CHANGES = """
    SELECT c.annotation_id,c.status,c.reason,a.kind,a.target,a.line AS annotation_line,
           m.object_id AS source_object_id,m.id AS source_module_id,m.role,
           d.id AS source_method_id,d.name AS source_name,f.path AS source_path,
           d.line AS source_line,d.end_line AS source_end,c.base_object_id,c.base_module_id,
           c.base_method_id,b.name AS base_name,bf.path AS base_path,
           b.line AS base_line,b.end_line AS base_end,
           (SELECT count(*) FROM method_candidates k WHERE k.annotation_id=a.id) AS candidates
    FROM changes c JOIN annotations a ON a.id=c.annotation_id JOIN methods d ON d.id=a.method_id
    JOIN modules m ON m.file_id=d.file_id JOIN files f ON f.id=d.file_id
    LEFT JOIN methods b ON b.id=c.base_method_id LEFT JOIN modules bm ON bm.id=c.base_module_id
    LEFT JOIN files bf ON bf.id=bm.file_id
"""
_METHOD_CANDIDATES = """
    SELECT k.*,d.name,d.kind,d.line,d.end_line,d.context,d.conditions,f.path
    FROM method_candidates k JOIN methods d ON d.id=k.base_method_id
    JOIN files f ON f.id=d.file_id WHERE k.annotation_id=? ORDER BY k.base_method_id
"""
_VIEWS = {
    "modules": (
        "module",
        _MODULES,
        "m.id",
        {
            "layer": "m.layer=?",
            "object_id": "m.object_id=?",
            "role": "m.role=?",
            "content": "m.content=?",
        },
    ),
    "methods": (
        "method",
        _METHODS,
        "d.id",
        {
            "layer": "m.layer=?",
            "object_id": "m.object_id=?",
            "module_id": "m.id=?",
            "name": "d.name_key=?",
        },
    ),
    "mappings": ("mapping", _MAPPINGS, "x.object_id", {"kind": "o.kind=?", "status": "x.status=?"}),
    "changes": (
        "change",
        _CHANGES,
        "c.annotation_id",
        {"object_id": "? IN (m.object_id,c.base_object_id)", "status": "c.status=?"},
    ),
}
_STATS = {
    "module_stats": """SELECT layer,role,content,binding,count(*) AS modules,sum(lines) AS lines
        FROM modules GROUP BY 1,2,3,4 ORDER BY 1,2,3,4""",
    "method_stats": """SELECT m.layer,d.kind,d.context,count(*) AS methods,
        sum(d.exported) AS exported,sum(d.async) AS async,sum(d.partial) AS partial,
        sum(d.conditions!='[]') AS conditional
        FROM methods d JOIN modules m ON m.file_id=d.file_id GROUP BY 1,2,3 ORDER BY 1,2,3""",
    "bsl_coverage": """SELECT m.layer,i.reason,count(*) AS occurrences FROM bsl_issues i
        JOIN modules m ON m.file_id=i.file_id GROUP BY 1,2 ORDER BY 1,2""",
    "mapping_stats": """SELECT status,reason,count(*) AS objects FROM mappings
        GROUP BY 1,2 ORDER BY 1,2""",
    "change_stats": """SELECT a.kind,c.status,c.reason,count(*) AS changes FROM changes c
        JOIN annotations a ON a.id=c.annotation_id GROUP BY 1,2,3 ORDER BY 1,2,3""",
    "edit_stats": """SELECT m.layer,e.kind,e.end_line IS NOT NULL AS complete,count(*) AS edits
        FROM edits e JOIN modules m ON m.file_id=e.file_id GROUP BY 1,2,3 ORDER BY 1,2,3""",
}


def available(sql: sqlite3.Connection) -> bool:
    return sql.execute("PRAGMA user_version").fetchone()[0] == SCHEMA


def _check(sql: sqlite3.Connection) -> None:
    require(available(sql), "INDEX", "Для этой команды нужен новый индекс. Повторите index.")


def _records(sql: sqlite3.Connection, record: str, query: str, args: tuple = ()) -> Iterator[dict]:
    for row in sql.execute(query, args):
        result = {"record": record, **dict(row)}
        for key in ("params", "conditions"):
            if key in result:
                result[key] = json.loads(result[key])
        yield result


def stats(sql: sqlite3.Connection) -> Iterator[dict]:
    for record, query in _STATS.items():
        yield from _records(sql, record, query)


def page(
    sql: sqlite3.Connection,
    view: str,
    limit: int,
    offset: int,
    **filters: str | int | None,
) -> Iterator[dict]:
    _check(sql)
    require(
        1 <= limit <= 100 and 0 <= offset < 1 << 63,
        "RANGE",
        "Укажите лимит от 1 до 100 и неотрицательное смещение.",
    )
    record, query, order, allowed = _VIEWS[view]
    clauses: list[str] = []
    values: list[str | int] = []
    for key, clause in allowed.items():
        value = filters.get(key)
        if value is None:
            continue
        if key.endswith("_id"):
            require(
                isinstance(value, int) and 0 < value < 1 << 63, "RANGE", "Укажите положительный ID."
            )
        if key == "name" and isinstance(value, str):
            value = value.casefold()
        clauses.append(clause)
        values.append(value)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    yield from _records(
        sql, record, query + " ORDER BY " + order + " LIMIT ? OFFSET ?", (*values, limit, offset)
    )


def for_object(sql: sqlite3.Connection, oid: int) -> Iterator[dict]:
    yield from _records(sql, "module", _MODULES + " WHERE m.object_id=? ORDER BY m.id", (oid,))
    for row in _records(
        sql,
        "mapping",
        _MAPPINGS
        + """
        WHERE x.object_id=? OR x.base_id=? OR x.object_id IN (
            SELECT object_id FROM object_candidates WHERE base_id=?
        ) ORDER BY x.object_id
    """,
        (oid, oid, oid),
    ):
        yield row
        yield from _records(sql, "object_candidate", _OBJECT_CANDIDATES, (row["object_id"],))
    # Additions stay in their own layer, even on a base owner's card.
    yield from _records(
        sql,
        "extension_child",
        """
        SELECT o.id,o.layer,o.owner_id,o.qualified_name,o.kind,f.path,o.line,x.status,x.reason
        FROM mappings p JOIN objects o ON o.owner_id=p.object_id
        JOIN mappings x ON x.object_id=o.id JOIN files f ON f.id=o.file_id
        WHERE ? IN (p.object_id,p.base_id) AND x.status='probable_own' ORDER BY o.id
    """,
        (oid,),
    )
    yield from _records(
        sql,
        "change",
        _CHANGES
        + """
        WHERE ? IN (m.object_id,c.base_object_id) ORDER BY c.annotation_id
    """,
        (oid,),
    )


def module(sql: sqlite3.Connection, module_id: int) -> Iterator[dict]:
    _check(sql)
    require(0 < module_id < 1 << 63, "RANGE", "Укажите положительный ID модуля.")
    row = next(_records(sql, "module", _MODULES + " WHERE m.id=?", (module_id,)), None)
    require(row is not None, "NOT_FOUND", "Модуль не найден в выбранном индексе.")
    if row:
        yield row
        yield from _records(
            sql,
            "bsl_issue",
            """
            SELECT file_id,line,reason FROM bsl_issues WHERE file_id=? ORDER BY line,id
        """,
            (row["file_id"],),
        )
        yield from _records(
            sql, "edit", "SELECT * FROM edits WHERE file_id=? ORDER BY id", (row["file_id"],)
        )


def method(sql: sqlite3.Connection, method_id: int) -> Iterator[dict]:
    _check(sql)
    require(0 < method_id < 1 << 63, "RANGE", "Укажите положительный ID метода.")
    row = next(_records(sql, "method", _METHODS + " WHERE d.id=?", (method_id,)), None)
    require(row is not None, "NOT_FOUND", "Метод не найден в выбранном индексе.")
    if row:
        yield row
    yield from _records(
        sql, "annotation", "SELECT * FROM annotations WHERE method_id=? ORDER BY id", (method_id,)
    )
    yield from _records(
        sql,
        "edit",
        """
        SELECT e.* FROM methods d JOIN edits e ON e.file_id=d.file_id AND e.method_line=d.line
        WHERE d.id=? ORDER BY e.id
    """,
        (method_id,),
    )
    for link in _records(
        sql,
        "change",
        _CHANGES
        + """
        WHERE d.id=? OR c.base_method_id=? OR c.annotation_id IN (
            SELECT annotation_id FROM method_candidates WHERE base_method_id=?
        ) ORDER BY c.annotation_id
    """,
        (method_id, method_id, method_id),
    ):
        yield link
        for candidate in _records(
            sql, "method_candidate", _METHOD_CANDIDATES, (link["annotation_id"],)
        ):
            candidate["signature_differences"] = []
            if not candidate["signature_ok"]:
                fields = "SELECT kind,async,params FROM methods WHERE id=?"
                source = sql.execute(fields, (link["source_method_id"],)).fetchone()
                target = sql.execute(fields, (candidate["base_method_id"],)).fetchone()
                candidate["signature_differences"] = signature_differences(source, target)
            yield candidate
