"""Evidence-first links from extension declarations to the base layer."""

import sqlite3
from dataclasses import dataclass
from uuid import UUID

from .progress import Progress

_SCHEMA = """
CREATE TABLE mappings (
    object_id INTEGER PRIMARY KEY REFERENCES objects, base_id INTEGER REFERENCES objects,
    status TEXT NOT NULL, reason TEXT NOT NULL,
    belonging_id INTEGER REFERENCES properties, reference_id INTEGER REFERENCES properties,
    policy_id INTEGER REFERENCES properties,
    CHECK ((status IN ('confirmed','root')) = (base_id IS NOT NULL))
);
CREATE INDEX mapping_reverse ON mappings(base_id);
CREATE TABLE object_candidates (
    object_id INTEGER NOT NULL REFERENCES mappings, base_id INTEGER NOT NULL REFERENCES objects,
    by_reference INTEGER NOT NULL, by_name INTEGER NOT NULL, by_identity INTEGER NOT NULL,
    same_kind INTEGER NOT NULL, same_owner INTEGER NOT NULL, exact_name INTEGER NOT NULL,
    version_ok INTEGER NOT NULL,
    PRIMARY KEY(object_id,base_id)
) WITHOUT ROWID;
CREATE INDEX candidate_reverse ON object_candidates(base_id);
"""


@dataclass(frozen=True)
class Marker:
    id: int | None = None
    value: str | None = None
    valid: bool = True


def _marker(sql: sqlite3.Connection, oid: int, name: str) -> Marker:
    # An unrecognised representation cannot prove that the marker is absent.
    if sql.execute(
        """
        SELECT 1 FROM issues WHERE object_id=? AND reason IN ('foreign_node','unknown_node')
        AND (tag=? OR tag LIKE ?) LIMIT 1
    """,
        (oid, name, "%|" + name),
    ).fetchone():
        return Marker(valid=False)
    rows = sql.execute(
        """
        SELECT id,state,value FROM properties WHERE object_id=? AND name=? ORDER BY id LIMIT 2
    """,
        (oid, name),
    ).fetchall()
    if not rows:
        return Marker()
    pid, state, value = rows[0]
    if len(rows) != 1 or state != "value" or not value:
        return Marker(pid, None, False)
    value = value.strip()
    if name == "ExtendedConfigurationObject":
        try:
            if str(UUID(value)) == value.lower():
                return Marker(pid, value.lower())
        except ValueError:
            pass
        return Marker(pid, None, False)
    known = ("Adopted",) if name == "ObjectBelonging" else ("true", "false")
    return Marker(pid, value, value in known)


@dataclass(frozen=True)
class Item:
    id: int
    owner: int | None
    kind: str
    uuid: str
    name: str | None
    qualified: str | None
    version_ok: bool


@dataclass
class Evidence:
    references: int = 0
    names: int = 0
    identities: int = 0
    target: int | None = None
    conflict: str | None = None
    name_ok: bool = False
    version_ok: bool = False


_COLUMNS = """
    SELECT o.id,o.owner_id,o.kind,o.uuid,o.name,o.qualified_name,
        EXISTS (SELECT 1 FROM versions v WHERE v.layer=o.layer AND v.raw_id=o.uuid
            AND v.name=o.qualified_name)
    FROM objects o
"""


def _candidates(
    sql: sqlite3.Connection,
    item: Item,
    parent: int | None,
    target: str | None,
    unmarked: bool,
) -> Evidence:
    """Compare complete identities. A matching local UUID is only a collision signal."""
    result = Evidence()
    name_key = item.name.casefold() if item.name else None
    rows = sql.execute(
        _COLUMNS
        + """
        WHERE o.id IN (
            SELECT id FROM objects WHERE layer='base' AND uuid=?
            UNION SELECT id FROM objects WHERE layer='base' AND qualified_name=?
            UNION SELECT id FROM objects WHERE layer='base' AND kind=? AND owner_id=?
                AND fold(name)=?
        ) ORDER BY o.id
    """,
        (item.uuid if unmarked else target, item.qualified, item.kind, parent, name_key),
    )
    for row in rows:
        other = Item(*row)
        by_id = target is not None and other.uuid.lower() == target
        by_identity = unmarked and other.uuid.lower() == item.uuid.lower()
        same_kind = other.kind == item.kind
        same_owner = parent is not None and parent == other.owner
        exact = item.qualified is not None and other.qualified == item.qualified
        by_name = exact or (
            same_owner
            and same_kind
            and bool(other.name)
            and (other.name or "").casefold() == name_key
        )
        sql.execute(
            "INSERT INTO object_candidates VALUES(?,?,?,?,?,?,?,?,?)",
            (
                item.id,
                other.id,
                by_id,
                by_name,
                by_identity,
                same_kind,
                same_owner,
                exact,
                other.version_ok,
            ),
        )
        result.names += int(by_name)
        result.identities += int(by_identity)
        if by_name:
            result.name_ok = same_kind and same_owner and other.version_ok
        if by_id:
            result.references += 1
            result.target = other.id
            result.version_ok = other.version_ok
            if not same_kind:
                result.conflict = "kind_mismatch"
            elif not same_owner:
                result.conflict = "owner_mismatch"
            elif not exact:
                result.conflict = "name_mismatch"
    return result


