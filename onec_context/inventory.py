"""Build a disposable, local SQLite inventory from a stream of verified files."""

import hashlib
import sqlite3
from pathlib import PurePosixPath

from .errors import require
from .integrity import CONFIG, INDEX, MD, XML_VERSION, XmlEvents
from .metadata import SUPPORTED, Description, Versions, label, packed, valid
from .progress import Progress

SCHEMA = 1
FORM = "http://v8.1c.ru/8.3/xcf/logform|Form"
BOM = hashlib.sha256(b"\xef\xbb\xbf").digest()
ROLES = {
    "ObjectModule": "object",
    "ManagerModule": "manager",
    "RecordSetModule": "record_set",
    "CommandModule": "command",
    "ValueManagerModule": "value_manager",
    "ExternalConnectionModule": "external_connection",
    "ManagedApplicationModule": "managed_application",
    "OrdinaryApplicationModule": "ordinary_application",
    "SessionModule": "session",
}

# Parents can be encountered after their children. Validate every foreign key before sealing.
_SCHEMA = """
CREATE TABLE sources (
    layer TEXT PRIMARY KEY, input_sha256 TEXT, tree_sha256 TEXT NOT NULL, xml_version TEXT NOT NULL,
    files INTEGER NOT NULL, directories INTEGER NOT NULL, bytes INTEGER NOT NULL
);
CREATE TABLE files (
    id INTEGER PRIMARY KEY, layer TEXT NOT NULL REFERENCES sources, path TEXT NOT NULL,
    bytes INTEGER NOT NULL, suffix TEXT NOT NULL, sha256 TEXT NOT NULL,
    category TEXT NOT NULL, role TEXT, content TEXT, xml_root TEXT, xml_version TEXT,
    owner_path TEXT, UNIQUE(layer,path)
);
CREATE TABLE versions (
    id INTEGER PRIMARY KEY, layer TEXT NOT NULL REFERENCES sources, file_id INTEGER NOT NULL REFERENCES files,
    parent_id INTEGER REFERENCES versions, name TEXT NOT NULL, raw_id TEXT NOT NULL COLLATE NOCASE,
    config_version TEXT, line INTEGER NOT NULL
);
CREATE INDEX version_identity ON versions(layer,raw_id);
CREATE TABLE objects (
    id INTEGER PRIMARY KEY, layer TEXT NOT NULL REFERENCES sources, file_id INTEGER NOT NULL REFERENCES files,
    owner_id INTEGER REFERENCES objects, inline INTEGER NOT NULL, line INTEGER NOT NULL,
    kind TEXT NOT NULL, uuid TEXT NOT NULL COLLATE NOCASE, name TEXT, qualified_name TEXT, coverage TEXT NOT NULL
);
CREATE UNIQUE INDEX description_file ON objects(file_id) WHERE inline=0;
CREATE INDEX object_uuid ON objects(layer,uuid);
CREATE INDEX object_name ON objects(layer,kind,owner_id,name);
CREATE INDEX object_owner ON objects(owner_id);
CREATE TABLE properties (
    id INTEGER PRIMARY KEY, object_id INTEGER NOT NULL REFERENCES objects,
    name TEXT NOT NULL, line INTEGER NOT NULL, state TEXT NOT NULL, value TEXT, attributes TEXT
);
CREATE INDEX property_object ON properties(object_id);
CREATE TABLE links (
    id INTEGER PRIMARY KEY, object_id INTEGER NOT NULL REFERENCES objects,
    relation TEXT NOT NULL, name TEXT NOT NULL, target TEXT NOT NULL, line INTEGER NOT NULL
);
CREATE INDEX link_object ON links(object_id);
CREATE INDEX declarations ON links(object_id,name,target) WHERE relation='child';
CREATE TABLE issues (
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES files, object_id INTEGER REFERENCES objects,
    reason TEXT NOT NULL, tag TEXT NOT NULL, line INTEGER NOT NULL
);
CREATE INDEX issue_object ON issues(object_id);
"""


def _module(path: PurePosixPath) -> str | None:
    if path.parts[-3:-1] == ("Ext", "Form") and path.stem == "Module":
        return "form"
    if path.parent.name != "Ext":
        return None
    if path.stem == "Module":
        return "common" if path.parts[0] == "CommonModules" else "module"
    return ROLES.get(path.stem)


