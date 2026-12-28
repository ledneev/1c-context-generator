"""Small command-line surface. Run IDs, never database paths, identify snapshots."""

import argparse
import json
import signal
import sys
from pathlib import Path
from typing import Any

from . import __version__, context, navigation, reports
from .context_pack import Selection
from .context_source import open_library
from .discovery import discover
from .errors import Problem
from .index import DB, build_index, open_index
from .markdown import build_markdown
from .pipeline import Request, export, reuse
from .progress import Progress, peak_working_set

_PAGES = {
    "modules": "список модулей, доступность и привязка",
    "methods": "объявления BSL и диапазоны строк",
    "mappings": "сопоставление объектов расширения с основой",
    "changes": "изменения методов по аннотациям расширения",
}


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
        description="Локальная выгрузка 1С, индексация и сборка Markdown.",
        allow_abbrev=False,
    )
    tool.add_argument("--version", action="version", version=__version__)
    group = tool.add_subparsers(dest="action", required=True)
    group.add_parser("platforms", help="показать найденные версии и пути")
    for action, description in (
        ("export", "новая выгрузка во временной ИБ"),
        ("reuse", "перепроверить снимок без запуска 1С"),
        ("index", "проверить снимок и собрать новый локальный индекс SQLite"),
        ("markdown", "собрать и проверить новый приватный выпуск Markdown"),
        ("context", "собрать один CONTEXT.md по модулю или методу"),
    ):
        sub = group.add_parser(action, help=description, allow_abbrev=False)
        sub.add_argument(
            "--cf", action=_SingleInput, required=True, type=Path, help="входной файл CF"
        )
        sub.add_argument("--cfe", action=_SingleInput, type=Path, help="дополнительный файл CFE")
        if action in ("markdown", "context"):
            sub.add_argument(
                "--index-id", action=_SingleInput, required=True, help="ID готового индекса схемы 2"
            )
            sub.add_argument(
                "--output",
                action=_SingleInput,
                type=Path,
                help="отдельный каталог для выпусков (по умолчанию output)",
            )
            if action == "context":
                sub.add_argument("--module-id", required=True, action=_SingleInput, type=int)
                sub.add_argument("--method-id", action=_SingleInput, type=int)
                sub.add_argument("--depth", type=int, default=2, help="0–10, -1 до пределов обхода")
                sub.add_argument("--tokens", type=int, default=16000, help="оценка, 1000–128000")
                sub.add_argument("--no-calls", action="store_true")
                sub.add_argument("--no-metadata", action="store_true")
                sub.add_argument("--no-changes", action="store_true")
                sub.add_argument(
                    "--question-stdin", action="store_true", help="вопрос из stdin (UTF-8)"
                )
        elif action != "index":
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
            sub.add_argument(
                "--run-id", action=_SingleInput, required=True, help="ID успешной выгрузки"
            )
    for action, description in (
        ("stats", "сводка инвентаря и покрытия"),
        ("find", "найти объекты в одном слое"),
        ("card", "прочитать карточку объекта"),
        *_PAGES.items(),
        ("module", "диагностика модуля и диапазоны правок"),
        ("method", "объявление, аннотации и связи с другими методами"),
    ):
        sub = group.add_parser(action, help=description + " (закрытый JSONL)", allow_abbrev=False)
        sub.add_argument("--work", type=Path, default=Path(".work"), help="рабочий каталог")
        sub.add_argument("--run-id", required=True, help="ID успешной выгрузки")
        sub.add_argument("--index-id", required=True, help="ID готового индекса")
        if action == "find" or action in _PAGES:
            sub.add_argument("--limit", type=int, default=50, help="число результатов от 1 до 100")
            sub.add_argument(
                "--offset", type=int, default=0, help="пропустить первые N результатов"
            )
        if action in ("find", "modules", "methods"):
            sub.add_argument(
                "--layer",
                choices=("base", "extension"),
                default="base" if action == "find" else None,
            )
        if action in ("find", "mappings"):
            sub.add_argument(
                "--kind", required=action == "find", help="вид объекта, например Catalog"
            )
        if action in ("find", "methods"):
            sub.add_argument("--name", help="полное локальное имя объекта или метода")
        if action in ("card", "modules", "methods", "changes"):
            sub.add_argument("--object-id", required=action == "card", type=int, help="ID из find")
        if action in ("module", "methods"):
            sub.add_argument(
                "--module-id", required=action == "module", type=int, help="ID из modules"
            )
        if action == "method":
            sub.add_argument("--method-id", required=True, type=int, help="ID из methods")
        if action == "modules":
            sub.add_argument("--role", help="роль модуля, например form")
            sub.add_argument("--content", choices=("text", "binary", "bom_only", "missing"))
        if action in ("mappings", "changes"):
            sub.add_argument("--status", help="точный статус из stats")
    return tool


def _report(args: argparse.Namespace, progress: Progress) -> None:
    with open_index(args.work, args.run_id, args.index_id, progress) as sql:
        if args.action == "stats":
            records = reports.stats(sql)
        elif args.action == "find":
            records = reports.find(sql, args.layer, args.kind, args.name, args.limit, args.offset)
        elif args.action == "module":
            records = navigation.module(sql, args.module_id)
        elif args.action == "method":
            records = navigation.method(sql, args.method_id)
        elif args.action in _PAGES:
            filters = {
                k: getattr(args, k, None)
                for k in (
                    "layer",
                    "kind",
                    "name",
                    "object_id",
                    "module_id",
                    "role",
                    "content",
                    "status",
                )
            }
            records = navigation.page(sql, args.action, args.limit, args.offset, **filters)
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
        if args.action in ("stats", "find", "card", "module", "method") or args.action in _PAGES:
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
        elif args.action == "context":
            question = ""
            if args.question_stdin:
                try:
                    question = sys.stdin.buffer.read(8193).decode("utf-8-sig")
                except UnicodeError as exc:
                    raise Problem("SELECTION", "Нужен вопрос в UTF-8.") from exc
            options = Selection(
                args.module_id,
                args.method_id,
                None if args.depth == -1 else args.depth,
                args.tokens,
                question,
                not args.no_calls,
                not args.no_metadata,
                not args.no_changes,
            )
            options.validate()
            library = open_library(request, args.run_id, args.index_id, progress)
            draft = context.preview(library, options, progress)
            book = context.publish(draft, args.output or Path("output"), progress)
            root = library.root
            extra = (
                f" index_id={args.index_id} release_id={book.root.name} file={context.FILE}"
                f" blocks={len(draft.packet.blocks)} estimated_tokens={draft.packet.tokens}"
                f" omitted={draft.packet.omitted_count} markdown_bytes={book.size}"
            )
        elif args.action == "markdown":
            book = build_markdown(
                request, args.run_id, args.index_id, args.output or Path("output"), progress
            )
            extra = (
                f" index_id={args.index_id} release_id={book.root.name}"
                f" pages={book.pages} markdown_bytes={book.size}"
            )
            root = request.work / args.run_id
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
