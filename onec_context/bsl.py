"""Bounded, line-oriented BSL navigation. No evaluation or method bodies."""

import re
from collections.abc import Callable
from dataclasses import dataclass

MAX_LINE = 64 * 1024
MAX_HEADER = 16 * 1024
MAX_DEPTH = 64
MAX_ANNOTATIONS = 32
MAX_CONDITIONS = 4096
MAX_PARAMS = 512

_HEAD = re.compile(r"(?:(асинх|async)\s+)?(процедура|функция|procedure|function)\b", re.IGNORECASE)
_DECL = re.compile(r"(?:асинх\s+|async\s+)?\w+\s+([^\W\d]\w*)\s*$", re.IGNORECASE)
_PARAM = re.compile(r"(?:(знач|val)\s+)?([^\W\d]\w*)\s*(?:=\s*(.+))?$", re.IGNORECASE | re.DOTALL)
_END = re.compile(
    r"(?:^|;)\s*(конецпроцедуры|конецфункции|endprocedure|endfunction)\b", re.IGNORECASE
)
_EXPORT = re.compile(r"\s*(экспорт|export)\b", re.IGNORECASE)
_ANNOTATION = re.compile(r"&\s*(\w+)\s*(?:\((.*)\))?$", re.DOTALL)
_TARGET = re.compile(r'\s*"([^\W\d]\w*)"\s*$')
_DIRECTIVE = re.compile(r"#\s*(\w+)")
_VARIABLE = re.compile(r"(?:перем|var)\b", re.IGNORECASE)
_CONTEXTS = {
    "наклиенте": "client",
    "atclient": "client",
    "насервере": "server",
    "atserver": "server",
    "насерверебезконтекста": "server_no_context",
    "atservernocontext": "server_no_context",
    "наклиентенасервере": "client_server",
    "atclientatserver": "client_server",
    "наклиентенасерверебезконтекста": "client_server_no_context",
    "atclientatservernocontext": "client_server_no_context",
}
_CHANGES = {
    "перед": "before",
    "before": "before",
    "после": "after",
    "after": "after",
    "вместо": "instead",
    "instead": "instead",
    "изменениеиконтроль": "change_and_validate",
    "changeandvalidate": "change_and_validate",
}
_EDIT = {"вставка": "insert", "insert": "insert", "удаление": "delete", "delete": "delete"}
_END_EDIT = {
    "конецвставки": "insert",
    "endinsert": "insert",
    "конецудаления": "delete",
    "enddelete": "delete",
}


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    by_value: bool
    default: str | None


@dataclass(frozen=True, slots=True)
class Annotation:
    name: str
    line: int
    kind: str
    target: str | None
    conditions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Edit:
    kind: str
    line: int
    end: int | None
    method_line: int | None


@dataclass(slots=True)
class Method:
    kind: str
    name: str
    line: int
    header_end: int
    header: str
    async_: bool
    exported: bool
    params: tuple[Parameter, ...]
    context: str | None
    conditions: tuple[str, ...]
    annotations: tuple[Annotation, ...]
    partial: bool
    end: int | None = None


def _lex(text: str, quoted: bool) -> tuple[str, str, bool]:
    """Strip comments and mask quoted regions, preserving character positions."""
    if not quoted and '"' not in text:
        code = text.partition("//")[0].rstrip()
        return code, code, False
    parts: list[str] = []
    pos = 0
    while pos < len(text):
        if quoted:
            close = text.find('"', pos)
            if close == -1:
                parts.append("_" * (len(text) - pos))
                break
            parts.append("_" * (close + 1 - pos))
            pos = close + 1
            quoted = False
        else:
            start = text.find('"', pos)
            comment = text.find("//", pos, start if start >= 0 else len(text))
            if comment >= 0:
                text = text[:comment]
                parts.append(text[pos:])
                break
            if start == -1:
                parts.append(text[pos:])
                break
            # A doubled quote closes and immediately reopens a masked region.
            parts.append(text[pos:start] + "_")
            pos = start + 1
            quoted = True
    mask = "".join(parts).rstrip()
    # Whitespace inside an unfinished literal is part of the default value.
    return text[: len(mask)], mask, quoted


def _parameters(raw: str, masked: str) -> tuple[Parameter, ...] | None:
    if not masked.strip():
        return ()
    result: list[Parameter] = []
    start = depth = 0
    for pos, char in enumerate(masked + ","):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and not depth:
            part = _PARAM.fullmatch(raw[start:pos].strip())
            if not part or len(result) >= MAX_PARAMS:
                return None
            result.append(Parameter(part[2], bool(part[1]), part[3]))
            start = pos + 1
    return tuple(result)


