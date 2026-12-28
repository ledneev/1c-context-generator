"""Publish a new, checked local book. No service, external resources or Designer."""

import secrets
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import __version__, cards, coverage, navigation, relations, source_pages
from .errors import Problem, require
from .guide import Guide
from .index import _connect, open_index
from .pages import Book
from .pipeline import Request, Snapshot, open_snapshot
from .progress import Progress
from .storage import GIB, check_path, inputs, read_small, save_json, space, stamp

_MARK = b"1c-context-generator output v1\n"


@dataclass(frozen=True)
class Release:
    root: Path
    pages: int
    size: int


def _exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def check_output(output: Path, work: Path, originals: dict[str, Path]) -> Path:
    """Read-only path checks shared by preview and the final Markdown writer."""
    folder = check_path(output, new=True)
    parents = {p.parent for p in originals.values()}
    require(
        folder != Path(folder.anchor)
        and all(
            not folder.is_relative_to(p) and not p.is_relative_to(folder) for p in (*parents, work)
        ),
        "PATH",
        "Выделите для результата отдельный каталог вне входов и рабочего пространства.",
    )
    require(
        len(str(folder).encode("utf-16-le")) // 2 <= 120,
        "PATH",
        "Выберите более короткий --output.",
    )
    for p in (folder, *folder.parents):
        require(
            p.name.casefold() not in {"input", ".research", ".git", ".work", "unpacked"}
            and not (p != folder and _exists(p / ".releases"))
            and not any(
                _exists(p / m)
                for m in (".workspace", "owner.json", "1Cv8.1CD", "ConfigDumpInfo.xml")
            ),
            "PATH",
            "Результат нельзя размещать в служебном каталоге или базе.",
        )
    if _exists(folder):
        require(folder.is_dir(), "OUTPUT", "Результат должен быть каталогом.")
        if any(folder.iterdir()):
            require(
                read_small(folder / ".releases", 128, "OUTPUT") == _MARK,
                "OUTPUT",
                "Выберите папку выпусков или пустой каталог.",
            )
    return folder


def _output(request: Request, output: Path, sql: sqlite3.Connection) -> Path:
    work = check_path(request.work)
    folder = check_output(output, work, inputs(request.cf, request.cfe, work))
    # Planning estimates. Both volumes are also polled during the build.
    (text,) = sql.execute(
        "SELECT coalesce(sum(bytes),0) FROM files WHERE category='bsl'"
    ).fetchone()
    objects = sql.execute("SELECT count(*) FROM objects").fetchone()[0]
    methods = sql.execute("SELECT count(*) FROM methods").fetchone()[0]
    estimate = 2 * text + 8192 * objects + 1024 * methods
    scratch = 64 * 1024 * 1024 + objects * 2048 + methods * 256
    space(work, GIB + scratch)
    same = work.stat().st_dev == folder.parent.stat().st_dev
    space(folder.parent, GIB + estimate + (scratch if same else 0))
    return prepare_output(folder)


def prepare_output(folder: Path) -> Path:
    """Mark a checked destination shared by independent releases and context packets."""
    folder.mkdir(mode=0o700, exist_ok=True)
    check_path(folder)
    marker = folder / ".releases"
    if not any(folder.iterdir()):
        with marker.open("xb") as f:
            f.write(_MARK)
    require(
        read_small(marker, 128, "OUTPUT") == _MARK,
        "OUTPUT",
        "Нужен новый каталог, пустой каталог или ранее созданное хранилище выпусков.",
    )
    return folder


def _render(book: Book, sql: sqlite3.Connection, snapshot: Snapshot) -> None:
    guide = Guide(sql, book)
    guide.prepare()
    with ExitStack() as readers:
        layers = {}
        for name in snapshot.manifest["layers"]:
            layers[name] = source_pages.SourceLayer(guide, name)
            readers.callback(layers[name].close)
        snapshot.inspect(layers.__getitem__)
        for sink in layers.values():
            sink.finish()
    source_pages.modules(guide)
    relations.extension(guide)
    cards.cards(guide)
    cards.directories(guide)
    coverage.coverage(guide)
    coverage.start(guide)
    book.db.commit()


def build_markdown(
    request: Request,
    run_id: str,
    index_id: str,
    output: Path = Path("output"),
    progress: Progress | None = None,
) -> Release:
    progress = progress or Progress()
    require(request.platform is None, "PLATFORM", "Сборка Markdown не требует запуска 1С.")
    token = "p" + secrets.token_hex(8)
    journal: Path | None = None
    state = {
        "schema": 1,
        "tool_version": __version__,
        "run_id": run_id,
        "index_id": index_id,
        "release_id": token,
    }
    owned: dict[Path, tuple[int, ...]] = {}

    def check() -> None:
        for folder, identity in owned.items():
            require(
                stamp(check_path(folder).lstat())[:2] == identity,
                "OWNER",
                "Каталог сборки заменён.",
            )

    def record(status: str, error: str | None = None) -> None:
        if journal is not None:
            check()
            save_json(
                journal / "status.json",
                {
                    **state,
                    "status": status,
                    "step": progress.step,
                    "seconds": progress.elapsed,
                    "error": error,
                },
            )

    try:
        with ExitStack() as stack:
            with (
                open_snapshot(request, run_id, progress) as snapshot,
                open_index(request.work, run_id, index_id, progress, verify_on_close=True) as sql,
            ):
                require(
                    navigation.available(sql),
                    "INDEX",
                    "Для Markdown нужен индекс объявлений этапа 4 или новее.",
                )
                progress.update(f"release_id={token}", step="markdown_prepare")
                out = _output(request, output, sql)
                final = out / token
                stage = out / (".building-" + token)
                require(not _exists(final), "OUTPUT", "Имя выпуска занято.")
                folder = snapshot.workspace.root / token
                for directory in (out, folder, stage):
                    if directory != out:
                        directory.mkdir(mode=0o700, exist_ok=False)
                    owned[directory] = stamp(check_path(directory).lstat())[:2]
                journal = folder
                record("building")
                path = journal / "pages.sqlite"
                with path.open("xb"):
                    pass
                db = stack.enter_context(_connect(path, progress, write=True))
                db.execute("PRAGMA temp_store=MEMORY")
                db.execute("PRAGMA cache_size=-65536")
                book = Book(stage, db, progress)
                _render(book, sql, snapshot)
            snapshot.workspace.check()
            check()
            book.verify()
            state.update(pages=book.count, bytes=book.size)
        progress.check()
        snapshot.workspace.check()
        check()
        require(
            read_small(out / ".releases", 128, "OUTPUT") == _MARK,
            "OUTPUT",
            "Маркер выпуска заменён.",
        )
        space(out)
        space(folder)
        record("verified")
        require(not _exists(final), "OUTPUT", "Имя выпуска занято.")
        progress.check()
        # Same parent, no merge, cleanup, replacement or fallback to a recursive copy.
        stage.rename(final)
        return Release(final, book.count, book.size)
    except (OSError, Problem, KeyboardInterrupt) as exc:
        error = (
            exc.code
            if isinstance(exc, Problem)
            else "IO"
            if isinstance(exc, OSError)
            else "CANCELLED"
        )
        try:
            record("cancelled" if error == "CANCELLED" else "failed", error)
        except (Problem, OSError):
            pass
        raise
