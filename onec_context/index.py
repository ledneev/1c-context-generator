"""Private, immutable index builds. Only the last seal grants read access."""

import hashlib
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from . import __version__
from .changes import relate_changes
from .errors import Problem, require
from .inventory import SCHEMA as XML_SCHEMA
from .inventory import Inventory, verify_database
from .manifest import verified_manifest
from .mapping import relate_objects
from .metadata import packed
from .modules import Modules
from .pipeline import Request, open_snapshot
from .progress import Progress
from .storage import (
    GIB,
    Workspace,
    check_path,
    fingerprint,
    read_json,
    read_small,
    regular,
    space,
    stamp,
)

INDEX_ID = re.compile(r"i[0-9a-f]{10}")
SCHEMA = 2
WRITERS = {XML_SCHEMA: ("0.3.0",), SCHEMA: ("0.4.0", "0.5.0", "0.6.0", "0.7.0")}
DB = "index.sqlite"
SEAL = "complete.json"


def _valid(condition: object) -> None:
    require(condition, "INDEX", "Индекс отсутствует, изменён или несовместим. Повторите index.")


def _members(folder: Path, sealed: bool) -> None:
    check_path(folder)
    allowed = {DB, SEAL} if sealed else {DB}
    for path in folder.iterdir():
        _valid(path.name in allowed and regular(path.lstat()))
        allowed.remove(path.name)
    _valid(not allowed)


def index_candidate(ws: Workspace, name: str, paired: bool) -> bool:
    """Cheap filter for the picker. Only open_index verifies the actual SQLite content."""
    _valid(INDEX_ID.fullmatch(name))
    folder = check_path(ws.root / name)
    _members(folder, True)
    saved = read_json(folder / SEAL)
    return (
        saved.get("schema") == SCHEMA
        and saved.get("tool_version") in WRITERS[SCHEMA]
        and saved.get("paired") is paired
        and saved.get("run_id") == ws.root.name
        and saved.get("index_id") == name
        and saved.get("manifest_sha256")
        == read_small(ws.root / "complete.sha256", 64, "MANIFEST").decode("ascii")
        and saved.get("bytes") == (folder / DB).lstat().st_size
        and bool(re.fullmatch("[a-f0-9]{64}", str(saved.get("sha256", ""))))
    )


@contextmanager
def _connect(path: Path, progress: Progress, *, write: bool) -> Iterator[sqlite3.Connection]:
    """Bound cancellation latency during long statements as well as file reads."""
    stopped: Problem | OSError | None = None
    next_check = time.monotonic() + 5

    def poll() -> int:
        nonlocal stopped, next_check
        try:
            progress.check()
            now = time.monotonic()
            if now >= next_check:
                next_check = now + 5
                if write:
                    space(path.parent)
                if not progress.step.startswith("verify_"):
                    progress.update()
            return 0
        except (Problem, OSError) as exc:
            stopped = exc
            return 1

    uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro&immutable=1")
    try:
        with closing(sqlite3.connect(uri, uri=True)) as sql:
            sql.set_progress_handler(poll, 20000)
            sql.execute("PRAGMA trusted_schema=OFF")
            if not write:
                sql.row_factory = sqlite3.Row
                sql.execute("PRAGMA query_only=ON")
                sql.execute("PRAGMA temp_store=MEMORY")
            yield sql
    except sqlite3.Error as exc:
        progress.check()
        if stopped is not None:
            raise stopped from exc
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise Problem("DISK", "Недостаточно места для SQLite.") from exc
        raise Problem("SQLITE", "Не удалось записать или прочитать локальный индекс.") from exc


def _seal(
    ws: Workspace,
    folder: Path,
    paired: bool,
    progress: Progress,
    schema: int = SCHEMA,
    writer: str = __version__,
) -> dict:
    info = fingerprint(folder / DB, progress)
    ws.check()
    return {
        "schema": schema,
        "tool_version": writer,
        "paired": paired,
        "run_id": ws.root.name,
        "index_id": folder.name,
        "manifest_sha256": hashlib.sha256(
            read_small(ws.root / "run.json", 256 * 1024, "MANIFEST")
        ).hexdigest(),
        "bytes": info["bytes"],
        "sha256": info["sha256"],
    }


