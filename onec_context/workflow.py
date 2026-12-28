"""Coordinate the three existing stages without a shell, CLI output or window imports."""

import ctypes
import os
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import index, markdown, pipeline, storage
from .context_source import Library, open_library
from .errors import Problem, require
from .gui_model import Build, Form, Issue, Preview, RunChoice, safe_error, size_text
from .manifest import verified_manifest
from .storage import GIB, RUN_ID, Workspace, check_path, check_work, input_file, regular


def _names(root: Path, pattern: re.Pattern[str]) -> Iterator[str]:
    with os.scandir(root) as items:
        for entry in items:
            if pattern.fullmatch(entry.name):
                yield entry.name


def _runs(work: Path) -> tuple[RunChoice, ...]:
    choices = []
    for name in _names(work, RUN_ID):
        try:
            manifest = verified_manifest(Workspace.open(work, name), None)
            paired = "extension" in manifest["layers"]
            version = manifest["platform"]["version"]
            started = datetime.fromisoformat(str(manifest.get("started"))).astimezone()
            label = "CF + CFE" if paired else "CF"
            caption = f"{started:%d.%m.%Y  %H:%M}   ·   {label}   ·   {version}   ·   {name}"
            choices.append((started, name, RunChoice(name, paired, caption)))
        except (Problem, OSError, ValueError, OverflowError):
            # Incomplete and foreign directories must never become selectable.
            continue
    return tuple(choice for _, _, choice in sorted(choices, reverse=True))


def _indexes(ws: Workspace, paired: bool) -> tuple[str, ...]:
    ids = []
    for name in _names(ws.root, index.INDEX_ID):
        try:
            if index.index_candidate(ws, name, paired):
                ids.append(name)
        except (Problem, OSError, ValueError):
            continue
    return tuple(sorted(ids))


def _path(text: str) -> Path:
    path = Path(text)
    require(path.is_absolute(), "PATH", "Укажите полный локальный путь.")
    return path


def preview(form: Form) -> Preview:
    """Validate a selection without creating a workspace, reading trees or launching 1C."""
    result = Preview()
    field = "work"
    missing = form.missing()
    if not form.work:
        return Preview(missing)
    try:
        work = check_work(_path(form.work), create=False, preview=not form.reuse)
        free = storage.free_bytes(work.parent)
        result = replace(result, free=free)
        if form.reuse:
            field = "run"
            runs = _runs(work)
            result = replace(result, runs=runs)
            if not runs:
                return replace(
                    result,
                    issue=Issue(
                        "work", "В этой рабочей папке нет завершённых выгрузок.", "MANIFEST"
                    ),
                )
            if not form.run:
                return replace(result, issue=missing)
            selected = next((r for r in runs if r.id == form.run), None)
            if not selected:
                return replace(
                    result, issue=Issue("run", "Выгрузка недоступна. Выберите другую.", "MANIFEST")
                )
            ws = Workspace.open(work, form.run)
            manifest = verified_manifest(ws, selected.paired)
            field = "index"
            options = _indexes(ws, selected.paired)
            result = replace(result, indexes=options)
            if form.index and form.index not in options:
                return replace(result, issue=safe_error(Problem("INDEX", ""), "index"))
            if not form.index:
                result = replace(result, needed=index.index_budget(manifest))
            if selected.paired != bool(form.cfe):
                reason = (
                    "Для этой выгрузки требуется CFE."
                    if selected.paired
                    else "Уберите CFE. Эта выгрузка содержит только CF."
                )
                return replace(result, issue=Issue("cfe", reason, "INPUT"))
        else:
            pipeline.check_length(work)
            if form.platform:
                field = "platform"
                platform = pipeline.select_platform(_path(form.platform))
                require(not platform.exe.is_relative_to(work), "PATH", "Проверьте путь к 1С.")
                result = replace(result, platform=platform)

        if not form.cf:
            return replace(result, issue=missing)
        field = "cf"
        originals = {"base": input_file(_path(form.cf), ".cf", work)}
        if form.cfe:
            field = "cfe"
            originals["extension"] = input_file(_path(form.cfe), ".cfe", work)
        if not form.reuse:
            result = replace(result, needed=pipeline.export_budget(originals))
        if free < (result.needed or GIB):
            return replace(
                result,
                issue=Issue(
                    "work",
                    "Недостаточно места в рабочей папке. Нужно от "
                    + size_text(result.needed or GIB)
                    + ".",
                    "DISK",
                ),
            )
        if form.output:
            field = "output"
            out = markdown.check_output(_path(form.output), work, originals)
            out_free = storage.free_bytes(out.parent)
            if work.parent.stat().st_dev != out.parent.stat().st_dev:
                result = replace(result, output_free=out_free)
            require(out_free >= GIB, "DISK", "На диске результата недостаточно места.")
        return replace(result, issue=missing)
    except (OSError, ValueError, Problem) as exc:
        issue = safe_error(exc, field)
        if isinstance(exc, Problem) and exc.code == "PATH":
            # These messages are from the fixed path guards above, never a child log.
            issue = Issue(
                field,
                exc.message.replace("--work", "путь рабочей папки").replace(
                    "--output", "путь результата"
                ),
                "PATH",
            )
        elif form.reuse and field == "work" and issue.code == "WORKSPACE":
            issue = Issue(
                "work", "Выберите рабочую папку программы с сохранёнными выгрузками.", "WORKSPACE"
            )
        elif isinstance(exc, Problem) and exc.code == "INPUT":
            issue = Issue(field, exc.message, "INPUT")
        return replace(result, issue=issue)


