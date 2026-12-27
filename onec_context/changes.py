"""Match a declared change only within the proven base object and module role."""

import json
import sqlite3
from collections.abc import Iterator

from .progress import Progress

_SCHEMA = """
CREATE TABLE changes (
    annotation_id INTEGER PRIMARY KEY REFERENCES annotations, base_object_id INTEGER REFERENCES objects,
    base_module_id INTEGER REFERENCES modules, base_method_id INTEGER REFERENCES methods,
    status TEXT NOT NULL, reason TEXT NOT NULL,
    CHECK ((status='matched') = (base_method_id IS NOT NULL))
);
CREATE INDEX change_reverse ON changes(base_method_id);
CREATE INDEX changed_object ON changes(base_object_id);
CREATE TABLE method_candidates (
    annotation_id INTEGER NOT NULL REFERENCES changes, base_method_id INTEGER NOT NULL REFERENCES methods,
    context_ok INTEGER NOT NULL, signature_ok INTEGER NOT NULL,
    names_equal INTEGER NOT NULL, export_equal INTEGER NOT NULL,
    conditional INTEGER NOT NULL, complete INTEGER NOT NULL,
    PRIMARY KEY(annotation_id,base_method_id)
) WITHOUT ROWID;
CREATE INDEX method_candidate_reverse ON method_candidates(base_method_id);
"""

_FIELDS = """
    d.id,d.file_id,d.kind,d.async,d.exported,d.params,d.context,d.conditions,d.partial,d.end_line
"""


def _rows(sql: sqlite3.Connection, query: str, args: tuple = ()) -> Iterator[sqlite3.Row]:
    cursor = sql.cursor()
    cursor.row_factory = sqlite3.Row
    yield from cursor.execute(query, args)


def signature_differences(source: sqlite3.Row, target: sqlite3.Row) -> list[dict]:
    """Explain positional differences without repeating literal default values."""
    result: list[dict] = []
    for field in ("kind", "async"):
        if source[field] != target[field]:
            result.append({"field": field})
    left, right = json.loads(source["params"]), json.loads(target["params"])
    if len(left) != len(right):
        result.append({"field": "parameter_count"})
    for position, (a, b) in enumerate(zip(left, right), 1):
        for field in ("by_value", "default"):
            if a[field] != b[field]:
                result.append({"field": field, "parameter": position})
    return result


def _names(method: sqlite3.Row) -> list[str]:
    return [p["name"].casefold() for p in json.loads(method["params"])]


def _compare(
    sql: sqlite3.Connection, source: sqlite3.Row, target: sqlite3.Row
) -> tuple[str, str, int | None]:
    context = source["context"] == target["context"]
    signature = not signature_differences(source, target)
    conditional = any(row["conditions"] != "[]" for row in (source, target))
    complete = all(not row["partial"] and row["end_line"] for row in (source, target))
    sql.execute(
        "INSERT INTO method_candidates VALUES(?,?,?,?,?,?,?,?)",
        (
            source["annotation_id"],
            target["id"],
            context,
            signature,
            _names(source) == _names(target),
            source["exported"] == target["exported"],
            conditional,
            complete,
        ),
    )
    if not complete:
        return "insufficient", "partial_declaration", None
    if not context:
        if source["context"] is None or target["context"] is None:
            return "insufficient", "unspecified_context", None
        return "conflict", "different_context", None
    if not signature:
        return "conflict", "different_signature", None
    if conditional:
        return "conditional", "conditional_declaration", None
    return "matched", "owner_role_name_signature", target["id"]


def _resolve(
    sql: sqlite3.Connection, source: sqlite3.Row
) -> tuple[str, str, int | None, int | None]:
    if not source["target"]:
        return "insufficient", "invalid_target", None, None
    if source["base_id"] is None:
        return "insufficient", "unverified_owner", None, None
    if source["binding"] not in ("path", "verified"):
        return "insufficient", "unverified_module", None, None

    modules = sql.execute(
        """
        SELECT id,file_id,content,binding FROM modules WHERE object_id=? AND role=?
        ORDER BY id LIMIT 2
    """,
        (source["base_id"], source["role"]),
    ).fetchall()
    if not modules:
        return "unavailable", "missing_module", None, None
    if len(modules) > 1:
        return "ambiguous", "multiple_modules", None, None
    module, file_id, content, binding = modules[0]
    if binding not in ("path", "verified"):
        return "insufficient", "unverified_module", module, None
    if content != "text":
        return "unavailable", content, module, None

    count = 0
    status, reason = "not_found", "missing_method"
    method: int | None = None
    for target in _rows(
        sql,
        "SELECT "
        + _FIELDS
        + """
        FROM methods d WHERE d.file_id=? AND d.name_key=? ORDER BY d.id
    """,
        (file_id, source["target"].casefold()),
    ):
        count += 1
        status, reason, method = _compare(sql, source, target)
    if count > 1:
        return "ambiguous", "multiple_methods", module, None
    # A skipped declaration or a broken lexical boundary can hide another
    # candidate. Preserve the observed one without authorising a unique link.
    if (
        status in ("matched", "not_found")
        and sql.execute(
            """
        SELECT 1 FROM bsl_issues WHERE file_id IN (?,?)
        AND reason IN ('line_limit','header_limit','invalid_header','open_string',
                       'unknown_directive','unexpected_branch','condition_limit','open_condition')
        LIMIT 1
    """,
            (file_id, source["file_id"]),
        ).fetchone()
    ):
        return "insufficient", "partial_module", module, None
    return status, reason, module, method


def relate_changes(sql: sqlite3.Connection, progress: Progress) -> None:
    progress.update(step="index_changes")
    sql.executescript(_SCHEMA)
    for source in _rows(
        sql,
        "SELECT "
        + _FIELDS
        + """,
        a.id AS annotation_id,a.target,m.role,m.binding,x.base_id
        FROM annotations a JOIN methods d ON d.id=a.method_id
        JOIN modules m ON m.file_id=d.file_id
        LEFT JOIN mappings x ON x.object_id=m.object_id
        WHERE m.layer='extension' AND a.kind IN ('before','after','instead','change_and_validate')
        ORDER BY a.id
    """,
    ):
        progress.check()
        status, reason, module, method = _resolve(sql, source)
        sql.execute(
            "INSERT INTO changes VALUES(?,?,?,?,?,?)",
            (source["annotation_id"], source["base_id"], module, method, status, reason),
        )