def _decide(
    item: Item,
    owner: str | None,
    belonging: Marker,
    reference: Marker,
    policy: Marker,
    facts: Evidence,
) -> tuple[str, str, int | None]:
    if not (belonging.valid and reference.valid and policy.valid):
        return "insufficient", "invalid_marker", None
    if not item.qualified or not item.name or not item.version_ok:
        return "insufficient", "incomplete_description", None
    if reference.value:
        if facts.references == 0:
            return "not_found", "missing_uuid", None
        if facts.references > 1:
            return "ambiguous", "duplicate_uuid", None
        if facts.conflict:
            return "conflict", facts.conflict, None
        if facts.names != 1:
            return "ambiguous", "duplicate_name", None
        if not facts.version_ok:
            return "insufficient", "incomplete_target", None
        if policy.value == "false":
            return "insufficient", "id_mapping_disabled", None
        return "confirmed", "uuid_owner_name", facts.target
    if belonging.value == "Adopted":
        if facts.names > 1:
            return "ambiguous", "duplicate_name", None
        if owner not in ("root", "confirmed"):
            return "insufficient", "unverified_owner", None
        if not facts.names:
            return "not_found", "missing_name", None
        if facts.name_ok:
            return "candidate_name", "qualified_name", None
        return "insufficient", "incomplete_target", None
    if facts.identities or facts.names:
        return "insufficient", "unmarked_collision", None
    if owner not in ("root", "confirmed", "probable_own"):
        return "insufficient", "unverified_owner", None
    return "probable_own", "no_markers_or_candidates", None


def relate_objects(sql: sqlite3.Connection, progress: Progress) -> None:
    progress.update(step="index_mappings")
    sql.executescript(_SCHEMA)
    root = sql.execute("""
        SELECT id FROM objects WHERE layer='extension' AND kind='Configuration' AND owner_id IS NULL
    """).fetchone()
    if not root:
        return
    base = sql.execute("""
        SELECT id FROM objects WHERE layer='base' AND kind='Configuration' AND owner_id IS NULL
    """).fetchone()
    policy = _marker(sql, root[0], "KeepMappingToExtendedConfigurationObjectsByIDs")
    # SQLite's built-in NOCASE does not fold Cyrillic. Only examine siblings
    # of the verified owner plus exact qualified names and explicit UUIDs.
    sql.create_function("fold", 1, lambda s: s.casefold() if s else None, deterministic=True)
    for row in sql.execute(
        _COLUMNS
        + """
        WHERE o.layer='extension' ORDER BY o.id=? DESC,
        length(o.qualified_name)-length(replace(o.qualified_name,'.','')),o.id
    """,
        (root[0],),
    ):
        progress.check()
        item = Item(*row)
        belonging = _marker(sql, item.id, "ObjectBelonging")
        reference = _marker(sql, item.id, "ExtendedConfigurationObject")
        if item.id == root[0]:
            # Align layer roots structurally. Their own names and UUIDs are independent.
            if base and reference.id is None and belonging.valid and policy.valid:
                status, reason, target = "root", "configuration_pair", base[0]
            else:
                status, reason, target = "insufficient", "unexpected_root", None
        else:
            owner = sql.execute(
                "SELECT status,base_id FROM mappings WHERE object_id=?", (item.owner,)
            ).fetchone()
            parent_status, parent_id = owner if owner else (None, None)
            facts = _candidates(
                sql, item, parent_id, reference.value, reference.id is None and belonging.id is None
            )
            status, reason, target = _decide(
                item, parent_status, belonging, reference, policy, facts
            )
        sql.execute(
            "INSERT INTO mappings VALUES(?,?,?,?,?,?,?)",
            (
                item.id,
                target,
                status,
                reason,
                belonging.id,
                reference.id,
                policy.id,
            ),
        )