def _prepare(task: Build) -> pipeline.Request:
    """Only explicit new-export mode is allowed to create a database."""
    form = task.form
    task.begin(form.first_phase)
    task.progress.update(step="preflight")
    issue = preview(form).issue
    if issue is not None:
        raise Problem(issue.code, issue.text)
    request = pipeline.Request(
        _path(form.cf), _path(form.cfe) if form.cfe else None, _path(form.work)
    )
    task.progress.check()
    if not form.reuse:

        def created(root: Path) -> None:
            task.logs = root / "logs"

        acquired = pipeline.export(
            replace(request, platform=_path(form.platform)), task.progress, created=created
        )
        task.run_id = acquired.name
        task.logs = None
    if not task.index_id:
        if not form.reuse:
            task.begin(1)
        built = index.build_index(request, task.run_id, task.progress)
        task.index_id = built.name
    if form.first_phase < 2:
        task.begin(2)
    return request


def for_context(task: Build) -> Library:
    return open_library(_prepare(task), task.run_id, task.index_id, task.progress)


def execute(task: Build) -> markdown.Release:
    request = _prepare(task)
    return markdown.build_markdown(
        request, task.run_id, task.index_id, _path(task.form.output), task.progress
    )


def release_file(release: markdown.Release, name: str) -> Path:
    """Only show a fixed entry in a published local release, without a file association."""
    require(name in ("index.md", "coverage.md", "CONTEXT.md"), "OUTPUT", "Недопустимый файл.")
    root = check_path(release.root)
    prefix = "c" if name == "CONTEXT.md" else "p"
    require(re.fullmatch(prefix + r"[0-9a-f]{16}", root.name), "OUTPUT", "Нужен готовый выпуск.")
    require(
        storage.read_small(root.parent / ".releases", 128, "OUTPUT") == markdown._MARK,
        "OUTPUT",
        "Неизвестный каталог выпуска.",
    )
    file = check_path(root / name)
    require(regular(file.lstat()), "OUTPUT", "Нужен локальный файл.")
    return file


def reveal(release: markdown.Release, name: str) -> None:
    file = release_file(release, name)
    require(os.name == "nt", "WINDOWS", "Нужна Windows.")
    # Pass a Windows item identifier, not a command line or an application's URL.
    shell = ctypes.windll.shell32
    item = ctypes.c_void_p()
    status = shell.SHParseDisplayName(str(file), None, ctypes.byref(item), 0, None)
    if status < 0 or not item.value:
        raise OSError("SHParseDisplayName")
    try:
        if shell.SHOpenFolderAndSelectItems(item, 0, None, 0) < 0:
            raise OSError("SHOpenFolderAndSelectItems")
    finally:
        ctypes.windll.ole32.CoTaskMemFree(item)
