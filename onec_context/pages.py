"""Small Markdown dialect, bounded pagination and verification of the bytes on disk."""

import hashlib
import os
import posixpath
import re
import sqlite3
import stat
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

from .errors import Problem, require
from .progress import Measures, Progress
from .storage import check_path, plain, regular, space, stamp

MAX_PAGE = 64 * 1024
_PATH = re.compile(r"(?:[a-z0-9][a-z0-9-]*/){0,5}[a-z0-9][a-z0-9-]*\.md")
_DEVICE = re.compile(r"(?:^|/)(?:con|prn|aux|nul|com\d|lpt\d)(?:/|\.)")
_LINK = re.compile(r"\[([\w .·№–—→←?-]+)\]\(((?:\.\./)*[a-z0-9/-]+\.md)\)")
_FENCE = re.compile(r"^```text\n(?:[0-9]+\+? \| [^\n]*\n)+```$", re.MULTILINE)
_INLINE = re.compile(r"`[^`\n]+`")
_UNSAFE = re.compile(r"[`\[\]<>!\x00-\x08\x0b-\x1f]|://|www\.|[\w.+-]+@[\w-]+\.", re.IGNORECASE)
_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]"
)
_LOCAL = re.compile(
    r"(?i)\bfile:(?=[\\/])|[a-z]:(?=[\\/])(?!//)|\\\\(?=[^\\\s])"
    r"|(?<![\w/])/(?=(?:home|users|var|etc|tmp|opt|usr|mnt|root|private)/)"
)


def valid(
    ok: object, reason: str = "Нарушена целостность страниц, разметки или переходов."
) -> None:
    require(ok, "MARKDOWN", reason)


def key(*parts: str) -> str:
    """Components are length-prefixed. The page register also checks for collisions."""
    digest = hashlib.sha256()
    for part in parts:
        raw = part.encode()
        digest.update(len(raw).to_bytes(8, "big") + raw)
    return digest.hexdigest()[:20]


def visible(text: str) -> str:
    """Make control characters and local absolute path syntax visible as data."""
    text = _CONTROL.sub(lambda m: f"⟨U+{ord(m[0]):04X}⟩", text)
    if "/" not in text and "\\" not in text:
        return text
    return _LOCAL.sub(lambda m: m[0][:-1] + f"⟨U+{ord(m[0][-1]):04X}⟩", text)


def data(text: str | None) -> str:
    """Only trusted, fixed labels may be used outside code spans."""
    if text is None:
        return "—"
    if not text:
        return "«»"
    clean = visible(text).replace("`", "⟨U+0060⟩").replace("\n", "⟨LF⟩").replace("\t", "⟨TAB⟩")
    # CommonMark strips one space from both ends of a code span in this case.
    if clean.startswith(" ") and clean.endswith(" ") and clean.strip(" "):
        clean = " " + clean + " "
    return "`" + clean + "`"


def short(text: str | None, limit: int = 256) -> str:
    if text and len(text) > limit:
        text = text[:limit] + "…"
    return data(text)


def values(label: str, text: str) -> Iterator[str]:
    """Break up even a single oversized field. Do not truncate at a byte boundary."""
    if len(text) <= 2048:
        yield f"- {label} · {data(text)}\n"
        return
    for start in range(0, len(text), 1024):
        yield f"- {label} · фрагмент {1 + start // 1024} · {data(text[start : start + 1024])}\n"


@lru_cache(maxsize=4096)
def _prefix(parent: str, other: str) -> str:
    result = posixpath.relpath("/" + other, "/" + parent)
    return "" if result == "." else result + "/"


def link(source: str, target: str, label: str) -> str:
    parent = source.rpartition("/")[0]
    other, _, name = target.rpartition("/")
    return f"[{label}]({_prefix(parent, other)}{name})"


def _path(path: str) -> None:
    valid(len(path) <= 100 and _PATH.fullmatch(path) and not _DEVICE.search(path))


