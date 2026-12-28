"""Local paths, ownership and streamed input handling."""

import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from .errors import Problem, require
from .progress import Measures, Progress

GIB = 1 << 30
CHUNK = 1 << 20
RUN_ID = re.compile(r"r[0-9a-f]{10}")
WORK_MARK = b"1c-context-generator workspace v1\n"
# Names observed after the training platform closed an isolated database.
DB_AUXILIARY = {
    "1Cv8snc.1CD",
    "1Cv8.1CD.cfl",
    "1Cv8.1CL.cfl",
    "1Cv8.cgr.cfl",
    "1Cv8snc.1CD.cfl",
    "1Cv8snc.1CL.cfl",
    "1Cv8tmp.1CD.cfl",
    "1Cv8tmp.1CL.cfl",
}


def plain(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return not (stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def regular(info: os.stat_result) -> bool:
    return plain(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def check_path(path: Path, *, new: bool = False) -> Path:
    """Reject indirection before resolving or opening any file."""
    raw = str(path)
    require(
        not raw.startswith(("\\\\", "//")) and ".." not in path.parts,
        "PATH",
        "Нужен прямой путь на локальном диске.",
    )
    require(not path.drive or path.is_absolute(), "PATH", "Укажите полный путь с диском.")
    absolute = Path(os.path.abspath(path))
    if os.name == "nt":
        require(
            len(absolute.drive) == 2 and ctypes.windll.kernel32.GetDriveTypeW(absolute.anchor) == 3,
            "PATH",
            "Требуется локальный фиксированный диск.",
        )
    for item in [*reversed(absolute.parents), absolute]:
        name = item.name
        if name:
            reserved = (
                os.path.isreserved(name)
                if hasattr(os.path, "isreserved")
                else PureWindowsPath(name).is_reserved()
            )
            require(
                not reserved
                and not name.endswith((" ", "."))
                and not re.search(r"""[\x00-\x1f<>:"/\\|?*]""", name),
                "PATH",
                "Недопустимый компонент пути.",
            )
        try:
            info = item.lstat()
        except FileNotFoundError as e:
            if new and item == absolute:
                continue
            raise Problem("PATH", "Путь или родительский каталог отсутствует.") from e
        require(plain(info), "PATH", "Ссылки и точки повторной обработки запрещены.")
        if item != absolute:
            require(stat.S_ISDIR(info.st_mode), "PATH", "Ожидался каталог.")
    return absolute.resolve(strict=not new)


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def space(path: Path, needed: int = GIB) -> int:
    available = free_bytes(path)
    require(
        available >= needed,
        "DISK",
        f"Свободно {available / GIB:.2f} ГиБ, необходимо от {needed / GIB:.2f} ГиБ.",
    )
    return available


def input_file(path: Path, suffix: str, work: Path) -> Path:
    p = check_path(path)
    info = p.lstat()
    require(
        p.suffix.lower() == suffix and regular(info) and info.st_size > 0,
        "INPUT",
        f"Нужен обычный непустой файл {suffix}.",
    )
    require(
        not p.is_relative_to(work) and not work.is_relative_to(p.parent),
        "PATH",
        "Разделите каталоги входов и рабочих данных.",
    )
    with p.open("rb") as f:
        require(f.read(1), "INPUT", f"Невозможно прочитать {suffix}.")
    return p


def inputs(cf: Path, cfe: Path | None, work: Path) -> dict[str, Path]:
    require(cf is not None, "INPUT", "Требуется CF.")
    result = {"base": input_file(cf, ".cf", work)}
    if cfe is not None:
        result["extension"] = input_file(cfe, ".cfe", work)
    return result


def stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def fingerprint(path: Path, progress: Progress, destination: Path | None = None) -> dict:
    """Stream without opening the original for writing. Never replace a target."""
    check_path(path)
    before = path.lstat()
    require(regular(before), "INPUT", "Ожидался обычный файл без ссылок.")
    digest = hashlib.sha256()
    total = 0
    if destination:
        check_path(destination, new=True)
    with path.open("rb") as f:
        out = destination.open("xb") if destination else None
        try:
            while data := f.read(CHUNK):
                progress.update(
                    f"{total >> 20}/{before.st_size >> 20} МиБ",
                    measures=Measures(total, "bytes", before.st_size),
                )
                digest.update(data)
                total += len(data)
                if out:
                    if destination and total % (64 * CHUNK) == 0:
                        space(destination.parent)
                    out.write(data)
        finally:
            if out:
                out.close()
    require(
        stamp(before) == stamp(path.lstat()) and total == before.st_size,
        "INPUT_CHANGED",
        "Файл изменился во время чтения.",
    )
    return {"bytes": total, "sha256": digest.hexdigest(), "mtime_ns": before.st_mtime_ns}


def read_small(path: Path, limit: int, code: str) -> bytes:
    try:
        check_path(path)
        if not regular(path.lstat()):
            raise ValueError
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if not 0 < len(data) <= limit:
            raise ValueError
        return data
    except (OSError, ValueError, Problem) as e:
        raise Problem(code, "Служебный файл отсутствует или некорректен.") from e


def parse_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise TypeError
        return value
    except (ValueError, TypeError, RecursionError) as e:
        raise Problem("MANIFEST", "Неверная структура локального манифеста.") from e


def read_json(path: Path) -> dict[str, Any]:
    return parse_json(read_small(path, 256 * 1024, "MANIFEST"))


def save_json(path: Path, value: dict) -> bytes:
    content = (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()
    check_path(path, new=True)
    if path.exists():
        require(regular(path.lstat()), "PATH", "Служебный файл подменён.")
    pending = path.with_suffix("." + secrets.token_hex(6) + ".tmp")
    with pending.open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(pending, path)
    return content


def check_work(work: Path, *, create: bool, preview: bool = False) -> Path:
    """Preview accepts an empty or missing leaf without creating it or its marker."""
    path = check_path(work, new=create or preview)
    require(
        path != Path(path.anchor) and not re.search("[';]", str(path)),
        "PATH",
        "Выберите отдельный каталог без апострофа и точки с запятой.",
    )
    require(
        not any(
            p.name.lower() in {"input", ".research", ".git", "output", "unpacked"}
            for p in (path, *path.parents)
        ),
        "PATH",
        "Служебные каталоги и входы нельзя использовать для работы.",
    )
    for parent in (path, *path.parents):
        forbidden = ["1Cv8.1CD", "ConfigDumpInfo.xml", "owner.json", ".releases"]
        if parent != path:
            forbidden.append(".workspace")
        for marker_name in forbidden:
            try:
                (parent / marker_name).lstat()
            except FileNotFoundError:
                continue
            raise Problem(
                "PATH", "Нельзя работать внутри базы, выгрузки, выпуска или другого запуска."
            )
    if preview and (not path.exists() or (path.is_dir() and not any(path.iterdir()))):
        return path
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    require(path.is_dir(), "PATH", "Нужен рабочий каталог.")
    marker = path / ".workspace"
    if create and not any(path.iterdir()):
        with marker.open("xb") as f:
            f.write(WORK_MARK)
    require(
        read_small(marker, 128, "WORKSPACE") == WORK_MARK,
        "WORKSPACE",
        "Нужен пустой каталог или ранее созданное рабочее пространство.",
    )
    return path


@dataclass
class Workspace:
    root: Path
    owner: dict
    _owned: dict[Path, tuple[int, ...]] = field(default_factory=dict)
    _folders: dict[Path, tuple[int, ...]] = field(default_factory=dict)

    @classmethod
    def create(cls, work: Path) -> "Workspace":
        parent = check_work(work, create=True)
        root = parent / ("r" + secrets.token_hex(5))
        root.mkdir(mode=0o700, exist_ok=False)
        owner = {
            "tool": "1c-context-generator",
            "schema": 1,
            "id": root.name,
            "root": str(root),
            "identity": list(stamp(root.lstat())[:2]),
            "nonce": secrets.token_hex(16),
        }
        with (root / "owner.json").open("xb") as f:
            f.write(json.dumps(owner, ensure_ascii=False).encode())
        ws = cls(root, owner)
        ws.check()
        for folder in ("in", "ib", "tmp", "logs", "base"):
            ws.create_folder(folder)
        return ws

    def create_folder(self, name: str) -> None:
        require(
            name in {"in", "ib", "tmp", "logs", "base", "extension"}, "PATH", "Неизвестный каталог."
        )
        directory = self.root / name
        directory.mkdir()
        self._folders[directory] = stamp(directory.lstat())[:2]

    @classmethod
    def open(cls, work: Path, run_id: str) -> "Workspace":
        require(RUN_ID.fullmatch(run_id), "PATH", "Неверный идентификатор запуска.")
        parent = check_work(work, create=False)
        root = check_path(parent / run_id)
        ws = cls(root, read_json(root / "owner.json"))
        ws.check()
        return ws

    def check(self) -> None:
        root = check_path(self.root)
        owner = read_json(root / "owner.json")
        require(
            root == self.root
            and read_small(root.parent / ".workspace", 128, "WORKSPACE") == WORK_MARK
            and owner == self.owner
            and owner.get("tool") == "1c-context-generator"
            and owner.get("schema") == 1
            and owner.get("id") == root.name
            and owner.get("root") == str(root)
            and owner.get("identity") == list(stamp(root.lstat())[:2])
            and re.fullmatch("[0-9a-f]{32}", str(owner.get("nonce", ""))),
            "OWNER",
            "Не удалось подтвердить владение каталогом.",
        )
        for directory, identity in self._folders.items():
            info = directory.lstat()
            require(
                plain(info) and stat.S_ISDIR(info.st_mode) and stamp(info)[:2] == identity,
                "OWNER",
                "Служебный каталог заменён.",
            )

    def check_services(self) -> set[Path]:
        """Only inspect the small folders passed to 1C, never follow a link."""
        self.check()
        todo = [self.root / p for p in ("in", "ib", "tmp", "logs")]
        seen: set[Path] = set()
        while todo:
            for entry in todo.pop().iterdir():
                seen.add(entry)
                info = entry.lstat()
                require(
                    len(seen) <= 10000
                    and plain(info)
                    and (regular(info) or stat.S_ISDIR(info.st_mode)),
                    "PATH",
                    "Небезопасный состав служебного каталога.",
                )
                if stat.S_ISDIR(info.st_mode):
                    todo.append(entry)
        return seen

    def record_auxiliary(self, before: set[Path]) -> None:
        """Track known database side files created during a successful child run."""
        db = self.root / "ib"
        logs = db / "1Cv8Log"
        for path in self.check_services():
            if path in before and path not in self._owned:
                continue
            info = path.lstat()
            if path == logs and stat.S_ISDIR(info.st_mode):
                self._folders[logs] = stamp(info)[:2]
            elif (
                regular(info)
                and (path.suffix != ".cfl" or info.st_size == 0)
                and (
                    (path.parent == db and path.name in DB_AUXILIARY)
                    or (
                        path.parent == logs and re.fullmatch(r"1Cv8\.lgf|[0-9]{14}\.lgp", path.name)
                    )
                )
            ):
                self._owned[path] = stamp(info)

    def before_command(self) -> set[Path]:
        existing = self.check_services()
        for path in self._owned:
            self.unchanged(path)
        return existing

    def unchanged(self, path: Path) -> None:
        info = check_path(path).lstat()
        require(
            regular(info) and stamp(info) == self._owned.get(path),
            "OWNER",
            "Рабочий файл изменён или подменён.",
        )

    def remember(self, path: Path) -> None:
        """Only files created in this process can ever become cleanup candidates."""
        info = check_path(path).lstat()
        require(
            regular(info)
            and path.relative_to(self.root).as_posix()
            in {
                "in/base.cf",
                "in/extension.cfe",
                "ib/1Cv8.1CD",
            },
            "OWNER",
            "Этот временный файл не принадлежит запуску.",
        )
        previous = self._owned.get(path)
        require(
            not previous or previous[:2] == stamp(info)[:2], "OWNER", "Временный файл был заменён."
        )
        self._owned[path] = stamp(info)

    def clean(self) -> None:
        """No recursive delete and no accepting a cleanup path from the command line."""
        self.check_services()
        folders = [self.root / p for p in ("ib", "in", "tmp")]
        logs = self.root / "ib/1Cv8Log"
        if logs in self._folders:
            folders.insert(0, logs)
        require(
            all(p in self._folders for p in folders),
            "OWNER",
            "Очистка возможна только в создавшем каталоги процессе.",
        )
        for folder in folders:
            check_path(folder)
        entries = {item for folder in folders for item in folder.iterdir() if item not in folders}
        require(
            entries == self._owned.keys() and bool(entries),
            "CLEANUP",
            "Неизвестный состав временных каталогов. Очистка остановлена.",
        )

        for path in entries:
            self.unchanged(path)
        for path in sorted(entries):
            self.check()
            self.unchanged(path)
            path.unlink()
        for folder in folders:
            self.check()
            check_path(folder).rmdir()
            del self._folders[folder]
