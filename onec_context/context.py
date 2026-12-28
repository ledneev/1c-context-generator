"""Build a local preview, then publish exactly those bytes under a fresh name."""

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from .context_pack import MAX_TOKENS, Packet, Selection, compose
from .context_source import Bodies, CheckedFile, Library
from .errors import require
from .graph import Graph
from .graph_cache import cached
from .markdown import _MARK, Release, check_output, prepare_output
from .progress import Progress
from .storage import Workspace, check_path, inputs, read_small, space, stamp

FILE = "CONTEXT.md"


@dataclass(frozen=True)
class Preview:
    packet: Packet
    library: Library
    files: tuple[CheckedFile, ...]
    bytes_read: int


def preview(library: Library, options: Selection, progress: Progress | None = None) -> Preview:
    progress = progress or Progress()
    options.validate()
    bodies = Bodies(library.root, progress)
    with library.connect(progress) as sql:
        ws = Workspace.open(library.request.work, library.run)
        with cached(ws) as cache:
            packet = compose(Graph(sql, bodies, cache), options, progress)
            for file, identity in bodies.checked.items():
                progress.check()
                require(
                    stamp(file.path(ws.root).lstat()) == identity,
                    "INTEGRITY",
                    "Модуль изменился во время обхода.",
                )
            library.guard()
    return Preview(packet, library, tuple(bodies.checked), bodies.bytes_read)


def publish(
    draft: Preview, output: Path = Path("output"), progress: Progress | None = None
) -> Release:
    progress = progress or Progress()
    progress.check()
    library = draft.library
    request = library.request
    work = check_path(request.work)
    originals = inputs(request.cf, request.cfe, work)
    dest = check_output(output, work, originals)
    space(dest.parent)
    raw = draft.packet.text.encode()
    require(draft.files and 0 < len(raw) <= MAX_TOKENS * 5 // 2, "BUDGET", "Нет готового пакета.")
    library.verify(progress)
    progress.update(step="context_verify")
    for file in draft.files:
        file.verify(library.root, progress)
    progress.update(step="context_publish")
    folder = prepare_output(check_output(dest, work, originals))
    token = "c" + secrets.token_hex(8)
    stage, final = folder / (".building-" + token), folder / token
    stage.mkdir(mode=0o700, exist_ok=False)
    identity = stamp(check_path(stage).lstat())[:2]
    with (stage / FILE).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    library.guard()
    require(
        read_small(folder / ".releases", 128, "OUTPUT") == _MARK
        and stamp(check_path(stage).lstat())[:2] == identity
        and list(stage.iterdir()) == [stage / FILE]
        and read_small(stage / FILE, len(raw), "OUTPUT") == raw
        and not os.path.lexists(final),
        "OUTPUT",
        "Проверка пакета не пройдена.",
    )
    progress.check()
    stage.rename(final)
    return Release(final, 1, len(raw))
