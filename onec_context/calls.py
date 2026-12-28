"""Conservative lexical hints for a selected BSL range. Nothing is evaluated."""

import re
from dataclasses import dataclass

from .bsl import _lex

MANAGERS = {
    key: kind
    for kind, names in (
        ("Catalog", ("справочники", "catalogs")),
        ("Document", ("документы", "documents")),
        ("InformationRegister", ("регистрысведений", "informationregisters")),
        ("AccumulationRegister", ("регистрынакопления", "accumulationregisters")),
        ("AccountingRegister", ("регистрыбухгалтерии", "accountingregisters")),
        ("CalculationRegister", ("регистрырасчета", "calculationregisters")),
        ("ChartOfAccounts", ("планысчетов", "chartsofaccounts")),
        ("ChartOfCharacteristicTypes", ("планывидовхарактеристик", "chartsofcharacteristictypes")),
        ("ChartOfCalculationTypes", ("планывидоврасчета", "chartsofcalculationtypes")),
        ("ExchangePlan", ("планыобмена", "exchangeplans")),
        ("Constant", ("константы", "constants")),
        ("Enum", ("перечисления", "enums")),
        ("Report", ("отчеты", "reports")),
        ("DataProcessor", ("обработки", "dataprocessors")),
        ("BusinessProcess", ("бизнеспроцессы", "businessprocesses")),
        ("Task", ("задачи", "tasks")),
    )
    for key in names
}
_TOKEN = re.compile(r"[^\W\d]\w*|\d+|[^\s]")
_METHOD = re.compile(
    r"\s*(?:(?:асинх|async)\s+)?(?:процедура|функция|procedure|function)\b", re.IGNORECASE
)
_ASSIGN = re.compile(
    r"(?:^|;)\s*(?:(?:для(?:\s+каждого)?|for(?:\s+each)?)\s+)?([^\W\d]\w*)(?:\s*=|\s+(?:из|in)\b)",
    re.IGNORECASE,
)
_VAR = re.compile(r"\s*(?:перем|var)\s+([^;]+)", re.IGNORECASE)
_SKIP_NEXT = {"процедура", "функция", "procedure", "function", "новый", "new"}
_SKIP = {
    "если",
    "иначеесли",
    "пока",
    "возврат",
    "не",
    "и",
    "или",
    "тогда",
    "цикл",
    "if",
    "elsif",
    "while",
    "return",
    "not",
    "and",
    "or",
    "then",
    "do",
    "new",
    "новый",
}
_DYNAMIC = {"вычислить", "выполнить", "eval", "execute", "продолжитьвызов", "proceedwithcall"}
MAX_REFS = 512


@dataclass(frozen=True, slots=True)
class Reference:
    path: str
    line: int
    kind: str


@dataclass(frozen=True)
class References:
    items: tuple[Reference, ...]
    truncated: bool = False


def scan(text: str, first: int) -> References:
    """Keep the first site per spelling. A dotted suffix never becomes a local call."""
    refs: dict[tuple[str, str], Reference] = {}
    quoted = dotted = indirect = skip = False
    previous = ""
    names: list[str] = []
    shadowed: set[str] = set()
    start = first

    def add(kind: str) -> None:
        path = ".".join(names)
        refs.setdefault((kind, path.casefold()), Reference(path, start, kind))

    for number, line in enumerate(text.split("\n"), first):
        _, mask, quoted = _lex(line, quoted)
        if _METHOD.match(mask):
            shadowed.clear()
        if declarations := _VAR.match(mask):
            shadowed.update(
                item.split()[0].casefold() for item in declarations[1].split(",") if item.strip()
            )
        shadowed.update(m[1].casefold() for m in _ASSIGN.finditer(mask))
        if mask.lstrip().startswith(("#", "&", "~")):
            names.clear()
            previous = ""
            dotted = False
            continue
        for match in _TOKEN.finditer(mask):
            token = match[0]
            if token == ".":
                indirect = indirect or not names or dotted
                dotted = True
            elif token[0].isalpha() or token[0] == "_":
                if not dotted:
                    names.clear()
                    indirect = False
                    skip = previous in _SKIP_NEXT
                if not names:
                    start = number
                if len(names) < 3 and len(token) <= 256:
                    names.append(token)
                else:
                    indirect = True
                if (
                    not skip
                    and not indirect
                    and len(names) == 2
                    and names[0].casefold() in MANAGERS
                    and names[0].casefold() not in shadowed
                ):
                    add("object")
                dotted = False
            else:
                if token == "(" and names and not dotted and not skip:
                    key = names[0].casefold()
                    if len(names) > 1 or key not in _SKIP:
                        dynamic = (
                            indirect
                            or (len(names) == 1 and key in _DYNAMIC)
                            or (len(names) > 1 and key in shadowed)
                        )
                        add("dynamic" if dynamic else "call")
                names.clear()
                skip = dotted = indirect = False
            if len(refs) >= MAX_REFS:
                return References(tuple(refs.values()), True)
            previous = token.casefold()
    return References(tuple(refs.values()))