class Scanner:
    """One current declaration. Hand completed records directly to the consumer."""

    def __init__(
        self,
        method: Callable[[Method], None],
        issue: Callable[[int, str], None],
        edit: Callable[[Edit], None],
    ) -> None:
        self.method = method
        self.issue = issue
        self.edit = edit
        self.number = 0
        self._tail = ""
        self._skip_lf = False
        self._long = False
        self._quoted = False
        self._pending = ""
        self._masked = ""
        self._start = 0
        self._tags: list[Annotation] = []
        self._invalid_tags = False
        self._conditions: list[tuple[int, str, bool]] = []
        self._overflow = 0
        self._editing: tuple[str, int, int | None] | None = None
        self._current: Method | None = None
        self._allow_export = False

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        if self._skip_lf and chunk.startswith("\n"):
            chunk = chunk[1:]
        self._skip_lf = chunk.endswith("\r")
        lines = chunk.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        last = lines.pop()
        for line in lines:
            self._consume(line)
        if len(self._tail) + len(last) > MAX_LINE:
            self._long = True
        elif not self._long:
            self._tail += last

    def _consume(self, part: str) -> None:
        self.number += 1
        if self._long or len(self._tail) + len(part) > MAX_LINE:
            self._long = False
            self._quoted = False
            self._abort_header()
            self._discard_tags()
            self._problem("line_limit")
        else:
            self._line((self._tail + part).lstrip())
        self._tail = ""

    def finish(self) -> int:
        if self._tail or self._long:
            self._consume("")
        if self._quoted:
            self._problem("open_string")
        self._abort_header()
        self._discard_tags()
        self._finish_method(None)
        self._finish_edit(None)
        for start, _, _ in self._conditions:
            self.issue(start, "open_condition")
        return self.number

    def _problem(self, code: str) -> None:
        self.issue(self.number, code)
        if self._current:
            self._current.partial = True

    def _finish_method(self, end: int | None) -> None:
        current = self._current
        if not current:
            return
        if end is None:
            current.partial = True
            self.issue(current.line, "missing_end")
        if self._editing and self._editing[2] == current.line:
            self._finish_edit(None)
        current.end = end
        self.method(current)
        self._current = None
        self._allow_export = False

    def _finish_edit(self, end: int | None) -> None:
        if self._editing:
            kind, start, owner = self._editing
            if end is None:
                self.issue(start, "open_edit")
            self.edit(Edit(kind, start, end, owner))
            self._editing = None

    def _directive(self, code: str) -> None:
        match = _DIRECTIVE.match(code)
        word = match[1].casefold() if match else ""
        if word in ("если", "if"):
            if (
                self._overflow
                or len(self._conditions) >= MAX_DEPTH
                or (sum(len(c[1]) for c in self._conditions) + len(code) > MAX_CONDITIONS)
            ):
                self._overflow += 1
                self._problem("condition_limit")
            else:
                self._conditions.append((self.number, code, False))
        elif word in ("конецесли", "endif"):
            if self._overflow:
                self._overflow -= 1
            elif self._conditions:
                self._conditions.pop()
            else:
                self._problem("unexpected_branch")
        elif word in ("иначеесли", "elsif", "elseif", "иначе", "else"):
            if self._overflow:
                return
            if not self._conditions or self._conditions[-1][2]:
                self._problem("unexpected_branch")
                return
            line, prior, _ = self._conditions.pop()
            branch = prior + "\n" + code
            if sum(len(c[1]) for c in self._conditions) + len(branch) > MAX_CONDITIONS:
                self._overflow = 1
                self._problem("condition_limit")
                return
            self._conditions.append((line, branch, word in ("иначе", "else")))
        elif word in _EDIT:
            self._finish_edit(None)
            owner = self._current.line if self._current else None
            self._editing = (_EDIT[word], self.number, owner)
        elif word in _END_EDIT:
            if self._editing and self._editing[0] == _END_EDIT[word]:
                self._finish_edit(self.number)
            else:
                self._problem("unexpected_edit")
        elif word not in ("область", "конецобласти", "region", "endregion"):
            self._problem("unknown_directive")

    def _discard_tags(self) -> None:
        if self._tags:
            self.issue(self._tags[0].line, "unattached_annotation")
        self._tags.clear()
        self._invalid_tags = False

    def _annotation(self, code: str) -> None:
        match = _ANNOTATION.fullmatch(code)
        if not match or len(self._tags) >= MAX_ANNOTATIONS:
            self.issue(self._start, "invalid_annotation" if not match else "annotation_limit")
            self._invalid_tags = True
            return
        key = match[1].casefold()
        kind = _CHANGES.get(key, "context" if key in _CONTEXTS else "unknown")
        target = None
        if key in _CHANGES:
            value = _TARGET.fullmatch(match[2] or "")
            if value:
                target = value[1]
            else:
                self.issue(self._start, "invalid_annotation")
                self._invalid_tags = True
        elif kind == "unknown" or match[2] is not None:
            self.issue(self._start, "unknown_annotation")
            self._invalid_tags = True
        conditions = tuple(c[1] for c in self._conditions)
        self._tags.append(Annotation(match[1], self._start, kind, target, conditions))

    def _abort_header(self) -> None:
        if self._pending:
            self.issue(self._start, "invalid_header")
            self._pending = self._masked = ""
            self._discard_tags()

    def _declaration(self, code: str, mask: str, left: int, right: int) -> None:
        head = _HEAD.match(code)
        name = _DECL.fullmatch(code[:left])
        if not head or not name:
            self.issue(self._start, "invalid_header")
            self._discard_tags()
            return
        params = _parameters(code[left + 1 : right], mask[left + 1 : right])
        if params is None:
            self.issue(self._start, "invalid_parameters")
        conditions = tuple(c[1] for c in self._conditions)
        contexts = [tag for tag in self._tags if tag.kind == "context"]
        kinds = {_CONTEXTS[tag.name.casefold()] for tag in contexts}
        context = next(iter(kinds)) if len(kinds) == 1 else None
        if len(kinds) > 1:
            self.issue(contexts[0].line, "multiple_contexts")
            self._invalid_tags = True
        elif len(contexts) > 1:
            self.issue(contexts[0].line, "duplicate_context")
        for tag in self._tags:
            if tag.conditions != conditions:
                self.issue(tag.line, "conditional_annotation")
                self._invalid_tags = True
                if tag.kind == "context":
                    context = None
        kind = "function" if head[2].casefold() in ("функция", "function") else "procedure"
        self._current = Method(
            kind,
            name[1],
            self._start,
            self.number,
            code[: right + 1],
            bool(head[1]),
            False,
            params or (),
            context,
            conditions,
            tuple(self._tags),
            self._invalid_tags or params is None or bool(self._overflow),
        )
        self._tags.clear()
        self._invalid_tags = False
        self._allow_export = True
        self._body(code[right + 1 :], mask[right + 1 :])

    def _header(self, code: str, mask: str) -> None:
        if not self._pending:
            self._start = self.number
        else:
            code = self._pending + "\n" + code
            mask = self._masked + "\n" + mask
        self._pending = self._masked = ""
        if len(code) > MAX_HEADER or code.count("\n") > 256:
            self.issue(self._start, "header_limit")
            self._discard_tags()
            return
        left = mask.find("(")
        tag = code.startswith("&")
        if tag and left < 0:
            self._annotation(code)
            return
        if left >= 0:
            depth = 1
            for pos in range(left + 1, len(mask)):
                if mask[pos] == "(":
                    depth += 1
                elif mask[pos] == ")":
                    depth -= 1
                    if depth == 0:
                        if tag:
                            self._annotation(code)
                        else:
                            self._declaration(code, mask, left, pos)
                        return
        self._pending, self._masked = code, mask

    def _body(self, code: str, mask: str) -> None:
        if not mask or not self._current:
            return
        if self._allow_export:
            export = _EXPORT.match(mask)
            if export:
                self._current.exported = True
                self._current.header_end = self.number
                self._current.header += " " + code[export.start(1) : export.end()]
                mask = mask[export.end() :]
            self._allow_export = False
        match = _END.search(mask)
        if match:
            function = match[1].casefold() in ("конецфункции", "endfunction")
            if function == (self._current.kind == "function"):
                self._finish_method(self.number)
            else:
                self._problem("wrong_end")
                self._finish_method(None)

    def _line(self, line: str) -> None:
        if not line or line.startswith("//"):
            return
        # A preprocessor line can interrupt a multiline string. Literal text
        # starting with a hash has a leading continuation bar instead.
        if line.startswith("#"):
            self._abort_header()
            self._directive(_lex(line, False)[0])
            return
        if self._quoted and not line.startswith("|"):
            self._problem("open_string")
            self._quoted = False
        code, mask, self._quoted = _lex(line, self._quoted)
        if not mask:
            return
        head = _HEAD.match(mask)
        end = _END.match(mask)
        if head or end or mask[0] == "&":
            self._abort_header()
        if head:
            self._finish_method(None)
            self._header(code, mask)
        elif mask.startswith("&") or self._pending:
            self._header(code, mask)
        else:
            if self._tags:
                if _VARIABLE.match(mask) and all(t.kind == "context" for t in self._tags):
                    self._tags.clear()
                self._discard_tags()
            if end and not self._current:
                self._problem("unexpected_end")
            else:
                self._body(code, mask)
