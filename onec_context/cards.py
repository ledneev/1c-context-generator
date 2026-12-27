"""Layer-specific object cards and alphabetic, kind and module directories."""

import sqlite3
from collections.abc import Iterator

from .guide import LAYERS, MODULE, Guide, identity
from .pages import Pager, data, key, link, short, values
from .relations import object_evidence

_STATES = {
    "value": "значение",
    "empty": "пусто",
    "nil": "nil",
    "structured": "структура",
    "omitted": "превышен лимит",
    "unsupported": "не разобрано",
}


def _kind(kind: str) -> str:
    return f"by-kind/k{key(kind)}.md"


def _properties(guide: Guide, pager: Pager, oid: int) -> None:
    for i, prop in enumerate(
        guide.sql.execute("SELECT * FROM properties WHERE object_id=? ORDER BY id", (oid,))
    ):
        if not i:
            pager.add("\n## Свойства XML\n\n")
        label = f"{data(prop['name'])} · строка {prop['line']} · {_STATES[prop['state']]}"
        if prop["value"]:
            for field in values(label, prop["value"]):
                pager.add(field)
        else:
            pager.add(f"- {label}\n")
        if prop["attributes"]:
            for field in values(
                f"Атрибуты {data(prop['name'])} · строка {prop['line']}", prop["attributes"]
            ):
                pager.add(field)
        guide.counts["properties"] += 1


def _links(guide: Guide, pager: Pager, oid: int) -> None:
    src = pager.first
    for i, row in enumerate(
        guide.sql.execute("SELECT * FROM links WHERE object_id=? ORDER BY id", (oid,))
    ):
        if not i:
            pager.add("\n## Объявления и ссылки в XML\n\n")
        label = f"{data(row['relation'])} · {data(row['name'])} · строка {row['line']}"
        if row["relation"] == "property":
            match = guide.db.execute(
                "SELECT target FROM references_xml WHERE link_id=?", (row["id"],)
            ).fetchone()
            if match:
                label += " · " + link(src, guide.card(match[0]), "Совпадение полного имени")
                guide.counts["forward_xml"] += 1
        for field in values(label, row["target"]):
            pager.add(field)
        guide.counts["links"] += 1
    for i, match in enumerate(
        guide.db.execute(
            "SELECT link_id,source FROM references_xml WHERE target=? ORDER BY link_id", (oid,)
        )
    ):
        if not i:
            pager.add("\n## Упоминания полного имени в свойствах\n\n")
        row = guide.sql.execute(
            """
            SELECT o.qualified_name,l.name,l.line FROM links l JOIN objects o ON o.id=l.object_id
            WHERE l.id=?
        """,
            (match["link_id"],),
        ).fetchone()
        dest = link(src, guide.card(match["source"]), "Источник")
        pager.add(
            f"- {dest} · {short(row['qualified_name'])} · {data(row['name'])} · строка {row['line']}\n"
        )
        guide.counts["reverse_xml"] += 1


def _card(guide: Guide, item: sqlite3.Row) -> None:
    oid, kind = item["id"], item["kind"]
    addr = guide.db.execute("SELECT path,duplicate FROM cards WHERE id=?", (oid,)).fetchone()
    src = addr["path"]
    title = f"{short(kind)} · {short(item['name'])}"
    context = (
        f"{LAYERS[item['layer']]} · {short(item['qualified_name'], 512)} · разбор {data(item['coverage'])}"
        f"\n\nИсточник {short(item['path'], 512)} · строка {item['line']} · ключ {data(identity(src))}"
        "\n\n"
        + link(src, _kind(kind), "По виду")
        + " · "
        + link(src, "by-name/index.md", "По имени")
    )
    if item["owner_id"]:
        context += (
            " · "
            + link(src, guide.card(item["owner_id"]), "Владелец")
            + " "
            + short(item["owner_name"])
        )
    elif kind != "Configuration":
        context += " · владелец не установлен"
    pager = Pager(guide.book, src, title, context)
    pager.add(f"Собственный UUID {data(item['uuid'])}\n\n")
    if addr["duplicate"]:
        pager.add("UUID повторяется в слое. Ключ зависит также от расположения записи.\n\n")
    for label, field in (("Полное имя", "qualified_name"), ("Путь", "path"), ("Вид", "kind")):
        if item[field] and len(item[field]) > 512:
            for chunk in values(label, item[field]):
                pager.add(chunk)
    object_evidence(guide, item, pager)
    for i, row in enumerate(
        guide.sql.execute(
            "SELECT id,role,content,binding FROM modules WHERE object_id=? ORDER BY id", (oid,)
        )
    ):
        if not i:
            pager.add("\n## Модули\n\n")
        route = link(src, guide.unit(row["id"]), "Модуль")
        pager.add(
            f"- {route} · {data(row['role'])} · {data(row['content'])} · {data(row['binding'])}\n"
        )
    for i, row in enumerate(
        guide.sql.execute(
            "SELECT id,name,kind,line FROM objects WHERE owner_id=? ORDER BY id", (oid,)
        )
    ):
        if not i:
            pager.add("\n## Состав в этом слое\n\n")
        route = link(src, guide.card(row["id"]), "Карточка")
        pager.add(
            f"- {route} · {short(row['kind'])} · {data(row['name'])} · строка {row['line']}\n"
        )
        guide.counts["children"] += 1
    _properties(guide, pager, oid)
    _links(guide, pager, oid)
    for i, problem in enumerate(
        guide.sql.execute(
            "SELECT reason,tag,line FROM issues WHERE object_id=? ORDER BY id", (oid,)
        )
    ):
        if not i:
            pager.add("\n## Ограничения разбора\n\n")
        pager.add(
            f"- {data(problem['reason'])} · {data(problem['tag'])} · строка {problem['line']}\n"
        )
        guide.counts["issues"] += 1
    pager.finish()
    guide.counts["objects"] += 1


