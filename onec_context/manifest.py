"""Private run state. Only a final, sealed manifest is eligible for reuse."""

import hashlib
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from . import __version__
from .discovery import NAMES, VERSION, Platform
from .errors import Problem, require
from .integrity import XML_VERSION
from .progress import Progress, peak_working_set
from .storage import Workspace, free_bytes, parse_json, read_small, save_json, space

SCHEMA = 1
# These writers produce the same acquisition schema, file digest and verification evidence.
COMPATIBLE_WRITERS = ("0.2.0", "0.3.0", "0.4.0", "0.5.0", "0.6.0", "0.7.0")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _status(error: BaseException) -> str:
    if isinstance(error, KeyboardInterrupt) or (
        isinstance(error, Problem) and error.code == "CANCELLED"
    ):
        return "cancelled"
    return "failed"


class Run:
    def __init__(self, ws: Workspace, platform: Platform, progress: Progress, initial: int):
        self.ws = ws
        self.progress = progress
        self.data: dict = {
            "schema": SCHEMA,
            "tool_version": __version__,
            "owner": ws.owner,
            "platform": platform.description(),
            "executable": str(platform.exe),
            "status": "running",
            "started": utc_now(),
            "initial_free_bytes": initial,
            "min_free_bytes": initial,
            "inputs": {},
            "layers": {},
            "steps": [],
        }

    def save(self) -> bytes:
        self.ws.check()
        self.data["seconds"] = self.progress.elapsed
        self.data["python_peak_ws_bytes"] = peak_working_set()
        return save_json(self.ws.root / "run.json", self.data)

    @contextmanager
    def step(self, name: str) -> Iterator[dict]:
        self.progress.update(step=name)
        start = time.monotonic()
        record: dict = {"name": name, "status": "running"}
        self.data["steps"].append(record)
        self.save()
        try:
            record["free_before"] = space(self.ws.root)
            yield record
            self.progress.check()
            record["free_after"] = space(self.ws.root)
            record["status"] = "verified"
        except BaseException as e:
            record["status"] = _status(e)
            raise
        finally:
            record["seconds"] = round(time.monotonic() - start, 3)
            for key in ("free_before", "min_free_bytes", "free_after"):
                if key in record:
                    self.data["min_free_bytes"] = min(self.data["min_free_bytes"], record[key])
        self.save()

    def fail(self, error: BaseException) -> None:
        self.data.update(
            status=_status(error),
            finished=utc_now(),
            error=error.code if isinstance(error, Problem) else "INTERRUPTED",
        )
        try:
            self.save()
        except (Problem, OSError):
            # A missing marker or full disk is never a reason to redirect a write.
            pass

    def complete(self) -> None:
        self.ws.check()
        self.progress.check()
        self.data.update(
            status="complete", finished=utc_now(), final_free_bytes=free_bytes(self.ws.root)
        )
        digest = hashlib.sha256(self.save()).hexdigest()
        self.progress.check()
        with (self.ws.root / "complete.sha256").open("xb") as f:
            f.write(digest.encode("ascii"))


def verified_manifest(ws: Workspace, paired: bool | None) -> dict:
    ws.check()
    file = ws.root / "run.json"
    original = read_small(file, 256 * 1024, "MANIFEST")
    expected = read_small(ws.root / "complete.sha256", 64, "MANIFEST")
    require(
        expected == hashlib.sha256(original).hexdigest().encode("ascii"),
        "MANIFEST",
        "Контрольная сумма манифеста не совпала.",
    )
    data = parse_json(original)
    if paired is None:
        # Listing a snapshot does not yet have any user-selected input files.
        paired = isinstance(data.get("inputs"), dict) and "extension" in data["inputs"]
    layers = {"base", "extension"} if paired else {"base"}

    def validate(condition: object) -> None:
        require(condition, "MANIFEST", "Неполный или несовместимый манифест.")

    validate(
        data.get("status") == "complete"
        and data.get("schema") == SCHEMA
        and data.get("tool_version") in COMPATIBLE_WRITERS
        and data.get("owner") == ws.owner
    )
    platform = data.get("platform")
    validate(
        isinstance(platform, dict)
        and platform.get("name") in NAMES
        and platform.get("arch") in ("x86", "x64")
        and VERSION.fullmatch(str(platform.get("version", "")))
    )
    for group in ("inputs", "layers"):
        table = data.get(group)
        validate(
            isinstance(table, dict)
            and set(table) == layers
            and all(isinstance(row, dict) for row in table.values())
        )
    for layer in layers:
        tree = data["layers"][layer]
        source = data["inputs"][layer]
        validate(tree.get("xml_version") == XML_VERSION)
        for row in (tree, source):
            validate(
                type(row.get("bytes")) is int
                and row["bytes"] > 0
                and isinstance(row.get("sha256"), str)
                and len(row["sha256"]) == 64
            )
        validate(
            all(
                type(tree.get(k)) is int and tree[k] >= 0
                for k in ("files", "directories", "xml", "bsl")
            )
        )
    steps = data.get("steps", [])
    validate(isinstance(steps, list) and all(isinstance(r, dict) for r in steps))
    sequence = ["copy_base"]
    if paired:
        sequence.append("copy_extension")
    sequence += ["create", "load_base", "dump_base", "verify_base"]
    if paired:
        sequence += ["load_extension", "dump_extension", "verify_extension"]
    sequence.append("check_inputs")
    validate([r.get("name") for r in steps] in (sequence, [*sequence, "cleanup"]))
    for record in steps:
        validate(record.get("status") == "verified")
        if record["name"].startswith(("create", "load_", "dump_")):
            validate(
                record.get("exit_code") == 0
                and record.get("dump_result") == 0
                and record.get("log_bytes")
                and record.get("db_bytes")
            )
    return data