def targets(path: str, text: str) -> Iterator[str]:
    """Parse only the constructs the renderer emits. Reject unconsumed markup."""
    valid(text.startswith("# ") and text.endswith("\n") and "\r" not in text and "\0" not in text)
    # A source line always starts with its number, so it cannot close a fence.
    plain_text = _FENCE.sub("", text) if "```" in text else text
    plain_text = _INLINE.sub("", plain_text)
    valid(not _UNSAFE.search(_LINK.sub("", plain_text)), "Недопустимая разметка вне данных.")
    directory = posixpath.dirname(path)
    for match in _LINK.finditer(plain_text):
        address = match[2]
        other = posixpath.normpath(posixpath.join(directory, address))
        _path(other)
        valid(link(path, other, match[1]) == match[0])
        yield other


class Book:
    """One new directory and a private SQLite register outside the delivered pages."""

    def __init__(self, root: Path, db: sqlite3.Connection, progress: Progress):
        self.root = check_path(root)
        self.db = db
        self.progress = progress
        self.count = self.size = 0
        self._dirs = {self.root: stamp(self.root.lstat())[:2]}
        db.executescript("""
            CREATE TABLE pages (
                id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, bytes INTEGER, digest BLOB
            );
            CREATE TABLE edges (
                src INTEGER, dst INTEGER, PRIMARY KEY(src,dst)
            ) WITHOUT ROWID;
        """)

    def _check(self, directory: Path) -> None:
        info = directory.lstat()
        valid(
            plain(info)
            and stat.S_ISDIR(info.st_mode)
            and self._dirs.get(directory) == stamp(info)[:2]
        )

    def _file(self, path: str) -> Path:
        current = self.root
        self._check(current)
        parts = path.split("/")
        for name in parts[:-1]:
            current /= name
            if current not in self._dirs:
                try:
                    current.mkdir(mode=0o700)
                except FileExistsError as exc:
                    raise Problem("MARKDOWN", "Обнаружен посторонний подкаталог.") from exc
                self._dirs[current] = stamp(current.lstat())[:2]
            self._check(current)
        return current / parts[-1]

    def _tick(self, count: int) -> None:
        self.progress.check()
        if count % 16 == 0:
            total = self.count if self.progress.step == "markdown_publish" else None
            self.progress.update(
                f"{count} стр. · {self.size >> 20} МиБ", measures=Measures(count, "pages", total)
            )
        if count % 256 == 0:
            space(self.root)

    def _address(self, path: str) -> int:
        # A link can precede its target. Such a reservation still needs a body.
        row = self.db.execute("SELECT id FROM pages WHERE path=?", (path,)).fetchone()
        if row is not None:
            return row[0]
        result = self.db.execute("INSERT INTO pages(path) VALUES(?)", (path,))
        assert result.lastrowid is not None
        return result.lastrowid

    def write(self, path: str, body: bytes) -> None:
        self._tick(self.count)
        _path(path)
        valid(0 < len(body) <= MAX_PAGE, "Пустая страница или превышен лимит 64 КиБ.")
        try:
            text = body.decode("utf8")
        except UnicodeDecodeError as exc:
            raise Problem("MARKDOWN", "Страница содержит недопустимые байты UTF-8.") from exc
        source = self._address(path)
        outgoing = sorted(set(targets(path, text)))
        added = self.db.execute(
            "UPDATE pages SET bytes=?,digest=? WHERE id=? AND digest IS NULL",
            (len(body), hashlib.sha256(body).digest(), source),
        )
        valid(added.rowcount == 1, "Повтор адреса страницы.")
        self.db.executemany(
            "INSERT INTO edges VALUES(?,?)",
            ((source, self._address(target)) for target in outgoing),
        )
        with self._file(path).open("xb") as stream:
            stream.write(body)
        self.size += len(body)
        self.count += 1

    def _walk(self, current: Path, prefix: str = "") -> Iterator[tuple[str, str]]:
        self._check(current)
        with os.scandir(current) as entries:
            for entry in entries:
                path = prefix + entry.name
                # Windows DirEntry.stat may omit the hard-link count.
                info = os.lstat(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    valid(plain(info) and Path(entry.path) in self._dirs)
                    yield from self._walk(Path(entry.path), path + "/")
                else:
                    valid(regular(info) and 0 < info.st_size <= MAX_PAGE)
                    yield path, entry.path

    def verify(self) -> None:
        """Check the graph of the rendered bytes, then compare every file to those bytes."""
        self.progress.update(step="markdown_verify")
        total, written = self.db.execute("SELECT count(*),count(digest) FROM pages").fetchone()
        valid(
            total == written == self.count and total > 0, "Выпуск пуст или отсутствует цель ссылки."
        )
        self.progress.update(step="markdown_reachability")
        reachable = self.db.execute("""
            WITH RECURSIVE reachable(id) AS (
                SELECT id FROM pages WHERE path='index.md'
                UNION SELECT e.dst FROM edges e JOIN reachable r ON e.src=r.id
            ) SELECT count(*) FROM reachable
        """).fetchone()[0]
        valid(reachable == total, "Обнаружены страницы, недостижимые из index.md.")
        self.db.commit()
        self.progress.update(step="markdown_publish")
        seen = 0
        for path, file in self._walk(self.root):
            self._tick(seen)
            row = self.db.execute("SELECT bytes,digest FROM pages WHERE path=?", (path,)).fetchone()
            valid(row is not None, "В каталог выпуска добавлен посторонний файл.")
            with open(file, "rb") as stream:
                raw = stream.read(MAX_PAGE + 1)
            valid(
                len(raw) == row[0] and hashlib.sha256(raw).digest() == row[1],
                "Страница изменилась после записи.",
            )
            seen += 1
        valid(seen == total, "Число страниц на диске не совпало с реестром.")
        self.progress.check()


def part(first: str, number: int) -> str:
    return first if number == 1 else f"{first[:-3]}-p{number}.md"


class Pager:
    """A bounded series with the same origin, key and context on every part."""

    def __init__(
        self,
        book: Book,
        first: str,
        title: str,
        context: str = "",
        *,
        on_page: Callable[[str, str, str], None] | None = None,
    ):
        self.book, self.first, self.on_page = book, first, on_page
        self.number = 1
        self.start = self.end = ""
        self.header = f"# {title}\n\n".encode()
        self.context = (context.rstrip() + "\n\n").encode() if context else b""
        self.capacity = MAX_PAGE - len(self.header) - len(self.context) - 1024
        valid(self.capacity >= 32768)
        self.body = bytearray()

    @property
    def path(self) -> str:
        return part(self.first, self.number)

    def add(self, block: str | bytes, start: str = "", end: str = "") -> None:
        content = block.encode() if isinstance(block, str) else block
        valid(len(content) <= self.capacity)
        if len(content) + len(self.body) > self.capacity:
            self._flush(True)
        self.body.extend(content)
        if start:
            if not self.start:
                self.start = start
            self.end = end or start

    def _flush(self, more: bool) -> None:
        path = self.path
        nav = []
        if path != "index.md":
            nav.append(link(path, "index.md", "Начало"))
        if self.number > 1:
            nav.append(link(path, self.first, "Первая часть"))
            nav.append(link(path, part(self.first, self.number - 1), "Назад"))
        nav.append(f"Часть {self.number}")
        if more:
            nav.append(link(path, part(self.first, self.number + 1), "Далее"))
        top = " · ".join(nav) + "\n\n"
        tail = "\n"
        if more:
            tail += "\n" + nav[-1] + "\n"
        payload = self.header + top.encode() + self.context + self.body + tail.encode()
        self.book.write(path, payload)
        if self.on_page is not None:
            self.on_page(path, self.start, self.end)
        self.number += 1
        self.body.clear()
        self.start = self.end = ""

    def finish(self) -> None:
        self._flush(False)
