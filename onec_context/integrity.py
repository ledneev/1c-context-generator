"""Streaming structural checks at the acquisition boundary, without a metadata model."""

import codecs
import hashlib
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol
from uuid import UUID
from xml.parsers import expat

from .errors import Problem, require
from .progress import Measures, Progress
from .storage import check_path, plain, regular, stamp

XML_VERSION = "2.20"
MD = "http://v8.1c.ru/8.3/MDClasses|"
DI = "http://v8.1c.ru/8.3/xcf/dumpinfo|"
CONFIG = "Configuration.xml"
INDEX = "ConfigDumpInfo.xml"
BLOCK = 65536
MAX_ITEMS = 100_000
MAX_PENDING_XML = 2 << 20


class XmlEvents(Protocol):
    """Events inside a selected root. Tags use the expanded URI|local form."""

    def start(self, tag: str, attrs: dict[str, str], line: int) -> None: ...

    def text(self, data: str) -> None: ...

    def end(self, tag: str) -> None: ...


class TreeSink(Protocol):
    """Provisional records only. Commit after both trees and inputs have passed."""

    def xml(self, path: str, root: str, attrs: dict[str, str], line: int) -> XmlEvents | None: ...

    def bsl(self, data: str) -> None: ...

    def file(self, path: str, size: int, digest: bytes) -> None: ...


def valid(condition: object) -> None:
    require(condition, "INTEGRITY", "Выгрузка неполна, повреждена или имеет неизвестный формат.")


def _uuid(value: str) -> str:
    valid(len(value) == 36 and str(UUID(value)) == value.lower())
    return value.lower()


def _add(table: dict[str, str], key: str, value: str = "") -> None:
    valid(0 < len(key) <= 256 and key not in table and len(table) < MAX_ITEMS)
    table[key] = value


class _Evidence:
    """Only direct membership and identifiers are retained, never XML bodies."""

    def __init__(self) -> None:
        self.config_id = ""
        self.name = ""
        self.extension = False
        self.declared: dict[str, str] = {}
        self.indexed: dict[str, str] = {}
        self.descriptions: dict[str, str] = {}
        self.modules: dict[str, str] = {}
        self.module_files: set[str] = set()

    def index_row(self, attrs: dict[str, str]) -> None:
        name = attrs.get("name", "")
        valid(name and attrs.get("id") and attrs.get("configVersion"))
        if name.count(".") == 1:
            _add(self.indexed, name, _uuid(attrs["id"]))
        elif name.startswith("CommonModule.") and name.endswith(".Module") and name.count(".") == 2:
            _add(self.modules, name.split(".")[1])

    def verify(self, layer: str) -> None:
        valid(self.name and self.config_id and self.extension == (layer == "extension"))
        valid(self.indexed.pop("Configuration." + self.name, None) == self.config_id)
        valid(self.declared and self.declared.keys() == self.indexed.keys())
        valid(self.indexed == self.descriptions)
        valid(self.modules.keys() <= self.module_files)


def _xml(path: str, evidence: _Evidence, sink: TreeSink | None = None) -> expat.XMLParserType:
    parser = expat.ParserCreate(namespace_separator="|")
    depth = 0
    stack: list[str] = []
    text = ""
    is_description = False
    top = path.count("/") == 1
    control = path in (CONFIG, INDEX)
    events: XmlEvents | None = None

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal depth, text, is_description, events
        depth += 1
        valid(depth <= 256)
        if control:
            stack.append(tag)
        if depth == 1:
            if control:
                valid(attrs.get("version") == XML_VERSION)
            if path == CONFIG:
                valid(tag == MD + "MetaDataObject")
            elif path == INDEX:
                valid(tag == DI + "ConfigDumpInfo" and attrs.get("format") == "Hierarchical")
            elif top and tag == MD + "MetaDataObject":
                valid(attrs.get("version") == XML_VERSION)
                is_description = True
            if sink is not None:
                events = sink.xml(path, tag, attrs, parser.CurrentLineNumber)
                if events is not None and path != CONFIG:
                    parser.CharacterDataHandler = events.text
        elif path == CONFIG:
            if depth == 2:
                valid(tag == MD + "Configuration" and not evidence.config_id)
                evidence.config_id = _uuid(attrs.get("uuid", ""))
            if depth == 4:
                text = ""
        elif path == INDEX:
            if depth == 3 and stack[1] == DI + "ConfigVersions":
                valid(tag == DI + "Metadata")
                evidence.index_row(attrs)
        elif depth == 2 and is_description:
            valid(tag.startswith(MD))
            key = tag[len(MD) :] + "." + path.split("/")[-1][:-4]
            _add(evidence.descriptions, key, _uuid(attrs.get("uuid", "")))
        if depth > 1 and events is not None:
            events.start(tag, attrs, parser.CurrentLineNumber)

    def chars(data: str) -> None:
        nonlocal text
        if depth == 4 and (
            stack[2] == MD + "ChildObjects"
            or stack[3] in (MD + "Name", MD + "ConfigurationExtensionPurpose")
        ):
            valid(len(text) + len(data) <= 256)
            text += data
        if events is not None:
            events.text(data)

    def end(tag: str) -> None:
        nonlocal depth
        if depth == 4 and path == CONFIG:
            if stack[2] == MD + "Properties":
                if tag == MD + "Name":
                    valid(not evidence.name)
                    evidence.name = text.strip()
                elif tag == MD + "ConfigurationExtensionPurpose":
                    valid(text.strip() and not evidence.extension)
                    evidence.extension = True
            elif stack[2] == MD + "ChildObjects":
                valid(tag.startswith(MD) and text.strip())
                _add(evidence.declared, tag[len(MD) :] + "." + text.strip())
        if depth > 1 and events is not None:
            events.end(tag)
        if control:
            stack.pop()
        depth -= 1

    def forbidden(*args: object) -> int:
        raise Problem("XML", "DTD и внешние сущности запрещены.")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    if path == CONFIG:
        parser.CharacterDataHandler = chars
    return parser


