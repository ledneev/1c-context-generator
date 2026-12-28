"""A short-lived, validated view of a sealed index and selected BSL files."""

import codecs
import hashlib
import io
import re
import sqlite3
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import index
from .errors import Problem, require
from .manifest import verified_manifest
from .pipeline import Request
from .progress import Progress
from .storage import Workspace, check_path, fingerprint, inputs, regular, stamp

MAX_SOURCE = 512 * 1024
MAX_FILES = 192
MAX_READ = 256 << 20
_ROLES = {
    "common": "Общий модуль",
    "manager": "Менеджер",
    "object": "Объект",
    "record_set": "Набор записей",
    "form": "Форма",
    "command": "Команда",
    "session": "Сеанс",
    "managed_application": "Управляемое приложение",
    "ordinary_application": "Обычное приложение",
    "external_connection": "Внешнее соединение",
    "value_manager": "Менеджер значения",
}
LAYERS = {"base": "Основа", "extension": "Расширение"}


@dataclass(frozen=True, slots=True)
class Choice:
    id: int
    title: str


@dataclass(frozen=True)
class Library:
    request: Request
    run: str
    index_id: str
    modules: tuple[Choice, ...]
    identities: tuple[tuple[int, ...], ...]

    @property
    def root(self) -> Path:
        return self.request.work.absolute() / self.run

    def guard(self) -> None:
        require(
            _identities(self.request, self.run, self.index_id) == self.identities,
            "INTEGRITY",
            "С момента открытия исходные данные изменились. Откройте индекс заново.",
        )

    @contextmanager
    def connect(self, progress: Progress) -> Iterator[sqlite3.Connection]:
        """Only for this session. Opening and publishing require full index hashes."""
        progress.check()
        self.guard()
        with index._connect(self.root / self.index_id / index.DB, progress, write=False) as sql:
            yield sql
        self.guard()
        progress.check()

    def methods(self, module: int, progress: Progress) -> tuple[Choice, ...]:
        with self.connect(progress) as sql:
            rows = sql.execute(
                """
                SELECT d.id,d.name,d.line,d.end_line,d.partial FROM modules m
                JOIN methods d ON d.file_id=m.file_id WHERE m.id=? ORDER BY d.line
            """,
                (module,),
            )
            return tuple(
                Choice(
                    mid,
                    f"{name}   ·   стр. {line}" + ("   ·   неполный" if partial or not end else ""),
                )
                for mid, name, line, end, partial in rows
            )

    def verify(self, progress: Progress) -> None:
        self.guard()
        with _verified(self.request, self.run, self.index_id, progress):
            pass
        self.guard()


def _identities(request: Request, run: str, idx: str) -> tuple[tuple[int, ...], ...]:
    require(index.INDEX_ID.fullmatch(idx), "INDEX", "Проверьте выбранный индекс.")
    ws = Workspace.open(request.work, run)
    verified_manifest(ws, request.cfe is not None)
    root = ws.root / idx
    originals = inputs(request.cf, request.cfe, ws.root.parent)
    result = []
    for path in (ws.root / "run.json", root / index.SEAL, root / index.DB, *originals.values()):
        info = check_path(path).lstat()
        require(regular(info), "INTEGRITY", "Ожидался обычный файл.")
        result.append(stamp(info))
    return tuple(result)


@contextmanager
def _verified(
    request: Request, run: str, idx: str, progress: Progress
) -> Iterator[sqlite3.Connection]:
    ws = Workspace.open(request.work, run)
    data = verified_manifest(ws, request.cfe is not None)
    for layer, path in inputs(request.cf, request.cfe, ws.root.parent).items():
        progress.update(step="check_" + layer)
        actual = fingerprint(path, progress)
        expected = data["inputs"][layer]
        require(
            all(actual[k] == expected[k] for k in ("bytes", "sha256")),
            "INPUT_CHANGED",
            "Набор входов не соответствует выгрузке.",
        )
    with index.open_index(request.work, run, idx, progress) as sql:
        require(
            sql.execute("PRAGMA user_version").fetchone()[0] == index.SCHEMA,
            "INDEX",
            "Нужен индекс объявлений BSL.",
        )
        yield sql


def open_library(request: Request, run: str, idx: str, progress: Progress | None = None) -> Library:
    progress = progress or Progress()
    progress.check()
    require(request.platform is None, "PLATFORM", "Для контекста не нужен запуск 1С.")
    identities = _identities(request, run, idx)
    with _verified(request, run, idx, progress) as sql:
        progress.update(step="context_modules")
        rows = sql.execute("""
            SELECT m.id,m.layer,coalesce(o.qualified_name,f.path),m.role
            FROM modules m JOIN files f ON f.id=m.file_id
            LEFT JOIN objects o ON o.id=m.object_id
            WHERE m.content='text' ORDER BY m.id
        """)
        modules = [
            Choice(mid, f"{name}   ·   {_ROLES.get(role, role or 'Модуль')}   ·   {LAYERS[layer]}")
            for mid, layer, name, role in rows
        ]
    require(modules, "NO_CODE", "В этой выгрузке нет текстовых модулей.")
    result = Library(
        request, run, idx, tuple(sorted(modules, key=lambda x: x.title.casefold())), identities
    )
    result.guard()
    progress.check()
    return result


