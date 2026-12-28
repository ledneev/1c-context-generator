"""A self-contained walkthrough. No discovery, files, shell or Designer calls."""

import time
from pathlib import Path

from .discovery import Platform
from .errors import Problem
from .gui_model import Build, Form, Issue, Preview, RunChoice
from .markdown import Release
from .progress import Measures
from .storage import GIB

PLATFORM = Platform(Path(r"C:\Пример\bin\1cv8t.exe"), "8.3.27.1508", "x86")
EXAMPLE = Form(
    cf=r"C:\Пример\Входные файлы\Пример.cf",
    cfe=r"C:\Пример\Входные файлы\Расширение.cfe",
    work=r"C:\Пример\.work",
    output=r"C:\Пример\Markdown",
    platform=str(PLATFORM.exe),
)
_RUNS = (
    RunChoice(
        "r0000000001", True, "20.05.2026  10:30   ·   CF + CFE   ·   8.3.27.1508   ·   r0000000001"
    ),
    RunChoice(
        "r0000000002", False, "19.05.2026  14:15   ·   CF   ·   8.3.27.1508   ·   r0000000002"
    ),
)


def demo_preview(form: Form) -> Preview:
    runs = _RUNS if form.reuse and form.work else ()
    selected = next((r for r in runs if r.id == form.run), None)
    indexes = ("i0000000001",) if selected and selected.paired else ()
    issue = form.missing()
    if not issue:
        if form.reuse and selected is None:
            issue = Issue("run", "Выберите пример выгрузки.")
        elif selected and selected.paired != bool(form.cfe):
            issue = Issue("cfe", "Состав файлов должен совпадать с выбранной выгрузкой.")
        elif form.reuse and form.index and form.index not in indexes:
            issue = Issue("index", "Выберите индекс этой выгрузки.")
        elif not form.cf.lower().endswith(".cf"):
            issue = Issue("cf", "Нужен файл CF.")
        elif form.cfe and not form.cfe.lower().endswith(".cfe"):
            issue = Issue("cfe", "Нужен файл CFE.")
        elif form.work == form.output:
            issue = Issue("output", "Для результата нужна отдельная папка.")
    return Preview(
        issue,
        runs,
        indexes,
        None if form.reuse else PLATFORM,
        78 * GIB,
        (2 if form.reuse else 15) * GIB,
    )


def demo_build(build: Build, *, fail: bool = False) -> Release:
    steps = [
        ["copy_base", "create", "load_base", "dump_base"],
        ["index_prepare", "verify_base", "index_modules", "index_check"],
        [
            "markdown_addresses",
            "markdown_modules",
            "markdown_cards",
            "markdown_reachability",
            "markdown_publish",
        ],
    ]
    if build.form.cfe:
        steps[0].extend(("load_extension", "dump_extension"))
        steps[1].insert(3, "index_changes")
    for phase in range(build.form.first_phase, 3):
        build.begin(phase)
        for step in steps[phase]:
            build.progress.update(step=step)
            for i in range(1, 21):
                time.sleep(0.06)
                build.progress.check()
                if i % 5 == 0:
                    if step == "markdown_publish":
                        measures = Measures(64 * i, "pages", 1280)
                    elif step == "copy_base":
                        measures = Measures(i * (48 << 20), "bytes", 960 << 20)
                    elif step == "verify_base":
                        measures = Measures(92 * i, "files")
                    else:
                        measures = Measures(free=75 * GIB, peak_1c=312 << 20 if not phase else None)
                    build.progress.update(measures=measures)
            if step == "markdown_reachability" and fail:
                raise Problem("MARKDOWN", "")
        if phase == 0:
            build.run_id = _RUNS[0 if build.form.cfe else 1].id
        if phase == 1 and build.form.cfe:
            build.index_id = "i0000000001"
    return Release(Path(EXAMPLE.output) / "Пример", 1280, 18 << 20)