def _walk(root: Path, progress: Progress, prefix: str = "") -> Iterator[tuple[str, os.stat_result]]:
    valid(prefix.count("/") < 80)
    with os.scandir(root / prefix) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        progress.check()
        name = prefix + entry.name
        info = os.lstat(entry.path)
        valid(plain(info))
        yield name, info
        if stat.S_ISDIR(info.st_mode):
            yield from _walk(root, progress, name + "/")


def _read(
    root: Path,
    name: str,
    info: os.stat_result,
    evidence: _Evidence,
    progress: Progress,
    sink: TreeSink | None,
) -> bytes:
    valid(regular(info) and info.st_size > 0)
    path = root / name
    parts = name.split("/")
    if (
        len(parts) == 4
        and parts[0] == "CommonModules"
        and parts[2] == "Ext"
        and parts[3] in ("Module.bsl", "Module.bin")
    ):
        valid(len(evidence.module_files) < MAX_ITEMS)
        evidence.module_files.add(parts[1])
    parser = _xml(name, evidence, sink) if path.suffix.lower() == ".xml" else None
    decoder = codecs.getincrementaldecoder("utf-8-sig")() if path.suffix.lower() == ".bsl" else None
    digest = hashlib.sha256()
    total = 0
    parsed = 0
    with path.open("rb") as stream:
        while data := stream.read(BLOCK):
            progress.check()
            digest.update(data)
            total += len(data)
            if parser:
                parser.Parse(data, False)
                # Expat can buffer an unfinished attribute or comment across reads.
                # During deferred reparsing the reported offset can briefly be -1.
                parsed = max(parsed, parser.CurrentByteIndex)
                require(
                    total - parsed <= MAX_PENDING_XML,
                    "XML_LIMIT",
                    "Превышен лимит незавершённой конструкции XML.",
                )
            if decoder:
                chunk = decoder.decode(data, False)
                if sink is not None:
                    sink.bsl(chunk)
    if parser:
        parser.Parse(b"", True)
    if decoder:
        tail = decoder.decode(b"", True)
        # Some utf-8-sig decoders still buffer a one- or two-byte BOM prefix
        # after the final call. Only a complete BOM is an empty BSL body.
        require(not decoder.getstate()[0], "BSL_ENCODING", "Оборвана метка UTF-8 в BSL.")
        if sink is not None and tail:
            sink.bsl(tail)
    valid(total == info.st_size and stamp(path.lstat()) == stamp(info))
    return digest.digest()


def inspect_tree(root: Path, layer: str, progress: Progress, sink: TreeSink | None = None) -> dict:
    """Digest ordered, framed relative paths, types, lengths and file digests."""
    valid(layer in ("base", "extension"))
    check_path(root)
    evidence = _Evidence()
    digest = hashlib.sha256()
    files = dirs = total = xml = bsl = 0
    try:
        for name, info in _walk(root, progress):
            encoded = name.encode("utf-8")
            digest.update(len(encoded).to_bytes(4, "big") + encoded)
            if stat.S_ISDIR(info.st_mode):
                digest.update(b"D")
                dirs += 1
                continue
            content = _read(root, name, info, evidence, progress, sink)
            if sink is not None:
                sink.file(name, info.st_size, content)
            digest.update(b"F" + info.st_size.to_bytes(8, "big") + content)
            files += 1
            total += info.st_size
            xml += int(name.lower().endswith(".xml"))
            bsl += int(name.lower().endswith(".bsl"))
            progress.update(f"{files} файлов, {total >> 20} МиБ", measures=Measures(files, "files"))
        evidence.verify(layer)
    except UnicodeDecodeError as e:
        raise Problem("BSL_ENCODING", "Не удалось декодировать модуль BSL как UTF-8.") from e
    except (OSError, ValueError, LookupError, expat.ExpatError) as e:
        raise Problem("INTEGRITY", "Не удалось проверить XML, кодировку или файлы слоя.") from e
    return {
        "files": files,
        "directories": dirs,
        "xml": xml,
        "bsl": bsl,
        "bytes": total,
        "sha256": digest.hexdigest(),
        "xml_version": XML_VERSION,
    }