@dataclass(frozen=True)
class CheckedFile:
    layer: str
    relative: str
    size: int
    digest: str

    def path(self, root: Path) -> Path:
        parts = PurePosixPath(self.relative)
        require(
            self.layer in LAYERS
            and not parts.is_absolute()
            and parts.as_posix() == self.relative
            and parts.suffix.casefold() == ".bsl"
            and not re.search(r"[\\:]", self.relative)
            and ".." not in parts.parts,
            "PATH",
            "Небезопасный путь к модулю.",
        )
        folder = root / self.layer
        path = check_path(folder.joinpath(*parts.parts))
        info = path.lstat()
        require(
            path.is_relative_to(folder) and regular(info) and info.st_size == self.size,
            "INTEGRITY",
            "Модуль изменён или недоступен.",
        )
        return path

    def verify(self, root: Path, progress: Progress) -> None:
        measured = fingerprint(self.path(root), progress)
        require(measured["sha256"] == self.digest, "INTEGRITY", "Модуль изменился.")


class Bodies:
    """Only reachable files are opened. Keep a small LRU of verified, decoded lines."""

    def __init__(self, root: Path, progress: Progress):
        self.root = root
        self.progress = progress
        self.checked: dict[CheckedFile, tuple[int, ...]] = {}
        self.recent: OrderedDict[CheckedFile, list[str]] = OrderedDict()
        self.bytes_read = 0

    def read(self, file: CheckedFile, start: int, end: int) -> str | None:
        self.progress.check()
        require(1 <= start <= end, "INTEGRITY", "Повреждены границы объявления.")
        path = file.path(self.root)
        before = stamp(path.lstat())
        if file in self.recent:
            require(before == self.checked[file], "INTEGRITY", "Модуль изменился.")
            self.recent.move_to_end(file)
            lines = self.recent[file]
            require(end <= len(lines), "INTEGRITY", "Границы модуля изменились.")
            return "\n".join(lines[start - 1 : end])
        if (
            len(self.checked) >= MAX_FILES and file not in self.checked
        ) or self.bytes_read + file.size > MAX_READ:
            raise Problem("GRAPH_LIMIT", "Достигнут предел чтения.")
        self.bytes_read += file.size
        digest = hashlib.sha256()
        decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8-sig")(), True)
        # Keep small files for repeated in-module calls. For large ones retain only the range.
        small = file.size <= 1024 * 1024
        pieces: list[str] = []
        number, length = 1, 0
        try:
            with path.open("rb") as stream:
                while True:
                    self.progress.check()
                    raw = stream.read(64 * 1024)
                    digest.update(raw)
                    chunk = decoder.decode(raw, final=not raw)
                    if small:
                        pieces.append(chunk)
                    elif number <= end and length <= MAX_SOURCE:
                        for part in _lines(chunk):
                            if start <= number <= end:
                                length += len(part)
                                if length <= MAX_SOURCE:
                                    pieces.append(part)
                            number += int(part.endswith("\n"))
                    if not raw:
                        break
        except UnicodeError as exc:
            raise Problem("INTEGRITY", "Нарушена кодировка модуля.") from exc
        require(
            before == stamp(file.path(self.root).lstat()) and digest.hexdigest() == file.digest,
            "INTEGRITY",
            "Контрольная сумма модуля не совпала.",
        )
        self.checked[file] = before
        if not small:
            require(length > MAX_SOURCE or number >= end, "INTEGRITY", "Нет ожидаемых строк.")
            return None if length > MAX_SOURCE else "".join(pieces).removesuffix("\n")
        lines = "".join(pieces).split("\n")
        if len(lines) <= 50000:
            self.recent[file] = lines
            while len(self.recent) > 8:
                self.recent.popitem(last=False)
        require(end <= len(lines), "INTEGRITY", "Нет ожидаемых строк.")
        return "\n".join(lines[start - 1 : end])


def _lines(chunk: str) -> Iterator[str]:
    """The declaration scanner treats only CR, LF and CRLF as line ends."""
    start = 0
    while (pos := chunk.find("\n", start)) != -1:
        yield chunk[start : pos + 1]
        start = pos + 1
    if start < len(chunk):
        yield chunk[start:]
