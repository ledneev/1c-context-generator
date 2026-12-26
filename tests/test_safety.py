import os
import sys
from dataclasses import replace
from subprocess import Popen
from unittest.mock import patch

from onec_context.designer import Command, invoke
from onec_context.errors import Problem
from onec_context.pipeline import export, reuse
from onec_context.progress import Progress
from onec_context.storage import Workspace, check_path
from tests.synthetic import Sandbox

# Windows venv python.exe can be a redirector. Exercise the process that does the I/O.
PYTHON = getattr(sys, "_base_executable", sys.executable)


class SafetyTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.simulate()

    def test_missing_empty_wrong_type_and_intersection(self) -> None:
        bad = self.root / "empty.cf"
        bad.touch()
        for request in (
            replace(self.request, cf=bad),
            replace(self.request, cf=self.root / "missing.cf"),
            replace(self.request, cf=self.cfe),
            replace(self.request, cfe=self.cf),
            replace(self.request, work=self.cf.parent),
            replace(self.request, work=self.cf.parent / "subdir"),
            replace(self.request, work=self.root / "can't"),
            replace(self.request, work=self.root / "x;bad"),
        ):
            with self.subTest(path=request.work.name), self.assertRaises(Problem):
                export(request)
        self.invoke.assert_not_called()

    def test_occupied_workspace_and_run_traversal(self) -> None:
        self.work.mkdir()
        other = self.work / "1Cv8.1CD"
        other.write_bytes(b"untouchable")
        with self.assertRaises(Problem):
            export(self.request)
        self.assertEqual(other.read_bytes(), b"untouchable")
        self.invoke.assert_not_called()
        for fragment in ("..", "../outside", str(self.cf.parent), "."):
            with self.assertRaises(Problem):
                reuse(self.request, fragment)

    def test_work_must_not_be_nested_in_a_database_or_a_previous_run(self) -> None:
        db = self.root / "other-db"
        db.mkdir()
        (db / "1Cv8.1CD").write_bytes(b"untouchable")
        previous = export(self.request)
        for location in (db / "new", previous / "base" / "new", self.work / "nested"):
            with self.subTest(path=location.name), self.assertRaises(Problem):
                export(replace(self.request, work=location))
            self.assertFalse(location.exists())
        self.assertEqual((db / "1Cv8.1CD").read_bytes(), b"untouchable")
        self.assertEqual(reuse(self.request, previous.name), previous)

    def test_working_paths_support_unicode_and_spaces(self) -> None:
        request = replace(self.request, work=self.root / "Работа с пробелами")
        run = export(request)
        self.assertIn("Работа с пробелами", self.calls[0].args[2])
        self.assertEqual(reuse(request, run.name), run)

    def test_replaced_copy_is_rejected_before_loading(self) -> None:
        def altered(*args):
            result = self.success(*args)
            if args[0].name == "create":
                (args[1] / "in/base.cf").write_bytes(b"not the requested file")
            return result

        self.invoke.side_effect = altered
        with self.assertRaises(Problem):
            export(self.request)
        self.invoke.assert_called_once()

    def test_extra_link_in_the_db_blocks_next_command(self) -> None:
        def linked(*args):
            result = self.success(*args)
            if args[0].name == "create":
                os.link(self.cf, args[1] / "ib/linked")
            return result

        self.invoke.side_effect = linked
        with self.assertRaises(Problem):
            export(self.request)
        self.invoke.assert_called_once()

    def test_changed_directory_identity_blocks_the_next_command(self) -> None:
        def replaced(*args):
            result = self.success(*args)
            if args[0].name == "create":
                logs = args[1] / "tmp"
                logs.rename(args[1] / "aside")
                logs.mkdir()
            return result

        self.invoke.side_effect = replaced
        with self.assertRaises(Problem):
            export(self.request)
        self.invoke.assert_called_once()

    def test_symlinks_are_never_followed(self) -> None:
        link = self.root / "alias"
        try:
            link.symlink_to(self.cf.parent, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            # Junctions also exercise the Windows reparse check on non-admin CI.
            import _winapi

            _winapi.CreateJunction(str(self.cf.parent), str(link))
            self.addCleanup(link.rmdir)
        with self.assertRaises(Problem):
            check_path(link / self.cf.name)
        with self.assertRaises(Problem):
            export(replace(self.request, work=link / "subdir"))
        self.invoke.assert_not_called()

    def test_hardlinked_file_rejected(self) -> None:
        other = self.root / "alias.cf"
        os.link(self.cf, other)
        with self.assertRaises(Problem):
            export(replace(self.request, cf=other))
        self.invoke.assert_not_called()

    def test_cleanup_refuses_foreign_file_or_tampered_owner(self) -> None:
        def foreign(*args):
            result = self.success(*args)
            (args[1] / "ib/foreign.txt").write_text("keep", encoding="utf-8")
            return result

        self.invoke.side_effect = foreign
        with self.assertRaises(Problem):
            export(replace(self.request, clean=True))
        self.assertEqual(next(self.work.glob("*/ib/foreign.txt")).read_text(), "keep")
        self.assertTrue(any(self.work.glob("*/ib/1Cv8.1CD")))
        self.assertTrue(self.cf.exists())

    def test_ownership_check_before_cleanup(self) -> None:
        ws = Workspace.create(self.work)
        db = ws.root / "ib/1Cv8.1CD"
        db.write_bytes(b"preserve")
        (ws.root / "owner.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(Problem):
            ws.clean()
        self.assertTrue(db.exists())

    def test_cleanup_of_known_service_files_created_by_the_child(self) -> None:
        def service_files(*args):
            result = self.success(*args)
            db = args[1] / "ib"
            if args[0].name == "create":
                (db / "1Cv8Log").mkdir()
                (db / "1Cv8Log/1Cv8.lgf").write_bytes(b"synthetic")
                (db / "1Cv8snc.1CD").write_bytes(b"dummy")
                (db / "1Cv8.1CD.cfl").touch()
            elif args[0].name == "load_base":
                (db / "1Cv8Log" / ("1" * 14 + ".lgp")).write_bytes(b"event")
            return result

        self.invoke.side_effect = service_files
        run = export(replace(self.request, clean=True))
        for folder in ("in", "tmp", "ib"):
            self.assertFalse((run / folder).exists())
        self.assertTrue((run / "logs/create.log").exists())
        self.assertEqual(reuse(self.request, run.name), run)

    def test_matching_name_between_commands_does_not_authorize_deletion(self) -> None:
        def insert(message: str) -> None:
            if "load_base" in message:
                db = next(self.work.glob("*/ib"))
                (db / "1Cv8snc.1CD").write_bytes(b"foreign")

        with self.assertRaises(Problem):
            export(replace(self.request, clean=True), Progress(insert))
        target = next(self.work.glob("*/ib/1Cv8snc.1CD"))
        self.assertEqual(target.read_bytes(), b"foreign")
        self.assertTrue((target.parent / "1Cv8.1CD").exists())

    def test_unknown_file_inside_database_log_survives(self) -> None:
        def nested(*args):
            result = self.success(*args)
            if args[0].name == "create":
                logs = args[1] / "ib/1Cv8Log"
                logs.mkdir()
                (logs / "private.txt").write_bytes(b"keep")
            return result

        self.invoke.side_effect = nested
        with self.assertRaisesRegex(Problem, "CLEANUP"):
            export(replace(self.request, clean=True))
        self.assertEqual(next(self.work.glob("*/ib/1Cv8Log/private.txt")).read_bytes(), b"keep")

    def test_marker_rechecked_between_steps(self) -> None:
        def tamper(*args):
            self.success(*args)
            (args[1] / "owner.json").unlink()
            return 0

        self.invoke.side_effect = tamper
        with self.assertRaises(Problem):
            export(self.request)
        self.invoke.assert_called_once()
        self.assertTrue(any(self.work.glob("*/ib/1Cv8.1CD")))


class ProcessTests(Sandbox):
    def test_subprocess_paths_environment_and_literal_arguments(self) -> None:
        root = self.root / "Отдельный путь"
        root.mkdir()
        (root / "tmp").mkdir()
        literal = "аргумент с & пробелами"
        program = (
            "import os,sys,pathlib; p=pathlib.Path.cwd(); "
            "assert os.environ['TMP']==os.environ['TEMP']==str(p/'tmp'); "
            "(p/'proof').write_text(sys.argv[1], encoding='utf-8')"
        )
        command = Command(
            "probe", [PYTHON, "-I", "-S", "-c", program, literal], root / "log", root / "result"
        )
        ambient = (os.environ.get("TEMP"), os.environ.get("TMP"))
        record: dict = {}
        with patch("onec_context.storage.free_bytes", return_value=100 << 30):
            code = invoke(command, root, Progress(), record, 10.0)
        self.assertEqual(code, 0)
        if os.name == "nt":
            self.assertGreater(record["peak_ws_bytes"], 0)
            self.assertGreater(record["written_bytes"], 0)
        self.assertEqual((root / "proof").read_text(encoding="utf-8"), literal)
        self.assertEqual(ambient, (os.environ.get("TEMP"), os.environ.get("TMP")))

    def test_disk_reserve_while_child_runs(self) -> None:
        (self.root / "tmp").mkdir()
        command = Command(
            "probe",
            [PYTHON, "-I", "-S", "-c", "import time; time.sleep(20)"],
            self.root / "log",
            self.root / "result",
        )
        record: dict = {}
        with (
            patch("onec_context.storage.free_bytes", side_effect=[100 << 30, 1]),
            self.assertRaisesRegex(Problem, "DISK"),
        ):
            invoke(command, self.root, Progress(), record, 5.0)
        self.assertIsNotNone(record["exit_code"])

    def test_timeout_and_cancel_stop_only_our_child(self) -> None:
        (self.root / "tmp").mkdir()
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                progress = Progress()
                command = Command(
                    "test",
                    [PYTHON, "-I", "-S", "-c", "import time; time.sleep(20)"],
                    self.root / "out",
                    self.root / "result",
                )
                children: list[Popen[bytes]] = []

                def start(*args, children=children, cancel=cancel, progress=progress, **kwargs):
                    child = Popen(*args, **kwargs)
                    children.append(child)
                    if cancel:
                        progress.cancel()
                    return child

                with (
                    patch("onec_context.designer.subprocess.Popen", side_effect=start),
                    self.assertRaisesRegex(Problem, "CANCELLED" if cancel else "TIMEOUT"),
                ):
                    invoke(command, self.root, progress, {}, 0.1)
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].poll())
