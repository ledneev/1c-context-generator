"""Disposable lexical hints. Index, ownership and source checks never depend on the cache."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from . import calls
from .errors import Problem, require
from .storage import Workspace, check_path, read_small, regular, space, stamp

_REVISION = b"calls-v2\0"
_LIMIT = 1024 * 1024
_PATH = re.compile(r"\w{1,256}(?:\.\w{1,256}){0,2}")


class Cache:
    def __init__(self) -> None:
        self.db: sqlite3.Connection | None = None
        self.hits = 0

    def references(self, body: str, first: int) -> calls.References:
        if self.db is None:
            return calls.scan(body, first)
        key = hashlib.sha256(_REVISION + str(first).encode() + b"\0" + body.encode()).digest()
        try:
            row = self.db.execute(
                "SELECT payload,digest FROM hints WHERE key=? AND length(payload)<=?",
                (key, _LIMIT),
            ).fetchone()
            if row:
                found = self._decode(key, row, first, first + body.count("\n"))
                if found is not None:
                    self.hits += 1
                    return found
        except sqlite3.Error:
            return calls.scan(body, first)

        result = calls.scan(body, first)
        raw = json.dumps(
            [result.truncated, [[r.path, r.line, r.kind] for r in result.items]],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        # A concurrent reader or a full cache must not invalidate a good packet.
        if len(raw) <= _LIMIT:
            with suppress(sqlite3.Error):
                self.db.execute(
                    "INSERT OR REPLACE INTO hints VALUES(?,?,?)",
                    (key, raw, hashlib.sha256(key + raw).digest()),
                )
        return result

    @staticmethod
    def _decode(key: bytes, row: tuple, first: int, last: int) -> calls.References | None:
        raw, digest = row
        if not isinstance(raw, bytes) or hashlib.sha256(key + raw).digest() != digest:
            return None
        try:
            truncated, rows = json.loads(raw)
            if (
                type(truncated) is not bool
                or not isinstance(rows, list)
                or len(rows) > calls.MAX_REFS
            ):
                return None
            items = []
            for name, line, kind in rows:
                if (
                    not isinstance(name, str)
                    or not _PATH.fullmatch(name)
                    or type(line) is not int
                    or not first <= line <= last
                    or kind not in ("call", "object", "dynamic")
                    or (
                        kind == "object"
                        and (
                            name.count(".") != 1
                            or name.partition(".")[0].casefold() not in calls.MANAGERS
                        )
                    )
                ):
                    return None
                items.append(calls.Reference(name, line, kind))
            return calls.References(tuple(items), truncated)
        except (ValueError, TypeError, RecursionError):
            return None


def _location(ws: Workspace) -> tuple[Path, bool]:
    """Never adopt an arbitrary database or follow SQLite side files."""
    ws.check()
    folder = check_path(ws.root / "graph-v1", new=True)
    marker = folder / ".owner"
    path = folder / "hints.sqlite"
    new = not folder.exists()
    if new:
        space(ws.root)
        folder.mkdir(mode=0o700, exist_ok=False)
        check_path(folder)
        with path.open("xb"):
            pass
    info = check_path(path).lstat()
    require(regular(info), "OWNER", "Кеш недоступен.")
    expected = f"{ws.owner['nonce']} {stamp(info)[:2]}".encode()
    if new:
        with marker.open("xb") as stream:
            stream.write(expected)
    require(
        read_small(marker, 256, "OWNER") == expected and set(folder.iterdir()) == {path, marker},
        "OWNER",
        "Кеш не принадлежит запуску.",
    )
    return path, new


@contextmanager
def cached(ws: Workspace) -> Iterator[Cache]:
    cache = Cache()
    db = None
    try:
        try:
            path, new = _location(ws)
            db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.1)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA journal_mode=MEMORY")
            db.execute("PRAGMA max_page_count=16384")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _LIMIT + 4096)
            if new:
                db.execute(
                    "CREATE TABLE hints(key BLOB PRIMARY KEY,payload BLOB,digest BLOB) WITHOUT ROWID"
                )
                db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                cache.db = db
        except (OSError, sqlite3.Error, Problem):
            pass
        yield cache
        if cache.db:
            with suppress(sqlite3.Error):
                cache.db.commit()
    finally:
        if db:
            db.close()
