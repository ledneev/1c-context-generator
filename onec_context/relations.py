"""Render the two different kinds of evidence for extension changes."""

import sqlite3

from .changes import signature_differences
from .guide import CHANGE, Guide, identity, lines, status
from .pages import Pager, data, link, short, valid, values

_RELATION = """
    SELECT x.*,o.qualified_name,o.uuid,b.qualified_name AS base_name,
        r.value AS target_uuid,r.line AS target_line,t.line AS belonging_line,t.value AS belonging,
        p.line AS policy_line,p.value AS policy
    FROM mappings x JOIN objects o ON o.id=x.object_id
    LEFT JOIN objects b ON b.id=x.base_id
    LEFT JOIN properties r ON r.id=x.reference_id LEFT JOIN properties t ON t.id=x.belonging_id
    LEFT JOIN properties p ON p.id=x.policy_id
"""
_DIFFERENCE = {
    "kind": "вид объявления",
    "async": "асинхронность",
    "parameter_count": "число параметров",
    "by_value": "передача по значению",
    "default": "значение по умолчанию",
}


def _flags(row: sqlite3.Row, *names: str) -> str:
    return " · ".join(f"{name} " + ("да" if row[name] else "нет") for name in names)


def object_evidence(guide: Guide, item: sqlite3.Row, pager: Pager) -> None:
    """An owner's probable additions stay outside the base child list."""
    if not guide.paired:
        return
    oid = item["id"]
    src = pager.first
    if item["layer"] == "extension":
        row = guide.sql.execute(_RELATION + " WHERE x.object_id=?", (oid,)).fetchone()
        valid(row is not None)
        line = f"{status(row['status'])} · основание {data(row['reason'])}"
        pager.add("## Связь с основой\n\n" + line + "\n\n")
        guide.counts["mappings"] += 1
        if row["base_id"]:
            label = "Корень основы" if row["status"] == "root" else "Подтверждённое заимствование"
            dest = link(src, guide.card(row["base_id"]), label)
            pager.add(f"- {dest} · {short(row['base_name'])}\n")
        if row["belonging_line"]:
            pager.add(
                f"- Принадлежность · {short(row['belonging'])} · строка {row['belonging_line']}\n"
            )
        if row["target_line"]:
            pager.add(f"- UUID цели · {short(row['target_uuid'])} · строка {row['target_line']}\n")
        if row["policy_line"]:
            pager.add(
                f"- Сохранение соответствия по ID · {short(row['policy'])} · Configuration.xml · строка {row['policy_line']}\n"
            )
        for candidate in guide.sql.execute(
            """
            SELECT k.*,o.qualified_name FROM object_candidates k JOIN objects o ON o.id=k.base_id
            WHERE k.object_id=? ORDER BY k.base_id
        """,
            (oid,),
        ):
            label = "Проверка цели" if candidate["base_id"] == row["base_id"] else "Кандидат"
            dest = link(src, guide.card(candidate["base_id"]), label)
            checks = _flags(
                candidate,
                "by_reference",
                "by_name",
                "by_identity",
                "same_kind",
                "same_owner",
                "exact_name",
                "version_ok",
            )
            pager.add(f"- {dest} · {short(candidate['qualified_name'])} · {checks}\n")
            guide.counts["object_candidates"] += 1
        pager.add("\n")
    else:
        for row in guide.sql.execute(
            _RELATION
            + """
            WHERE x.object_id IN (
                SELECT object_id FROM mappings WHERE base_id=?
                UNION SELECT object_id FROM object_candidates WHERE base_id=?
            ) ORDER BY x.object_id
        """,
            (oid, oid),
        ):
            label = "В расширении" if row["base_id"] == oid else "Кандидат для расширения"
            dest = link(src, guide.card(row["object_id"]), label)
            pager.add(
                f"- {dest} · {short(row['qualified_name'])} · {status(row['status'])}"
                f" · {data(row['reason'])}\n"
            )
        for row in guide.sql.execute(
            """
            SELECT o.id,o.qualified_name,x.status FROM mappings p
            JOIN objects o ON o.owner_id=p.object_id JOIN mappings x ON x.object_id=o.id
            WHERE p.base_id=? AND x.status='probable_own' ORDER BY o.id
        """,
            (oid,),
        ):
            dest = link(src, guide.card(row["id"]), "Добавление расширения")
            pager.add(f"- {dest} · {short(row['qualified_name'])} · {status(row['status'])}\n")
    for change in guide.changes("object", oid, src):
        pager.add("- " + change + "\n")


