"""The only boundary that launches 1C. No shell, current database or user mode."""

import os
import re
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .discovery import Platform
from .errors import Problem, require
from .progress import Measures, Progress, io_bytes, peak_working_set
from .storage import Workspace, check_path, read_small, regular, space


@dataclass(frozen=True)
class Command:
    name: str
    args: list[str]
    log: Path
    result: Path


def commands(root: Path, platform: Platform, paired: bool) -> Iterator[Command]:
    db = root / "ib"
    designer = [
        "DESIGNER",
        "/F",
        str(db),
        "/DisableStartupDialogs",
        "/DisableStartupMessages",
        "/DisableBackgroundIndexBuild",
    ]

    def build(name: str, params: list[str]) -> Command:
        log = root / "logs" / f"{name}.log"
        result = root / "logs" / f"{name}.result"
        args = [str(platform.exe), *params, "/Out", str(log), "/DumpResult", str(result)]
        return Command(name, args, log, result)

    yield build("create", ["CREATEINFOBASE", f"File='{db}';", "/DisableStartupDialogs"])
    for layer in ("base", "extension") if paired else ("base",):
        filename = "base.cf" if layer == "base" else "extension.cfe"
        extra = [] if layer == "base" else ["-Extension", "Layer" + root.name]
        yield build(
            f"load_{layer}",
            [
                *designer,
                "/LoadCfg",
                str(root / "in" / filename),
                *extra,
            ],
        )
        yield build(
            f"dump_{layer}",
            [
                *designer,
                "/DumpConfigToFiles",
                str(root / layer),
                "-Format",
                "Hierarchical",
                *extra,
            ],
        )


def invoke(
    command: Command, root: Path, progress: Progress, record: dict, timeout: float | None
) -> int:
    progress.check()
    env = os.environ.copy()
    env["TMP"] = env["TEMP"] = str(root / "tmp")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    started = time.monotonic()
    record["min_free_bytes"] = space(root)
    try:
        child = subprocess.Popen(
            command.args,
            cwd=root,
            env=env,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    except OSError as e:
        raise Problem("PROCESS", "Не удалось запустить процесс.") from e
    try:
        next_sample = started
        while child.poll() is None:
            progress.check()
            now = time.monotonic()
            if timeout is not None and now - started >= timeout:
                raise Problem("TIMEOUT", "Истёк заданный лимит времени команды.")
            if now >= next_sample:
                remaining = space(root)
                record["min_free_bytes"] = min(remaining, record["min_free_bytes"])
                handle = getattr(child, "_handle", None)
                peak = peak_working_set(handle)
                record["peak_ws_bytes"] = peak
                detail = f"свободно {remaining / (1 << 30):.1f} ГиБ"
                if peak:
                    detail += f", пик 1С {peak >> 20} МиБ"
                transfers = io_bytes(handle)
                if transfers:
                    record["read_bytes"], record["written_bytes"] = transfers
                    detail += f", чтение/запись {transfers[0] >> 20}/{transfers[1] >> 20} МиБ"
                progress.update(detail, measures=Measures(free=remaining, peak_1c=peak))
                next_sample = now + 1
            try:
                child.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                continue
        return child.returncode
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        handle = getattr(child, "_handle", None)
        transfers = io_bytes(handle)
        if transfers:
            record["read_bytes"], record["written_bytes"] = transfers
        peak = peak_working_set(handle)
        record["peak_ws_bytes"] = max(peak or 0, record.get("peak_ws_bytes") or 0) or None
        record["exit_code"] = child.returncode


LOG_ERROR = re.compile(
    r"(?im)^\s*(?:ошибка|критическая ошибка|недостаточно памяти|"
    r"error|fatal error|out of memory)\b"
)


def check_log(path: Path) -> int:
    try:
        check_path(path)
        info = path.lstat()
        if not regular(info) or not info.st_size:
            raise ValueError
        with path.open(encoding="utf-8-sig") as f:
            tail = ""
            while block := f.read(32768):
                text = tail + block
                if LOG_ERROR.search(text) or "\0" in text:
                    raise ValueError
                tail = text[-128:]
        return info.st_size
    except (OSError, ValueError, Problem) as e:
        raise Problem("LOG", "Журнал 1С отсутствует, повреждён или сообщает об ошибке.") from e


def execute(
    command: Command, ws: Workspace, progress: Progress, record: dict, timeout: float | None
) -> None:
    before = ws.before_command()
    root = ws.root
    for name in ("in", "tmp", "logs", "ib"):
        require(check_path(root / name).is_dir(), "PATH", "Неверный рабочий каталог.")
    for path in (command.log, command.result):
        check_path(path, new=True)
        require(not path.exists(), "STALE", "Файл журнала или результата уже существует.")
    db = root / "ib" / "1Cv8.1CD"
    if command.name == "create":
        require(not any(db.parent.iterdir()), "DATABASE", "Каталог базы занят.")
    else:
        require(regular(check_path(db).lstat()), "DATABASE", "Нет временной базы.")
    if "/DumpConfigToFiles" in command.args:
        target = check_path(Path(command.args[command.args.index("/DumpConfigToFiles") + 1]))
        require(not any(target.iterdir()), "STALE", "Каталог выгрузки занят.")
    if "/LoadCfg" in command.args:
        copy = Path(command.args[command.args.index("/LoadCfg") + 1])
        ws.unchanged(copy)

    record["log"] = command.log.relative_to(root).as_posix()
    code = invoke(command, root, progress, record, timeout)
    record["exit_code"] = code
    progress.check()
    ws.check()
    output_error: Problem | None = None
    try:
        value = read_small(command.result, 64, "DUMP_RESULT").decode("utf-8-sig").strip()
        require(re.fullmatch(r"-?\d{1,9}", value), "DUMP_RESULT", "Некорректный DumpResult.")
        record["dump_result"] = int(value)
        require(record["dump_result"] == 0, "DUMP_RESULT", "1С вернула ошибку в DumpResult.")
    except (ValueError, Problem):
        output_error = Problem("DUMP_RESULT", "Отсутствует успешный результат /DumpResult.")
    try:
        record["log_bytes"] = check_log(command.log)
    except Problem as e:
        record["log_error"] = True
        output_error = output_error or e
    require(code == 0, "PROCESS", f"1С завершилась с кодом {code}. Проверьте локальный журнал.")
    if output_error:
        raise output_error
    require(
        db.exists() and regular(db.lstat()) and db.stat().st_size,
        "DATABASE",
        "Нет непустого файла временной базы.",
    )
    ws.remember(db)
    ws.record_auxiliary(before)
    record["db_bytes"] = db.stat().st_size
