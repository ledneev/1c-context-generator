"""Event readers for the observed hierarchical XML layout. No filesystem access."""

import json
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from .errors import require
from .integrity import DI, MD

CORE = "http://v8.1c.ru/8.1/data/core|"
READABLE = "http://v8.1c.ru/8.3/xcf/readable|"
NIL = "http://www.w3.org/2001/XMLSchema-instance|nil"
MAX_TEXT = 65536
MAX_NODES = 2048
MAX_LABEL = 1024
QUALIFIERS = {
    "StringQualifiers": {"Length", "AllowedLength"},
    "NumberQualifiers": {"Digits", "FractionDigits", "AllowedSign"},
    "DateQualifiers": {"DateFractions"},
}
LOCALIZED = {
    "Synonym",
    "ToolTip",
    "Format",
    "EditFormat",
    "Explanation",
    "ObjectPresentation",
    "ListPresentation",
    "ExtendedListPresentation",
    "ExtendedObjectPresentation",
    "ExtendedPresentation",
}
REFERENCE_ITEMS = {
    "Owners": READABLE + "Item",
    "BasedOn": READABLE + "Item",
    "RegisterRecords": READABLE + "Item",
    "InputByString": READABLE + "Field",
    "DataLockFields": READABLE + "Field",
}
FORM_REFERENCES = {
    "DefaultObjectForm",
    "DefaultListForm",
    "DefaultChoiceForm",
    "ChoiceForm",
    "DefaultFolderForm",
    "DefaultFolderChoiceForm",
    "AuxiliaryObjectForm",
    "AuxiliaryListForm",
    "AuxiliaryChoiceForm",
    "DefaultReportVariantForm",
    "DefaultReportSettingsForm",
    "DefaultReportForm",
}
SUPPORTED = {
    "Configuration",
    "Catalog",
    "Document",
    "CommonModule",
    "Form",
    "CommonForm",
    "Attribute",
    "TabularSection",
}


class Facts(Protocol):
    """The consumer assigns stable integer keys in traversal order."""

    def version(
        self, parent: int | None, name: str, raw_id: str, revision: str | None, line: int
    ) -> int: ...

    def describe(self, parent: int | None, kind: str, uid: str, line: int) -> int: ...

    def property(
        self, owner: int, name: str, line: int, state: str, value: str | None, attrs: dict[str, str]
    ) -> None: ...

    def link(self, owner: int, relation: str, name: str, target: str, line: int) -> None: ...

    def issue(self, reason: str, tag: str, line: int, owner: int | None = None) -> None: ...


def valid(condition: object) -> None:
    require(condition, "METADATA", "Некорректная структура описания или индекса версий.")


def label(data: str) -> str:
    valid(0 < len(data) <= MAX_LABEL)
    return data


