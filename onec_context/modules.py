"""Module identity and navigation over the same byte stream used for verification."""

import sqlite3
from pathlib import PurePosixPath

from .bsl import Edit, Method, Scanner
from .errors import require
from .integrity import CONFIG, XmlEvents
from .inventory import ROLES, Inventory, Layer
from .metadata import packed
from .progress import Progress

_SCHEMA = """
CREATE TABLE modules (
    id INTEGER PRIMARY KEY, layer TEXT NOT NULL REFERENCES sources,
    file_id INTEGER UNIQUE REFERENCES files, object_id INTEGER REFERENCES objects,
    version_id INTEGER REFERENCES versions, role TEXT, content TEXT NOT NULL,
    binding TEXT NOT NULL, lines INTEGER
);
CREATE INDEX module_owner ON modules(object_id,role);
CREATE INDEX module_version ON modules(version_id);
CREATE TABLE methods (
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES modules(file_id),
    name TEXT NOT NULL, name_key TEXT NOT NULL, kind TEXT NOT NULL, line INTEGER NOT NULL,
    header_end INTEGER NOT NULL, end_line INTEGER, header TEXT NOT NULL, params TEXT NOT NULL,
    async INTEGER NOT NULL, exported INTEGER NOT NULL, context TEXT,
    conditions TEXT NOT NULL, partial INTEGER NOT NULL
);
CREATE INDEX method_name ON methods(file_id,name_key);
CREATE UNIQUE INDEX method_line ON methods(file_id,line);
CREATE TABLE annotations (
    id INTEGER PRIMARY KEY, method_id INTEGER NOT NULL REFERENCES methods, line INTEGER NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL, target TEXT, conditions TEXT NOT NULL
);
CREATE INDEX annotation_method ON annotations(method_id);
CREATE TABLE edits (
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES modules(file_id),
    kind TEXT NOT NULL, line INTEGER NOT NULL, end_line INTEGER, method_line INTEGER,
    FOREIGN KEY(file_id,method_line) REFERENCES methods(file_id,line)
);
CREATE INDEX edit_file ON edits(file_id,method_line);
CREATE TABLE bsl_issues (
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES modules(file_id),
    line INTEGER NOT NULL, reason TEXT NOT NULL
);
CREATE INDEX bsl_issue_file ON bsl_issues(file_id);
"""

_ROOT_ROLES = {"managed_application", "ordinary_application", "external_connection", "session"}
_KINDS = {
    "form": {"Form", "CommonForm"},
    "module": {"WebService", "HTTPService", "IntegrationService"},
    "common": {"CommonModule"},
    "command": {"Command", "CommonCommand"},
}
_SPECIAL_OWNERS = {"Configuration"}.union(*_KINDS.values())


def _compatible(kind: str, role: str) -> bool:
    if role in _ROOT_ROLES:
        return kind == "Configuration"
    if role in _KINDS:
        return kind in _KINDS[role]
    if role == "record_set":
        return kind in {
            "InformationRegister",
            "AccumulationRegister",
            "CalculationRegister",
            "AccountingRegister",
        }
    if role == "value_manager":
        return kind == "Constant"
    return kind not in _SPECIAL_OWNERS


class Reader:
    def __init__(self, modules: "Modules", name: str, xml: Layer | None) -> None:
        self.modules = modules
        self.sql = modules.sql
        self.name = name
        self.inventory = xml
        self.scanner: Scanner | None = None

    @property
    def file_id(self) -> int:
        return self.modules.next_file

    def xml(self, path: str, root: str, attrs: dict[str, str], line: int) -> XmlEvents | None:
        return self.inventory.xml(path, root, attrs, line) if self.inventory else None

    def bsl(self, data: str) -> None:
        if self.scanner is None:
            self.scanner = Scanner(self._method, self._issue, self._edit)
        self.scanner.feed(data)

    def _method(self, m: Method) -> None:
        params = [{"name": p.name, "by_value": p.by_value, "default": p.default} for p in m.params]
        row = self.sql.execute(
            "INSERT INTO methods VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.file_id,
                m.name,
                m.name.casefold(),
                m.kind,
                m.line,
                m.header_end,
                m.end,
                m.header,
                packed(params),
                m.async_,
                m.exported,
                m.context,
                packed(m.conditions),
                m.partial,
            ),
        )
        for tag in m.annotations:
            self.sql.execute(
                "INSERT INTO annotations VALUES(NULL,?,?,?,?,?,?)",
                (row.lastrowid, tag.line, tag.name, tag.kind, tag.target, packed(tag.conditions)),
            )

    def _issue(self, line: int, reason: str) -> None:
        self.sql.execute("INSERT INTO bsl_issues VALUES(NULL,?,?,?)", (self.file_id, line, reason))

    def _edit(self, edit: Edit) -> None:
        self.sql.execute(
            "INSERT INTO edits VALUES(NULL,?,?,?,?,?)",
            (self.file_id, edit.kind, edit.line, edit.end, edit.method_line),
        )

    def file(self, path: str, size: int, digest: bytes) -> None:
        if self.inventory:
            self.inventory.file(path, size, digest)
        else:
            previous = self.sql.execute(
                "SELECT layer,path,bytes,sha256 FROM files WHERE id=?", (self.file_id,)
            ).fetchone()
            require(
                previous == (self.name, path, size, digest.hex()),
                "INDEX",
                "Опись прежнего индекса не соответствует текущему снимку.",
            )
        if path.lower().endswith((".bsl", ".bin")):
            lines = self.scanner.finish() if self.scanner else None
            self.scanner = None
            self.sql.execute(
                """
                INSERT INTO modules(layer,file_id,role,content,binding,lines)
                SELECT layer,id,role,content,'unresolved',? FROM files
                WHERE id=? AND category IN ('bsl','binary_module')
            """,
                (lines, self.file_id),
            )
        self.modules.next_file += 1