def _method(guide: Guide, pager: Pager, mid: int, label: str) -> sqlite3.Row:
    row = guide.sql.execute(
        """
        SELECT d.*,m.id AS unit,m.object_id,o.qualified_name,f.path
        FROM methods d JOIN modules m ON m.file_id=d.file_id
        JOIN files f ON f.id=d.file_id LEFT JOIN objects o ON o.id=m.object_id
        WHERE d.id=?
    """,
        (mid,),
    ).fetchone()
    src = pager.first
    code = link(
        src, guide.code(row["file_id"], row["line"]), "Код " + lines(row["line"], row["end_line"])
    )
    module = link(src, guide.unit(row["unit"]), "Модуль")
    owner = (
        link(src, guide.card(row["object_id"]), "Объект")
        if row["object_id"]
        else "Владелец не установлен"
    )
    pager.add(
        f"## {label} · {short(row['name'])}\n\n{owner} · {short(row['qualified_name'])}"
        f" · {module} · {short(row['path'], 512)} · {code}\n\n"
    )
    for field in values("Заголовок", row["header"]):
        pager.add(field)
    pager.add(f"- Явный контекст · {data(row['context'])}\n")
    if row["conditions"] != "[]":
        for field in values("Условия", row["conditions"]):
            pager.add(field)
    pager.add("\n")
    return row


def _change(guide: Guide, row: sqlite3.Row) -> None:
    path = guide.change(row)
    src = link(path, "changes/index.md", "Изменения расширения")
    info = (
        f"{src} · {data(identity(path))} · {status(row['status'])} · {data(row['reason'])}"
        f"\n\nРасширение · {short(row['qualified_name'])} · {data(row['role'])}"
        f" · {short(row['path'], 512)} · строка {row['annotation_line']}"
    )
    pager = Pager(
        guide.book, path, f"Изменение · {short(row['annotation'])} · {short(row['target'])}", info
    )
    code = guide.code(row["file_id"], row["annotation_line"])
    pager.add(link(path, code, "Аннотация") + " · Применимость в 1С не проверялась.\n\n")
    source = _method(guide, pager, row["source_method_id"], "Метод расширения")
    if row["base_object_id"]:
        pager.add(link(path, guide.card(row["base_object_id"]), "Владелец в основе") + "\n\n")
    if row["base_module_id"]:
        pager.add(link(path, guide.unit(row["base_module_id"]), "Модуль основы") + "\n\n")
    found = False
    for candidate in guide.sql.execute(
        """
        SELECT * FROM method_candidates WHERE annotation_id=? ORDER BY base_method_id
    """,
        (row["annotation_id"],),
    ):
        confirmed = candidate["base_method_id"] == row["base_method_id"]
        found |= confirmed
        label = "Подтверждённая цель в основе" if confirmed else "Кандидат в основе"
        other = _method(guide, pager, candidate["base_method_id"], label)
        checks = _flags(
            candidate,
            "signature_ok",
            "context_ok",
            "names_equal",
            "export_equal",
            "conditional",
            "complete",
        )
        pager.add(f"Результаты сравнения · {checks}\n\n")
        for item in signature_differences(source, other):
            pos = f" · параметр {item['parameter']}" if "parameter" in item else ""
            pager.add(f"- Различие · {_DIFFERENCE[item['field']]} {data(item['field'])}{pos}\n")
        pager.add("\n")
        guide.counts["method_candidates"] += 1
    valid(found == (row["status"] == "matched"))
    if not found:
        pager.add("Однозначная цель не установлена. Проверьте основание и доступные объявления.\n")
    pager.finish()
    guide.counts["changes"] += 1


def extension(guide: Guide) -> None:
    if not guide.paired:
        return
    guide.progress.update(step="markdown_changes")
    name = "changes/index.md"
    objects = "changes/objects.md"
    overview = Pager(
        guide.book,
        name,
        "Изменения расширения",
        link(name, objects, "Заимствования и добавления")
        + " · "
        + link(name, "coverage.md", "Покрытие"),
    )
    overview.add(
        "Только matched означает однозначное совпадение объявлений. "
        "Выполнение кода и применимость расширения не проверялись.\n\n"
    )
    for row in guide.sql.execute(CHANGE):
        _change(guide, row)
        route = link(name, guide.change(row), "Изменение")
        overview.add(
            f"- {route} · {short(row['qualified_name'])} · {short(row['annotation'])}"
            f" · {short(row['target'])} · {status(row['status'])} · {data(row['reason'])}\n"
        )
    if not guide.counts["changes"]:
        overview.add("Аннотации изменения методов не найдены.\n")
    overview.finish()
    mapping = Pager(
        guide.book,
        objects,
        "Объекты расширения",
        link(objects, name, "Изменения методов")
        + " · Собственная принадлежность без маркера предположительна.",
    )
    for row in guide.sql.execute(_RELATION + " ORDER BY x.status,o.qualified_name,x.object_id"):
        dest = link(objects, guide.card(row["object_id"]), "Расширение")
        basis = ""
        if row["base_id"]:
            basis = " · " + link(objects, guide.card(row["base_id"]), "Основа")
        mapping.add(
            f"- {status(row['status'])} · {dest} · {short(row['qualified_name'])}{basis}"
            f" · {data(row['reason'])}\n"
        )
        guide.counts["extension_index"] += 1
    mapping.finish()
