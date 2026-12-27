"""Read-only, ordered projections. These opt-in records contain private information."""

import json
import sqlite3
from collections.abc import Iterator

from . import navigation
from .errors import require

_OBJECTS = """
    SELECT o.id,o.layer,o.kind,o.name,o.uuid,o.qualified_name,o.owner_id,o.coverage,f.path,o.line
    FROM objects o JOIN files f ON f.id=o.file_id
"""
_STATS = {
    "source": "SELECT layer,files,directories,bytes,xml_version FROM sources ORDER BY layer",
    "suffix": """SELECT layer,suffix,count(*) AS files,sum(bytes) AS bytes
                 FROM files GROUP BY layer,suffix ORDER BY layer,suffix""",
    "category": """SELECT layer,category,role,content,count(*) AS files,sum(bytes) AS bytes
                   FROM files GROUP BY layer,category,role,content ORDER BY layer,category,role,content""",
    "kind": """SELECT layer,kind,coverage,count(*) AS objects
               FROM objects GROUP BY layer,kind,coverage ORDER BY layer,kind,coverage""",
    "versions": """SELECT layer,parent_id IS NOT NULL AS nested,count(*) AS rows
                   FROM versions GROUP BY layer,nested ORDER BY layer,nested""",
    "coverage": """SELECT f.layer,i.reason,count(*) AS occurrences
                   FROM issues i JOIN files f ON f.id=i.file_id
                   GROUP BY f.layer,i.reason ORDER BY f.layer,i.reason""",
}


def _records(sql: sqlite3.Connection, record: str, query: str, args: tuple = ()) -> Iterator[dict]:
    for row in sql.execute(query, args):
        yield {"record": record, **dict(row)}


def stats(sql: sqlite3.Connection) -> Iterator[dict]:
    for key, query in _STATS.items():
        yield from _records(sql, key, query)
    if navigation.available(sql):
        yield from navigation.stats(sql)


def find(
    sql: sqlite3.Connection, layer: str, kind: str, name: str | None, limit: int, offset: int
) -> Iterator[dict]:
    require(
        1 <= limit <= 100 and 0 <= offset < 1 << 63,
        "RANGE",
        "Укажите лимит от 1 до 100 и неотрицательное смещение.",
    )
    yield from _records(
        sql,
        "object",
        _OBJECTS
        + """
        WHERE o.layer=? AND o.kind=? AND (? IS NULL OR o.name=?) ORDER BY o.id LIMIT ? OFFSET ?
    """,
        (layer, kind, name, name, limit, offset),
    )


def card(sql: sqlite3.Connection, object_id: int) -> Iterator[dict]:
    require(0 < object_id < 1 << 63, "RANGE", "Укажите положительный ID объекта из find.")
    args = (object_id,)
    item = sql.execute(_OBJECTS + " WHERE o.id=?", args).fetchone()
    require(item is not None, "NOT_FOUND", "Объект не найден в выбранном индексе.")
    yield {"record": "object", **dict(item)}
    if item["owner_id"] is not None:
        yield from _records(sql, "owner", _OBJECTS + " WHERE o.id=?", (item["owner_id"],))
    yield from _records(
        sql,
        "version",
        """
        SELECT v.id,v.parent_id,v.name,v.raw_id,v.config_version,f.path,v.line
        FROM versions v JOIN files f ON f.id=v.file_id
        WHERE v.layer=? AND v.raw_id=? AND v.name=? ORDER BY v.id
    """,
        (item["layer"], item["uuid"], item["qualified_name"]),
    )
    for field in _records(
        sql,
        "property",
        """
        SELECT name,state,value,attributes,line FROM properties WHERE object_id=? ORDER BY id
    """,
        args,
    ):
        if field["state"] == "structured":
            field["value"] = json.loads(field["value"])
        if field["attributes"]:
            field["attributes"] = json.loads(field["attributes"])
        yield field
    yield from _records(sql, "child", _OBJECTS + " WHERE o.owner_id=? ORDER BY o.id", args)
    yield from _records(
        sql,
        "link",
        """
        SELECT relation,name,target,line FROM links WHERE object_id=? ORDER BY id
    """,
        args,
    )
    yield from _records(
        sql,
        "issue",
        """
        SELECT reason,tag,line FROM issues WHERE object_id=? ORDER BY id
    """,
        args,
    )
    if navigation.available(sql):
        yield from navigation.for_object(sql, object_id)