def _owner_path(path: PurePosixPath) -> str | None:
    # Lookup key only. Never open a path taken from a metadata field.
    if len(path.parts) == 2:
        return CONFIG
    if len(path.parts) >= 4 and len(path.parts) % 2 == 0:
        return "/".join(path.parts[:-2]) + ".xml"
    return None


class Layer:
    """One current file and one XML reader. No collection of paths or object bodies."""

    def __init__(self, inventory: "Inventory", layer: str) -> None:
        self.inventory = inventory
        self.sql = inventory.sql
        self.layer_name = layer
        self.xml_root: str | None = None
        self.xml_version: str | None = None
        self.description: Description | None = None

    @property
    def file_id(self) -> int:
        return self.inventory.next_file

    def xml(self, path: str, root: str, attrs: dict[str, str], line: int) -> XmlEvents | None:
        self.xml_root = label(root)
        self.xml_version = label(attrs["version"]) if attrs.get("version") else None
        if path == INDEX:
            return Versions(self)
        if root == MD + "MetaDataObject":
            require(self.xml_version == XML_VERSION, "FORMAT", "Неизвестная версия описания XML.")
            self.description = Description(self)
            return self.description
        reason = "form_layout" if root == FORM else "other_xml"
        self.issue(reason, root, line)
        return None

    def bsl(self, data: str) -> None:
        """The XML-only inventory does not interpret BSL."""

    def file(self, path: str, size: int, digest: bytes) -> None:
        p = PurePosixPath(path)
        suffix = p.suffix.lower()
        category = "resource"
        role = content = owner_path = None
        if path == INDEX:
            category = "versions"
        elif self.description is not None:
            valid(self.description.seen)
            category = "configuration" if path == CONFIG else "metadata"
            owner_path = _owner_path(p)
        elif self.xml_root is not None:
            category = "form_layout" if self.xml_root == FORM else "xml"
        elif suffix in (".bsl", ".bin"):
            role = _module(p)
            if suffix == ".bsl":
                category = "bsl"
                content = "bom_only" if size == 3 and digest == BOM else "text"
            elif role is not None:
                category, content = "binary_module", "binary"
        self.sql.execute(
            "INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.file_id,
                self.layer_name,
                path,
                size,
                suffix,
                digest.hex(),
                category,
                role,
                content,
                self.xml_root,
                self.xml_version,
                owner_path,
            ),
        )
        self.inventory.next_file += 1
        self.xml_root = self.xml_version = self.description = None

    def version(
        self, parent: int | None, name: str, raw_id: str, revision: str | None, line: int
    ) -> int:
        row = self.sql.execute(
            "INSERT INTO versions VALUES (NULL,?,?,?,?,?,?,?)",
            (self.layer_name, self.file_id, parent, name, raw_id, revision, line),
        )
        assert row.lastrowid is not None
        return row.lastrowid

    def describe(self, parent: int | None, kind: str, uid: str, line: int) -> int:
        row = self.sql.execute(
            "INSERT INTO objects VALUES (NULL,?,?,?,?,?,?,?,NULL,NULL,?)",
            (
                self.layer_name,
                self.file_id,
                parent,
                int(parent is not None),
                line,
                kind,
                uid,
                "core" if kind in SUPPORTED else "generic",
            ),
        )
        assert row.lastrowid is not None
        return row.lastrowid

    def property(
        self, owner: int, name: str, line: int, state: str, value: str | None, attrs: dict[str, str]
    ) -> None:
        if name == "Name" and value and state == "value":
            cursor = self.sql.execute(
                "UPDATE objects SET name=? WHERE id=? AND name IS NULL",
                (label(value.strip()), owner),
            )
            valid(cursor.rowcount == 1)
        self.sql.execute(
            "INSERT INTO properties VALUES (NULL,?,?,?,?,?,?)",
            (owner, name, line, state, value, packed(attrs) if attrs else None),
        )

    def link(self, owner: int, relation: str, name: str, target: str, line: int) -> None:
        self.sql.execute(
            "INSERT INTO links VALUES (NULL,?,?,?,?,?)", (owner, relation, name, target, line)
        )

    def issue(self, reason: str, tag: str, line: int, owner: int | None = None) -> None:
        self.sql.execute(
            "INSERT INTO issues VALUES (NULL,?,?,?,?,?)", (self.file_id, owner, reason, tag, line)
        )