def _copy_inventory(
    sql: sqlite3.Connection, work: Path, run_id: str, index_id: str, progress: Progress
) -> None:
    def report(status: int, remaining: int, total: int) -> None:
        progress.update(f"{total - remaining}/{total}")
        space(work)

    with open_index(work, run_id, index_id, progress) as old:
        require(
            old.execute("PRAGMA user_version").fetchone()[0] == XML_SCHEMA,
            "INDEX",
            "Для --from-index требуется проверенный индекс этапа 3.",
        )
        progress.update(step="copy_inventory")
        old.backup(sql, pages=2048, progress=report)
    sql.execute("PRAGMA foreign_keys=OFF")
    sql.execute("PRAGMA temp_store=MEMORY")
    sql.execute("PRAGMA cache_size=-32768")


def index_budget(manifest: dict) -> int:
    estimate = sum(r["bytes"] // 4 + 1024 * r["files"] for r in manifest["layers"].values())
    return GIB + max(64 << 20, estimate)


def build_index(
    request: Request,
    run_id: str,
    progress: Progress | None = None,
    *,
    from_index: str | None = None,
) -> Path:
    progress = progress or Progress()
    require(request.platform is None, "PLATFORM", "Индексация не требует выбора платформы.")
    with open_snapshot(request, run_id, progress) as snapshot:
        ws, manifest = snapshot.workspace, snapshot.manifest
        progress.update(step="index_prepare")
        space(ws.root, index_budget(manifest))
        folder = ws.root / ("i" + secrets.token_hex(5))
        folder.mkdir(mode=0o700, exist_ok=False)
        identity = stamp(folder.lstat())[:2]
        check_path(folder)
        path = folder / DB
        with path.open("xb"):
            pass
        file_id = stamp(path.lstat())[:2]
        _members(folder, False)
        with _connect(path, progress, write=True) as sql:
            inventory = None
            if from_index is None:
                inventory = Inventory(sql, progress)
            else:
                _copy_inventory(sql, request.work, run_id, from_index, progress)
            modules = Modules(sql, progress, inventory)
            snapshot.inspect(modules.layer)
            space(folder)
            modules.finish(manifest["layers"], manifest["inputs"])
            relate_objects(sql, progress)
            relate_changes(sql, progress)
            sql.execute(f"PRAGMA user_version={SCHEMA}")
            verify_database(sql, progress)
        progress.update(step="seal_index")
        _members(folder, False)
        seal = _seal(ws, folder, request.cfe is not None, progress)

    # Re-check the workspace after the final input and manifest checks.
    ws.check()
    _members(folder, False)
    _valid(stamp(folder.lstat())[:2] == identity and stamp(path.lstat())[:2] == file_id)
    space(folder)
    progress.check()
    with (folder / SEAL).open("xb") as stream:
        stream.write(packed(seal).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    return folder


@contextmanager
def open_index(
    work: Path,
    run_id: str,
    index_id: str,
    progress: Progress | None = None,
    *,
    verify_on_close: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Read an existing historical report. Rebuilding always rechecks the original files."""
    progress = progress or Progress()
    progress.update(step="read_index")
    require(INDEX_ID.fullmatch(index_id), "PATH", "Неверный идентификатор индекса.")
    ws = Workspace.open(work, run_id)
    folder = check_path(ws.root / index_id)
    _members(folder, True)
    saved = read_json(folder / SEAL)
    paired = saved.get("paired") is True
    _valid(saved.get("paired") is paired)
    manifest = verified_manifest(ws, paired)
    schema = saved.get("schema", -1)
    _valid(type(schema) is int and schema in WRITERS)
    writer = saved.get("tool_version", "")
    _valid(writer in WRITERS[schema])
    _valid(saved == _seal(ws, folder, paired, progress, schema, writer))
    _members(folder, True)
    progress.check()
    with _connect(folder / DB, progress, write=False) as sql:
        _valid(sql.execute("PRAGMA user_version").fetchone()[0] == schema)
        sources = sql.execute("SELECT * FROM sources ORDER BY layer LIMIT 3").fetchall()
        _valid([r["layer"] for r in sources] == sorted(manifest["layers"]))
        for row in sources:
            layer = row["layer"]
            _valid(
                row["tree_sha256"] == manifest["layers"][layer]["sha256"]
                and row["input_sha256"] == manifest["inputs"][layer]["sha256"]
            )
        yield sql
    if verify_on_close:
        progress.update(step="recheck_index")
        _members(folder, True)
        _valid(
            saved == read_json(folder / SEAL) == _seal(ws, folder, paired, progress, schema, writer)
        )