def _owner(sql: sqlite3.Connection, layer: str, path: str, role: str | None) -> tuple | None:
    if role is None:
        return None
    parts = PurePosixPath(path).parts
    command = role == "command" and parts[-4:-3] == ("Commands",)
    if len(parts) == 2:
        key = CONFIG
    else:
        suffix = 4 if command else 3 if role == "form" else 2
        key = "/".join(parts[:-suffix]) + ".xml"
    parent = sql.execute(
        """
        SELECT o.id,o.qualified_name,o.uuid,o.kind FROM files f
        JOIN objects o ON o.file_id=f.id AND o.inline=0
        WHERE f.layer=? AND f.path=?
    """,
        (layer, key),
    ).fetchone()
    if parent is None:
        return None
    if command:
        rows = sql.execute(
            """
            SELECT id,qualified_name,uuid,kind FROM objects
            WHERE owner_id=? AND kind='Command' AND inline=1 AND name=? LIMIT 2
        """,
            (parent[0], parts[-3]),
        ).fetchall()
        return rows[0] if len(rows) == 1 else None
    if not _compatible(parent[3], role):
        return None
    return parent


def _consistent(kind: str, uid: str, raw: str) -> bool:
    # Configuration-level module IDs in the observed format do not start with the root UUID.
    return kind == "Configuration" or raw.partition(".")[0].lower() == uid.lower()


def _bind(sql: sqlite3.Connection) -> None:
    sql.execute("CREATE INDEX descriptor_name ON objects(layer,qualified_name)")
    sql.execute("CREATE INDEX version_name ON versions(layer,name) WHERE parent_id IS NULL")
    for key, layer, path, role in sql.execute("""
        SELECT m.id,m.layer,f.path,m.role FROM modules m JOIN files f ON f.id=m.file_id
        ORDER BY m.id
    """):
        owner = _owner(sql, layer, path, role)
        if not owner:
            continue
        oid, qualified, uid, kind = owner
        version_id = None
        binding = "path" if qualified else "unresolved"
        if qualified:
            name = qualified + "." + PurePosixPath(path).stem
            versions = sql.execute(
                """
                SELECT id,raw_id FROM versions WHERE layer=? AND name=? AND parent_id IS NULL
                ORDER BY id LIMIT 2
            """,
                (layer, name),
            ).fetchall()
            if len(versions) == 1:
                version_id, raw = versions[0]
                binding = "verified" if _consistent(kind, uid, raw) else "version_conflict"
            elif versions:
                binding = "ambiguous"
        sql.execute(
            "UPDATE modules SET object_id=?,version_id=?,binding=? WHERE id=?",
            (oid, version_id, binding, key),
        )
    sql.execute("""
        UPDATE modules AS m SET binding='ambiguous'
        WHERE binding IN ('verified','path') AND EXISTS (
            SELECT 1 FROM modules alt WHERE alt.object_id=m.object_id
            AND alt.role=m.role AND alt.id!=m.id
        )
    """)


def _missing(sql: sqlite3.Connection) -> None:
    """Only explicit module records indicate an expected body. A form layout is not one."""
    for vid, layer, name, raw in sql.execute("""
        SELECT v.id,v.layer,v.name,v.raw_id FROM versions v
        WHERE v.parent_id IS NULL AND v.name LIKE '%Module'
        AND NOT EXISTS (SELECT 1 FROM modules m WHERE m.version_id=v.id)
        ORDER BY v.id
    """):
        parent, _, stem = name.rpartition(".")
        if not parent or name.count(".") % 2:
            continue
        owners = sql.execute(
            """
            SELECT id,kind,uuid FROM objects WHERE layer=? AND qualified_name=? LIMIT 2
        """,
            (layer, parent),
        ).fetchall()
        owner = owners[0] if len(owners) == 1 else None
        role = ROLES.get(stem)
        binding = "ambiguous" if owners else "unresolved"
        oid = None
        if owner:
            oid, kind, uid = owner
            binding = "verified" if _consistent(kind, uid, raw) else "version_conflict"
            if stem == "Module":
                if kind in _KINDS["form"]:
                    role = "form"
                else:
                    role = "common" if kind == "CommonModule" else "module"
        if stem == "Module" and not role:
            role = "module"
        if not role:
            continue
        if owner and not _compatible(owner[1], role):
            binding = "version_conflict"
        if (
            oid is not None
            and sql.execute(
                "SELECT 1 FROM modules WHERE object_id=? AND role=? AND file_id IS NOT NULL",
                (oid, role),
            ).fetchone()
        ):
            continue
        sql.execute(
            """
            INSERT INTO modules(layer,object_id,version_id,role,content,binding)
            VALUES(?,?,?,?,'missing',?)
        """,
            (layer, oid, vid, role, binding),
        )


class Modules:
    """With a prior inventory the reader still checks every file against the snapshot."""

    def __init__(
        self, sql: sqlite3.Connection, progress: Progress, inventory: Inventory | None
    ) -> None:
        self.sql = sql
        self.progress = progress
        self.inventory = inventory
        self.next_file = 1
        sql.executescript(_SCHEMA)

    def layer(self, name: str) -> Reader:
        return Reader(self, name, self.inventory.layer(name) if self.inventory else None)

    def finish(self, expected: dict, inputs: dict | None = None) -> None:
        if self.inventory:
            self.inventory.finish(expected, inputs)
        self.progress.update(step="index_modules")
        require(
            self.sql.execute("SELECT count(*) FROM files").fetchone()[0] == self.next_file - 1,
            "INDEX",
            "Количество файлов в описи не совпадает с проверенным снимком.",
        )
        _bind(self.sql)
        _missing(self.sql)
