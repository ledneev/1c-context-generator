"""Locate installed Designer executables without executing a launcher."""

import ctypes
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .errors import Problem, require
from .storage import check_path, regular

NAMES = ("1cv8t.exe", "1cv8.exe")
VERSION = re.compile(r"8\.\d+\.\d+\.\d+")


@dataclass(frozen=True)
class Platform:
    exe: Path
    version: str
    arch: str

    def description(self) -> dict[str, str]:
        return {"name": self.exe.name.lower(), "version": self.version, "arch": self.arch}


def _version(path: Path) -> str:
    dll = ctypes.windll.version
    length = dll.GetFileVersionInfoSizeW(str(path), None)
    if not 0 < length <= 4 << 20:
        raise ValueError
    data = ctypes.create_string_buffer(length)
    ptr = ctypes.POINTER(ctypes.c_uint32)()
    size = ctypes.c_uint32()
    if not dll.GetFileVersionInfoW(str(path), 0, length, data):
        raise ValueError
    if not dll.VerQueryValueW(data, "\\", ctypes.byref(ptr), ctypes.byref(size)):
        raise ValueError
    if size.value < 16 or ptr[0] != 0xFEEF04BD:
        raise ValueError
    return f"{ptr[2] >> 16}.{ptr[2] & 65535}.{ptr[3] >> 16}.{ptr[3] & 65535}"


def inspect_executable(path: Path) -> Platform:
    require(os.name == "nt", "WINDOWS", "Для запуска 1С требуется Windows.")
    require(
        path.is_absolute() and path.name.lower() in NAMES,
        "PLATFORM",
        "Укажите полный путь к установленному 1cv8t.exe или 1cv8.exe.",
    )
    try:
        path = check_path(path)
        if not regular(path.lstat()):
            raise ValueError
        with path.open("rb") as f:
            if f.read(2) != b"MZ":
                raise ValueError
            f.seek(60)
            f.seek(int.from_bytes(f.read(4), "little"))
            if f.read(4) != b"PE\0\0":
                raise ValueError
            arch = {0x14C: "x86", 0x8664: "x64"}[int.from_bytes(f.read(2), "little")]
        version = _version(path)
        if not VERSION.fullmatch(version):
            raise ValueError
        return Platform(path, version, arch)
    except (OSError, KeyError, ValueError, Problem) as e:
        raise Problem("PLATFORM", "Не удалось проверить файл, версию или разрядность 1С.") from e


def _registry_locations() -> Iterator[Path]:
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view) as root:
                    for i in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as sub:
                                title = winreg.QueryValueEx(sub, "DisplayName")[0]
                                if re.match(r"^1[CС]:", str(title), re.IGNORECASE):
                                    location = winreg.QueryValueEx(sub, "InstallLocation")[0]
                                    if isinstance(location, str) and location:
                                        yield Path(location)
                        except OSError:
                            continue
            except OSError:
                continue


def _locations() -> Iterator[Path]:
    yield from _registry_locations()
    for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        if var in os.environ:
            for folder in ("1cv8", "1cv8t"):
                yield Path(os.environ[var]) / folder
    if "ProgramData" in os.environ:
        for folder in ("1CEStart", "1CEStartt"):
            cfg = Path(os.environ["ProgramData"]) / "1C" / folder / "1cestart.cfg"
            try:
                check_path(cfg)
                with cfg.open("rb") as f:
                    data = f.read(65536)
                for line in data.decode("utf-8-sig", errors="replace").splitlines():
                    key, _, value = line.partition("=")
                    if key.strip().lower() == "installedlocation" and value.strip():
                        yield Path(value.strip().strip('"'))
            except (OSError, Problem):
                continue


def discover() -> list[Platform]:
    if os.name != "nt":
        return []
    found: dict[Path, Platform] = {}
    for location in dict.fromkeys(_locations()):
        if not location.is_absolute():
            continue
        try:
            root = check_path(location)
            versions = (
                [root]
                if VERSION.fullmatch(root.name)
                else [p for p in root.iterdir() if VERSION.fullmatch(p.name)]
            )
            for directory in versions:
                for name in NAMES:
                    try:
                        platform = inspect_executable(directory / "bin" / name)
                        found[platform.exe] = platform
                    except Problem:
                        continue
        except (Problem, OSError):
            continue
    return sorted(found.values(), key=lambda p: tuple(map(int, p.version.split("."))), reverse=True)


def select_platform(explicit: Path | None) -> Platform:
    if explicit is not None:
        return inspect_executable(explicit)
    require(os.name == "nt", "WINDOWS", "Для запуска 1С требуется Windows.")
    candidates = discover()
    require(candidates, "PLATFORM", "1С не найдена. Укажите --platform.")
    require(
        len(candidates) == 1,
        "PLATFORM",
        "Найдено несколько установок. Выберите --platform из списка platforms.",
    )
    return candidates[0]
