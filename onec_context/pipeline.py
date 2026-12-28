"""Acquisition coordinator. Reuse reads only local inputs and verified snapshots."""

import math
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .designer import commands, execute
from .discovery import select_platform
from .errors import Problem, require
from .integrity import TreeSink, inspect_tree
from .manifest import Run, verified_manifest
from .progress import Progress
from .storage import GIB, Workspace, check_path, fingerprint, inputs, space


@dataclass(frozen=True)
class Request:
    cf: Path
    cfe: Path | None = None
    work: Path = Path(".work")
    platform: Path | None = None
    timeout: float | None = None
    clean: bool = False


def check_length(work: Path) -> None:
    if os.name == "nt":
        candidate = str(work / "r0000000000" / "extension")
        require(
            len(candidate.encode("utf-16-le")) // 2 <= 58,
            "PATH",
            "Выберите более короткий --work для иерархической выгрузки.",
        )


def _same_content(a: dict, b: dict) -> bool:
    return a["sha256"] == b.get("sha256") and a["bytes"] == b.get("bytes")


def export_budget(originals: dict[str, Path]) -> int:
    return 3 * GIB + 12 * sum(path.stat().st_size for path in originals.values())


def export(
    request: Request,
    progress: Progress | None = None,
    *,
    created: Callable[[Path], None] | None = None,
) -> Path:
    progress = progress or Progress()
    progress.update(step="preflight")
    require(
        request.timeout is None or (math.isfinite(request.timeout) and request.timeout > 0),
        "TIMEOUT",
        "Укажите положительный лимит в секундах.",
    )
    work = check_path(request.work, new=True)
    check_length(work)
    originals = inputs(request.cf, request.cfe, work)
    # Capacity planning heuristic, never an assumed upper bound.
    initial = space(work.parent, export_budget(originals))
    platform = select_platform(request.platform)
    require(
        not platform.exe.is_relative_to(work),
        "PATH",
        "Исполняемый файл должен находиться вне рабочего каталога.",
    )
    ws = Workspace.create(work)
    run = Run(ws, platform, progress, initial)
    root = ws.root
    paired = request.cfe is not None
    copies = {"base": root / "in/base.cf", "extension": root / "in/extension.cfe"}
    try:
        if created is not None:
            created(root)
        progress.update(f"{platform.version} {platform.arch}, {root.name}", step="workspace")
        if paired:
            ws.create_folder("extension")
        for layer, path in originals.items():
            with run.step("copy_" + layer):
                dest = copies[layer]
                original = fingerprint(path, progress, dest)
                require(
                    _same_content(fingerprint(dest, progress), original),
                    "COPY",
                    "Контрольная сумма копии не совпала.",
                )
                ws.remember(dest)
                run.data["inputs"][layer] = original

        for command in commands(root, platform, paired):
            with run.step(command.name) as record:
                execute(command, ws, progress, record, request.timeout)
            if command.name.startswith("dump_"):
                layer = command.name.removeprefix("dump_")
                with run.step("verify_" + layer):
                    run.data["layers"][layer] = inspect_tree(root / layer, layer, progress)

        with run.step("check_inputs"):
            for layer, path in originals.items():
                reference = run.data["inputs"][layer]
                require(
                    fingerprint(path, progress) == reference,
                    "INPUT_CHANGED",
                    "Входной файл изменился во время выгрузки.",
                )
                require(
                    _same_content(fingerprint(copies[layer], progress), reference),
                    "COPY",
                    "Обнаружено изменение рабочей копии.",
                )
        if request.clean:
            with run.step("cleanup"):
                ws.clean()
        run.complete()
    except BaseException as e:
        run.fail(e)
        raise
    return root


@dataclass
class Snapshot:
    workspace: Workspace
    manifest: dict
    progress: Progress
    checked: bool = False

    def inspect(self, consumer: Callable[[str], TreeSink] | None = None) -> None:
        self.checked = False
        for layer in ("base", "extension"):
            if layer not in self.manifest["layers"]:
                continue
            self.progress.update(step="verify_" + layer)
            sink = consumer(layer) if consumer else None
            actual = inspect_tree(self.workspace.root / layer, layer, self.progress, sink)
            require(
                actual == self.manifest["layers"][layer],
                "INTEGRITY",
                "Содержимое выгрузки изменено.",
            )
        self.checked = True


@contextmanager
def open_snapshot(request: Request, run_id: str, progress: Progress) -> Iterator[Snapshot]:
    """Only a successful context exit confirms the entire snapshot and both inputs."""
    progress.update(step="manifest")
    ws = Workspace.open(request.work, run_id)
    originals = inputs(request.cf, request.cfe, ws.root.parent)
    data = verified_manifest(ws, request.cfe is not None)
    if request.platform is not None:
        expected = select_platform(request.platform)
        require(
            data["platform"] == expected.description(),
            "PLATFORM",
            "Версия или тип платформы отличается от сохранённой.",
        )
    measured = {}
    for layer, path in originals.items():
        progress.update(step="check_" + layer)
        measured[layer] = fingerprint(path, progress)
        require(
            _same_content(measured[layer], data["inputs"][layer]),
            "INPUT_CHANGED",
            "Набор входов изменён. Выполните новую выгрузку.",
        )
    snapshot = Snapshot(ws, data, progress)
    yield snapshot
    require(snapshot.checked, "INTEGRITY", "Проверка снимка не завершена.")
    progress.update(step="check_inputs")
    for layer, path in originals.items():
        require(
            fingerprint(path, progress) == measured[layer],
            "INPUT_CHANGED",
            "Входной файл изменился во время проверки.",
        )
    progress.check()
    if data != verified_manifest(ws, request.cfe is not None):
        raise Problem("MANIFEST", "Манифест изменился.")


def reuse(request: Request, run_id: str, progress: Progress | None = None) -> Path:
    with open_snapshot(request, run_id, progress or Progress()) as snapshot:
        snapshot.inspect()
    return snapshot.workspace.root
