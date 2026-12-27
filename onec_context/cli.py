"""Small command-line surface. Run IDs, never database paths, identify snapshots."""

import argparse
import json
import signal
import sys
from pathlib import Path
from typing import Any

from . import __version__, reports
from .discovery import discover
from .errors import Problem
from .index import DB, build_index, open_index
from .pipeline import Request, export, reuse
from .progress import Progress, peak_working_set


class _SingleInput(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest) is not None:
            parser.error(f"Укажите {option_string} только один раз.")
        setattr(namespace, self.dest, values)


def parser() -> argparse.ArgumentParser:
    tool = argparse.ArgumentParser(
        prog="onec-context",
        description="Локальная выгрузка и индексация исходников 1С.",
        allow_abbrev=False,
    )
    tool.add_argument("--version", action="version", version=__version__)
    group = tool.add_subparsers(dest="action", required=True)
    group.add_parser("platforms", help="показать найденные версии и пути")
    for action, description in (
        ("export", "новая выгрузка во временной ИБ"),
        ("reuse", "перепроверить снимок без запуска 1С"),
        ("index", "проверить снимок и собрать новый локальный индекс SQLite"),
    ):
        sub = group.add_parser(action, help=description, allow_abbrev=False)
        sub.add_argument(
            "--cf", action=_SingleInput, required=True, type=Path, help="входной файл CF"
        )
        sub.add_argument("--cfe", action=_SingleInput, type=Path, help="дополнительный файл CFE")
        if action != "index":
            sub.add_argument("--platform", type=Path, help="полный путь к 1cv8t.exe или 1cv8.exe")
        else:
            sub.add_argument(
                "--from-index",
                action=_SingleInput,
                help="использовать проверенную опись этапа 3 этого же снимка в новом индексе",
            )
        sub.add_argument(
            "--work",
            type=Path,
            default=Path(".work"),
            help="короткий локальный рабочий каталог (по умолчанию .work)",
        )
        if action == "export":
            sub.add_argument("--timeout", type=float, help="лимит в секундах на одну команду 1С")
            sub.add_argument(
                "--clean",
                action="store_true",
                help="убрать созданные копии и временную ИБ после проверки",
            )
        else:
            sub.add_argument("--run-id", required=True, help="ID успешной выгрузки")
    for action, description in (
        ("stats", "сводка инвентаря и покрытия"),
        ("find", "найти объекты в одном слое"),
        ("card", "прочитать карточку объекта"),
    ):
        sub = group.add_parser(action, help=description + " (закрытый JSONL)", allow_abbrev=False)
        sub.add_argument("--work", type=Path, default=Path(".work"), help="рабочий каталог")
        sub.add_argument("--run-id", required=True, help="ID успешной выгрузки")
        sub.add_argument("--index-id", required=True, help="ID готового индекса")
        if action == "find":
            sub.add_argument("--layer", choices=("base", "extension"), default="base")
            sub.add_argument("--kind", required=True, help="вид объекта, например Catalog")
            sub.add_argument("--name", help="точное локальное имя")
            sub.add_argument("--limit", type=int, default=50, help="число результатов от 1 до 100")
            sub.add_argument(
                "--offset", type=int, default=0, help="пропустить первые N результатов"
            )
        elif action == "card":
            sub.add_argument("--object-id", required=True, type=int, help="числовой id из find")
    return tool


def _report(args: argparse.Namespace, progress: Progress) -> None:
    with open_index(args.work, args.run_id, args.index_id, progress) as sql:
        if args.action == "stats":
            records = reports.stats(sql)
        elif args.action == "find":
            records = reports.find(sql, args.layer, args.kind, args.name, args.limit, args.offset)
        else:
            records = reports.card(sql, args.object_id)
        for record in records:
            progress.check()
            print(json.dumps(record, ensure_ascii=True, separators=(",", ":")))


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    progress = Progress(lambda line: print(line, file=sys.stderr, flush=True))
    previous = signal.signal(signal.SIGINT, lambda *_: progress.cancel())
    try:
        if args.action in ("stats", "find", "card"):
            _report(args, progress)
            return 0
        if args.action == "platforms":
            found = discover()
            if not found:
                raise Problem("PLATFORM", "Конфигуратор не найден.")
            for platform in found:
                print(platform.version, platform.arch, platform.exe)
            return 0
        request = Request(
            args.cf,
            args.cfe,
            args.work,
            getattr(args, "platform", None),
            getattr(args, "timeout", None),
            getattr(args, "clean", False),
        )
        extra = ""
        if args.action == "export":
            root = export(request, progress)
        elif args.action == "index":
            folder = build_index(request, args.run_id, progress, from_index=args.from_index)
            root = folder.parent
            extra = f" index_id={folder.name} index_bytes={(folder / DB).stat().st_size}"
        else:
            root = reuse(request, args.run_id, progress)
        peak = peak_working_set()
        memory = f" python_peak_mib={peak / (1 << 20):.1f}" if peak is not None else ""
        print(f"OK run_id={root.name}{extra} seconds={progress.elapsed:.3f}{memory}")
        return 0
    except Problem as e:
        print(f"{progress.step} ({progress.elapsed:.1f} с) {e}", file=sys.stderr)
        return 130 if e.code == "CANCELLED" else 1
    except KeyboardInterrupt:
        return 130
    except OSError as e:
        print(
            f"{progress.step} [IO] Ошибка доступа к локальным файлам ({e.errno}).", file=sys.stderr
        )
        return 1
    finally:
        signal.signal(signal.SIGINT, previous)
