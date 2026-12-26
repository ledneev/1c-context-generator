import hashlib
import json
from dataclasses import replace
from unittest.mock import patch

from onec_context.errors import Problem
from onec_context.pipeline import export, reuse
from onec_context.progress import Progress
from tests.synthetic import MODULE, Sandbox


class PipelineTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.simulate()

    def test_scoped_commands_and_originals(self) -> None:
        inputs = [self.cf, self.cfe]
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in inputs]
        run = export(self.request)
        commands = [c.args for c in self.calls]
        self.assertEqual(len(commands), 5)
        self.assertEqual(commands[0][1:3], ["CREATEINFOBASE", f"File='{run / 'ib'}';"])
        self.assertEqual(commands[0][3], "/DisableStartupDialogs")
        for args in commands:
            self.assertEqual(args[0], str(self.platform.exe))
            self.assertTrue(all(str(p) not in args for p in inputs))
            self.assertFalse(
                set(args)
                & {
                    "ENTERPRISE",
                    "/UpdateDBCfg",
                    "/UseTemplate",
                    "-Archive",
                    "/AddToList",
                }
            )
            self.assertEqual(args[-4::2], ["/Out", "/DumpResult"])
        for args in commands[1:]:
            self.assertEqual(
                args[1:7],
                [
                    "DESIGNER",
                    "/F",
                    str(run / "ib"),
                    "/DisableStartupDialogs",
                    "/DisableStartupMessages",
                    "/DisableBackgroundIndexBuild",
                ],
            )
        self.assertEqual(commands[1][7:-4], ["/LoadCfg", str(run / "in/base.cf")])
        self.assertEqual(
            commands[2][7:-4],
            [
                "/DumpConfigToFiles",
                str(run / "base"),
                "-Format",
                "Hierarchical",
            ],
        )
        alias = commands[3][-5]
        self.assertRegex(alias, r"^[A-Za-z][A-Za-z0-9_]*$")
        self.assertEqual(
            commands[3][7:-4],
            [
                "/LoadCfg",
                str(run / "in/extension.cfe"),
                "-Extension",
                alias,
            ],
        )
        self.assertEqual(
            commands[4][7:-4],
            [
                "/DumpConfigToFiles",
                str(run / "extension"),
                "-Format",
                "Hierarchical",
                "-Extension",
                alias,
            ],
        )
        self.assertEqual(len({c.log for c in self.calls}), 5)
        self.assertEqual(len({c.result for c in self.calls}), 5)
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in inputs], before)
        self.assertEqual((run / "in/base.cf").read_bytes(), self.cf.read_bytes())
        self.assertEqual((run / "in/extension.cfe").read_bytes(), self.cfe.read_bytes())
        self.assertEqual(self.last_manifest()["status"], "complete")
        self.assertEqual(set(self.last_manifest()["layers"]), {"base", "extension"})

    def test_only_cf_and_unique_directories(self) -> None:
        request = replace(self.request, cfe=None, clean=True)
        a = export(request)
        b = export(request)
        self.assertNotEqual(a, b)
        self.assertEqual(len(self.calls), 6)
        self.assertFalse((a / "extension").exists())
        self.assertFalse((a / "ib").exists())
        self.assertFalse((a / "in").exists())
        self.assertTrue((a / "base" / MODULE).exists())
        self.assertEqual(reuse(request, a.name), a)

    def test_no_result_even_if_child_returns_zero(self) -> None:
        def missing(*args):
            self.success(*args)
            args[0].result.unlink()
            return 0

        self.invoke.side_effect = missing
        with self.assertRaisesRegex(Problem, "DUMP_RESULT"):
            export(self.request)
        self.assertEqual(self.last_manifest()["status"], "failed")
        self.assertEqual(len(self.calls), 1)

    def test_nonzero_process_blocks_following_commands(self) -> None:
        self.invoke.side_effect = None
        self.invoke.return_value = 8
        with self.assertRaisesRegex(Problem, "PROCESS"):
            export(self.request)
        self.assertEqual(self.last_manifest()["steps"][-1]["exit_code"], 8)
        self.invoke.assert_called_once()

    def test_result_log_and_actual_outputs_are_independent(self) -> None:
        cases = [
            ("result", b"101", "DUMP_RESULT"),
            ("result", b"", "DUMP_RESULT"),
            ("result", b"0 other", "DUMP_RESULT"),
            ("log", None, "LOG"),
            ("log", b"\xff", "LOG"),
            ("log", "Ошибка запуска".encode(), "LOG"),
            ("db", None, "DATABASE"),
        ]
        for n, (target, content, expected) in enumerate(cases):

            def broken(*args, target=target, content=content):
                self.success(*args)
                file = args[1] / "ib/1Cv8.1CD" if target == "db" else getattr(args[0], target)
                if content is None:
                    file.unlink()
                else:
                    file.write_bytes(content)
                return 0

            with self.subTest(target=target, content=content):
                self.invoke.side_effect = broken
                with self.assertRaisesRegex(Problem, expected):
                    export(replace(self.request, work=self.root / f"case{n}"))

    def test_insufficient_space_before_copy(self) -> None:
        with (
            patch("onec_context.storage.free_bytes", return_value=5),
            self.assertRaisesRegex(Problem, "DISK"),
        ):
            export(self.request)
        self.invoke.assert_not_called()
        self.assertFalse(any(self.work.glob("*/in/*")))

    def test_cancel_is_terminal(self) -> None:
        progress = Progress()

        def stopped(*args):
            self.success(*args)
            progress.cancel()
            return 0

        self.invoke.side_effect = stopped
        with self.assertRaisesRegex(Problem, "CANCELLED"):
            export(self.request, progress)
        self.assertEqual(self.last_manifest()["status"], "cancelled")
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(any(self.work.glob("*/complete.sha256")))
        self.assertTrue(self.cf.is_file())

    def test_reuse_revalidates_both_inputs_and_each_tree_without_platform(self) -> None:
        run = export(self.request)
        self.invoke.reset_mock()
        self.select.reset_mock()
        self.assertEqual(reuse(self.request, run.name), run)
        with self.assertRaises(Problem):
            reuse(replace(self.request, cfe=None), run.name)
        for file in (self.cf, self.cfe, run / "base" / MODULE, run / "extension" / MODULE):
            original = file.read_bytes()
            with self.subTest(layer=file.suffix):
                file.write_bytes(original[:-1] + b"X")
                with self.assertRaises(Problem):
                    reuse(self.request, run.name)
                file.write_bytes(original)
        self.invoke.assert_not_called()
        self.select.assert_not_called()

    def test_bad_manifest_or_owner_blocks_reuse(self) -> None:
        run = export(self.request)
        manifest = run / "run.json"
        old = manifest.read_bytes()
        for content in [b"{", b"[]", b"{}", old.replace(b"complete", b"failed")]:
            manifest.write_bytes(content)
            with self.assertRaises(Problem):
                reuse(self.request, run.name)
        manifest.write_bytes(old)
        (run / "owner.json").unlink()
        with self.assertRaises(Problem):
            reuse(self.request, run.name)

    def test_failure_does_not_replace_a_previous_snapshot(self) -> None:
        run = export(self.request)
        manifest = run / "run.json"
        old = manifest.read_bytes()

        def extension_failed(*args):
            return 1 if "-Extension" in args[0].args else self.success(*args)

        self.invoke.side_effect = extension_failed
        with self.assertRaises(Problem):
            export(self.request)
        self.assertEqual(manifest.read_bytes(), old)
        self.assertEqual(reuse(self.request, run.name), run)
        for f in self.work.glob("*/run.json"):
            if f != manifest:
                self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["status"], "failed")
                with self.assertRaises(Problem):
                    reuse(self.request, f.parent.name)

    def test_invalid_manifest_even_with_matching_checksum(self) -> None:
        run = export(self.request)
        path = run / "run.json"
        original = path.read_bytes()
        for key, value in (
            ("status", "running"),
            ("platform", {}),
            ("schema", 999),
            ("tool_version", "old"),
            ("inputs", {}),
            ("layers", {}),
            ("steps", []),
            ("steps", [None]),
        ):
            data = json.loads(original)
            data[key] = value
            payload = json.dumps(data).encode()
            path.write_bytes(payload)
            (run / "complete.sha256").write_bytes(hashlib.sha256(payload).hexdigest().encode())
            with self.subTest(key=key), self.assertRaisesRegex(Problem, "MANIFEST"):
                reuse(self.request, run.name)

    def test_reuse_denies_additions_and_explicit_platform_mismatch(self) -> None:
        run = export(self.request)
        self.select.return_value = replace(self.platform, version="8.3.15.1")
        with self.assertRaisesRegex(Problem, "PLATFORM"):
            reuse(replace(self.request, platform=self.platform.exe), run.name)
        (run / "extension" / "new.bin").write_bytes(b"unexpected")
        with self.assertRaisesRegex(Problem, "INTEGRITY"):
            reuse(self.request, run.name)

    def test_changed_input_during_reuse(self) -> None:
        run = export(self.request)

        def mutate(message: str) -> None:
            if "verify_base" in message:
                self.cf.write_bytes(b"edited mid-run")

        with self.assertRaisesRegex(Problem, "INPUT_CHANGED"):
            reuse(self.request, run.name, Progress(mutate))

    def test_stale_log_blocks_execution(self) -> None:
        def trouble(*args):
            self.success(*args)
            (args[1] / "logs/load_base.log").write_bytes(b"old")
            return 0

        self.invoke.side_effect = trouble
        with self.assertRaisesRegex(Problem, "STALE"):
            export(self.request)
        self.invoke.assert_called_once()

    def test_no_success_when_transfer_did_not_finish(self) -> None:
        def broken(*args):
            result = self.success(*args)
            if args[0].name == "dump_extension":
                (args[1] / "extension/Configuration.xml").unlink()
            return result

        self.invoke.side_effect = broken
        with self.assertRaisesRegex(Problem, "INTEGRITY"):
            export(self.request)
        self.assertEqual(self.last_manifest()["status"], "failed")
        self.assertFalse(any(self.work.glob("*/complete.sha256")))

    def test_input_changed_during_run(self) -> None:
        def changed(*args):
            self.success(*args)
            self.cf.write_bytes(b"external edit")
            return 0

        self.invoke.side_effect = changed
        with self.assertRaises(Problem):
            export(self.request)
        self.assertFalse(any(self.work.glob("*/complete.sha256")))