class Inventory:
    def __init__(self, sql: sqlite3.Connection, progress: Progress) -> None:
        self.sql = sql
        self.progress = progress
        self.next_file = 1
        sql.execute("PRAGMA foreign_keys=OFF")
        sql.execute("PRAGMA trusted_schema=OFF")
        sql.execute("PRAGMA temp_store=MEMORY")
        sql.execute("PRAGMA cache_size=-32768")
        sql.execute(f"PRAGMA user_version={SCHEMA}")
        sql.executescript(_SCHEMA)

    def layer(self, name: str) -> Layer:
        return Layer(self, name)

    def _owners(self) -> None:
        # External descriptions need both a matching owner path and a declaration.
        self.sql.execute("""
            UPDATE objects AS o SET owner_id=(
                SELECT p.id FROM files f
                JOIN files pf ON pf.layer=f.layer AND pf.path=f.owner_path
                JOIN objects p ON p.file_id=pf.id AND p.inline=0
                WHERE f.id=o.file_id AND EXISTS (
                    SELECT 1 FROM links l
                    WHERE l.object_id=p.id AND l.relation='child' AND l.name=o.kind AND l.target=o.name
                )
            ) WHERE o.inline=0 AND o.kind!='Configuration'
        """)
        self.sql.execute("""
            UPDATE objects SET qualified_name=kind||'.'||name
            WHERE kind='Configuration' OR owner_id IN (SELECT id FROM objects WHERE kind='Configuration')
        """)
        while True:
            self.progress.check()
            result = self.sql.execute("""
                UPDATE objects AS o SET qualified_name=p.qualified_name||'.'||o.kind||'.'||o.name
                FROM objects p WHERE p.id=o.owner_id AND p.qualified_name IS NOT NULL
                AND o.qualified_name IS NULL AND o.name IS NOT NULL
            """)
            if result.rowcount == 0:
                break

    def _coverage(self) -> None:
        for reason, condition in (
            ("missing_name", "name IS NULL"),
            ("unknown_owner", "owner_id IS NULL AND kind!='Configuration'"),
            (
                "version_mismatch",
                """NOT EXISTS (SELECT 1 FROM versions v WHERE v.layer=o.layer
                                       AND v.raw_id=o.uuid AND v.name=o.qualified_name)""",
            ),
        ):
            self.progress.check()
            self.sql.execute(
                f"""
                INSERT INTO issues(file_id,object_id,reason,tag,line)
                SELECT file_id,id,?,kind,line FROM objects o WHERE {condition} ORDER BY id
            """,
                (reason,),
            )
        self.sql.execute("""
            INSERT INTO issues(file_id,object_id,reason,tag,line)
            SELECT p.file_id,p.id,'missing_description',l.name,l.line
            FROM links l JOIN objects p ON p.id=l.object_id
            WHERE l.relation='child' AND NOT EXISTS (
                SELECT 1 FROM objects o WHERE o.layer=p.layer AND o.kind=l.name
                AND o.owner_id=p.id AND o.name=l.target AND o.inline=0
            ) ORDER BY l.id
        """)

    def finish(self, expected: dict, inputs: dict | None = None) -> None:
        self.progress.update(step="index_owners")
        for layer, tree in expected.items():
            totals = self.sql.execute(
                """
                SELECT count(*),sum(bytes),sum(suffix='.xml'),sum(suffix='.bsl')
                FROM files WHERE layer=?
            """,
                (layer,),
            ).fetchone()
            require(
                totals == tuple(tree[k] for k in ("files", "bytes", "xml", "bsl")),
                "INVENTORY",
                "Опись не совпала с проверенным деревом.",
            )
            self.sql.execute(
                "INSERT INTO sources VALUES (?,?,?,?,?,?,?)",
                (
                    layer,
                    inputs[layer]["sha256"] if inputs else None,
                    tree["sha256"],
                    tree["xml_version"],
                    tree["files"],
                    tree["directories"],
                    tree["bytes"],
                ),
            )
        self._owners()
        self.progress.update(step="index_coverage")
        self._coverage()


def verify_database(sql: sqlite3.Connection, progress: Progress) -> None:
    progress.update(step="index_check")
    require(
        sql.execute("PRAGMA foreign_key_check").fetchone() is None,
        "INVENTORY",
        "Нарушена связь между записями индекса.",
    )
    require(
        sql.execute("PRAGMA quick_check").fetchone() == ("ok",),
        "INVENTORY",
        "Повреждён индекс SQLite.",
    )
    sql.commit()
    progress.check()
