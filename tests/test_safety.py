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
    def test_timeout_and_cancel_stop_only_our_child(self) -> None:
        (self.root / "tmp").mkdir()
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                progress = Progress()
                command = Command(
                    "test",
                    [sys.executable, "-c", "import time; time.sleep(20)"],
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