def cards(guide: Guide) -> None:
    guide.progress.update(step="markdown_cards")
    for item in guide.sql.execute("""
        SELECT o.*,f.path,p.qualified_name AS owner_name FROM objects o
        JOIN files f ON f.id=o.file_id LEFT JOIN objects p ON p.id=o.owner_id ORDER BY o.id
    """):
        _card(guide, item)


def _directory(
    guide: Guide,
    path: str,
    title: str,
    rows: Iterator[tuple[str, str]],
    *,
    up: str = "index.md",
) -> None:
    """Every leaf advertises its first and last names in a compact directory."""
    index = Pager(
        guide.book, path, title, link(path, up, "К разделам") + " · Порядок без учёта регистра."
    )

    def register(leaf: str, first: str, last: str) -> None:
        route = link(path, leaf, "Открыть")
        index.add(f"- {route} · {short(first, 128)} … {short(last, 128)}\n")

    leaf = path[:-3] + "-list.md"
    entries = Pager(guide.book, leaf, title, link(leaf, path, "Диапазоны имён"), on_page=register)
    for name, line in rows:
        entries.add(line, name or "—")
    if entries.start:
        entries.finish()
    else:
        index.add("Записей нет.\n")
    index.finish()


def _names(guide: Guide, path: str, kind: str | None = None) -> Iterator[tuple[str, str]]:
    query = "SELECT * FROM cards"
    args: tuple = ()
    if kind is not None:
        query += " WHERE kind=?"
        args = (kind,)
    for row in guide.db.execute(query + " ORDER BY sort_name,id", args):
        item = guide.sql.execute(
            "SELECT name,qualified_name FROM objects WHERE id=?", (row["id"],)
        ).fetchone()
        route = link(path, row["path"], LAYERS[row["layer"]])
        name = item["name"] or ""
        line = f"- {data(item['name'])} · {route} · {short(item['qualified_name'] or row['kind'], 512)}\n"
        guide.counts["by_name" if kind is None else "by_kind"] += 1
        yield name, line


def _modules(guide: Guide, path: str) -> Iterator[tuple[str, str]]:
    for item in guide.db.execute("SELECT * FROM units ORDER BY sort_name,id"):
        row = guide.sql.execute(MODULE + " WHERE m.id=?", (item["id"],)).fetchone()
        name = row["qualified_name"] or row["version_name"] or row["path"]
        route = link(path, item["path"], LAYERS[row["layer"]])
        line = f"- {short(name, 512)} · {route} · {data(row['role'])} · {data(row['content'])} · {data(row['binding'])}\n"
        guide.counts["by_module"] += 1
        yield name, line


def directories(guide: Guide) -> None:
    guide.progress.update(step="markdown_directories")
    names = "by-name/index.md"
    _directory(guide, names, "Объекты по имени", _names(guide, names))
    kinds = "by-kind/index.md"
    index = Pager(guide.book, kinds, "Объекты по виду")
    for kind, n in guide.db.execute("SELECT kind,count(*) FROM cards GROUP BY kind ORDER BY kind"):
        path = _kind(kind)
        index.add(f"- {link(kinds, path, 'Открыть')} · {data(kind)} · {n}\n")
        _directory(guide, path, "Вид · " + data(kind), _names(guide, path, kind), up=kinds)
    index.finish()
    units = "modules/index.md"
    _directory(guide, units, "Модули по владельцу", _modules(guide, units))