def packed(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Versions:
    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.parents: list[int] = []
        self.inside = False
        self.skip = 0

    def start(self, tag: str, attrs: dict[str, str], line: int) -> None:
        if self.skip:
            self.skip += 1
        elif not self.inside and tag == DI + "ConfigVersions":
            self.inside = True
        elif self.inside and tag == DI + "Metadata":
            name = label(attrs.get("name", ""))
            uid = label(attrs.get("id", ""))
            revision = attrs.get("configVersion")
            if revision is not None:
                label(revision)
            parent = self.parents[-1] if self.parents else None
            self.parents.append(self.facts.version(parent, name, uid, revision, line))
        else:
            self.facts.issue("unknown_node", label(tag), line)
            self.skip = 1

    def text(self, data: str) -> None:
        pass

    def end(self, tag: str) -> None:
        if self.skip:
            self.skip -= 1
        elif self.parents:
            self.parents.pop()
        else:
            self.inside = False


@dataclass
class _Value:
    """Hold only one bounded property or declaration, never an object subtree."""

    name: str
    line: int
    attrs: dict[str, str]
    declaration: bool
    depth: int = 0
    size: int = 0
    nodes: int = 0
    omitted: str = ""
    chunks: list[str] = field(default_factory=list)
    children: list[dict] = field(default_factory=list)
    stack: list[dict] = field(default_factory=list)

    def text(self, data: str) -> None:
        if self.omitted:
            return
        self.size += len(data)
        if self.size > MAX_TEXT:
            self.omitted = "value_limit"
        else:
            self.chunks.append(data)

    def _supported(self, tag: str) -> bool:
        if self.name == "Type":
            if not tag.startswith(CORE):
                return False
            local = tag[len(CORE) :]
            if self.depth == 1:
                return local in ("Type", "TypeSet") or local in QUALIFIERS
            return self.depth == 2 and local in QUALIFIERS.get(self.stack[0]["name"], set())
        if self.name in LOCALIZED:
            return (self.depth == 1 and tag == CORE + "item") or (
                self.depth == 2 and tag in (CORE + "lang", CORE + "content")
            )
        if self.name == "UsePurposes":
            return self.depth == 1 and tag == CORE + "Value"
        return self.depth == 1 and tag == REFERENCE_ITEMS.get(self.name)

    def start(self, tag: str, attrs: dict[str, str], line: int) -> None:
        self.depth += 1
        if self.omitted:
            return
        self.nodes += 1
        self.size += sum(len(k) + len(v) for k, v in attrs.items())
        if self.nodes > MAX_NODES or self.depth > 16 or self.size > MAX_TEXT:
            self.omitted = "value_limit"
            return
        if self.declaration or not self._supported(tag) or "".join(self.chunks).strip():
            self.omitted = "complex_property"
            return
        self.chunks.clear()
        node: dict = {"name": label(tag.partition("|")[2]), "line": line}
        if attrs:
            node["attributes"] = attrs
        target = self.stack[-1].setdefault("children", []) if self.stack else self.children
        target.append(node)
        self.stack.append(node)

    def end_child(self) -> None:
        self.depth -= 1
        if self.omitted:
            return
        node = self.stack.pop()
        text = "".join(self.chunks)
        self.chunks.clear()
        if "children" not in node:
            node["value"] = text
        elif text.strip():
            self.omitted = "complex_property"

    def emit(self, facts: Facts, owner: int) -> None:
        text = "".join(self.chunks)
        name, line = self.name, self.line
        if self.declaration:
            if self.omitted or not text.strip():
                facts.issue(self.omitted or "empty_declaration", name, line, owner)
            else:
                facts.link(owner, "child", name, label(text.strip()), line)
            return
        if self.children and text.strip() and not self.omitted:
            self.omitted = "complex_property"
        value: str | None
        if self.omitted:
            state = "omitted" if self.omitted == "value_limit" else "unsupported"
            facts.issue(self.omitted, name, line, owner)
            value = None
        elif self.attrs.get(NIL) in ("true", "1"):
            valid(not text.strip() and not self.children)
            state, value = "nil", None
        elif self.children:
            state, value = "structured", packed(self.children)
            for child in self.children:
                target = child.get("value", "").strip()
                if not target:
                    continue
                if name == "Type" and child["name"] in ("Type", "TypeSet"):
                    facts.link(owner, "type", child["name"], target, child["line"])
                elif name in REFERENCE_ITEMS:
                    facts.link(owner, "property", name, target, child["line"])
        else:
            state, value = ("value" if text else "empty"), text
            if name == "ExtendedConfigurationObject" and text.strip():
                facts.link(owner, "external", name, text.strip(), line)
            elif name in FORM_REFERENCES and text.strip():
                facts.link(owner, "property", name, text.strip(), line)
        facts.property(owner, name, line, state, value, self.attrs)


class Description:
    """Only direct MD children of the expected container may define facts."""

    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.context = ["root"]
        self.owners: list[int] = []
        self.value: _Value | None = None
        self.skip = 0
        self.seen = False

    def start(self, tag: str, attrs: dict[str, str], line: int) -> None:
        if self.skip:
            self.skip += 1
            return
        if self.value is not None:
            self.value.start(tag, attrs, line)
            return
        context = self.context[-1]
        parent = self.owners[-1] if self.owners else None
        if not tag.startswith(MD):
            self.facts.issue("foreign_node", label(tag), line, parent)
            self.skip = 1
            return
        name = label(tag[len(MD) :])
        if context == "root" or (context == "children" and "uuid" in attrs):
            if context == "root":
                valid(not self.seen)
                self.seen = True
            uid = attrs.get("uuid", "")
            valid(len(uid) == 36 and str(UUID(uid)) == uid.lower())
            owner = self.facts.describe(parent, name, uid, line)
            self.owners.append(owner)
            self.context.append("object")
            if name not in SUPPORTED:
                self.facts.issue("other_kind", name, line, owner)
        elif context == "object" and name in ("Properties", "ChildObjects"):
            self.context.append("properties" if name == "Properties" else "children")
        elif context in ("properties", "children"):
            valid(sum(len(k) + len(v) for k, v in attrs.items()) <= MAX_TEXT)
            self.value = _Value(name, line, attrs, context == "children")
        else:
            reason = "internal_info" if name == "InternalInfo" else "unknown_node"
            self.facts.issue(reason, name, line, parent)
            self.skip = 1

    def text(self, data: str) -> None:
        if self.value is not None:
            self.value.text(data)

    def end(self, tag: str) -> None:
        if self.skip:
            self.skip -= 1
        elif self.value is not None:
            if self.value.depth:
                self.value.end_child()
            else:
                self.value.emit(self.facts, self.owners[-1])
                self.value = None
        elif self.context.pop() == "object":
            self.owners.pop()
