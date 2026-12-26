import signal
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from onec_context.cli import main
from onec_context.discovery import Platform, discover, inspect_executable, select_platform
from onec_context.errors import Problem
from tests.synthetic import Sandbox


class CliTests(Sandbox):
    def launch(self, argv: list[str]) -> tuple[int, str, str]:
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = main(argv)
        return code, output.getvalue(), error.getvalue()

    def test_from_cli_to_verified_snapshot(self) -> None:
        self.simulate()
        common = ["--cf", str(self.cf), "--work", str(self.work)]
        code, output, error = self.launch(["export", *common, "--platform", str(self.platform.exe)])
        self.assertEqual(code, 0)
        self.select.assert_called_once_with(self.platform.exe)
        self.assertIn("verify_base", error)
        self.assertNotIn(str(self.cf), output + error)
        run_id = output.split("run_id=")[1].split()[0]
        self.assertEqual(self.launch(["reuse", *common, "--run-id", run_id])[0], 0)
        self.assertEqual(len(self.calls), 3)

    def test_missing_input_does_not_disclose_path(self) -> None:
        code, output, error = self.launch(["export", "--cf", str(self.root / "private.cf")])
        self.assertEqual(code, 1)
        self.assertNotIn("private.cf", output + error)
        self.assertNotIn("Traceback", error)

    def test_index_command_does_not_start_designer_or_echo_private_names(self) -> None:
        self.simulate()
        common = ["--cf", str(self.cf), "--cfe", str(self.cfe), "--work", str(self.work)]
        code, output, _ = self.launch(["export", *common])
        self.assertEqual(code, 0)
        run_id = output.split("run_id=")[1].split()[0]
        self.invoke.reset_mock()
        code, output, error = self.launch(["index", *common, "--run-id", run_id])
        self.assertEqual(code, 0, error)
        self.assertRegex(output, r"index_id=i[0-9a-f]{10}")
        self.assertIn("index_bytes=", output)
        self.assertNotIn(str(self.cf), output + error)
        self.assertNotIn("SyntheticBase", output + error)
        self.assertIn("index_check", error)
        self.invoke.assert_not_called()
        with self.assertRaises(SystemExit):
            self.launch(["index", *common, "--run-id", run_id, "--platform", "ignored"])

    def test_ctrl_c_handler_and_previous_handler_restored(self) -> None:
        self.simulate()
        previous = signal.getsignal(signal.SIGINT)

        def interrupt(*args):
            self.success(*args)
            handler = signal.getsignal(signal.SIGINT)
            assert callable(handler)
            handler(signal.SIGINT, None)
            return 0

        self.invoke.side_effect = interrupt
        code, output, error = self.launch(
            ["export", "--cf", str(self.cf), "--work", str(self.work)]
        )
        self.assertEqual(code, 130)
        self.assertIn("CANCELLED", error)
        self.assertNotIn("OK", output)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        self.assertEqual(self.last_manifest()["status"], "cancelled")

    def test_discovery_deduplicates_roots_and_orders_numeric_versions(self) -> None:
        root = self.root / "Установленные версии"
        versions = ["8.3.9.4", "8.3.12.1"]
        for version in [*versions, "unrelated"]:
            (root / version / "bin").mkdir(parents=True)

        def inspect(path: Path) -> Platform:
            version = path.parents[1].name
            expected = "1cv8t.exe" if version == versions[0] else "1cv8.exe"
            if path.name != expected:
                raise Problem("PLATFORM", "Synthetic missing executable")
            return Platform(path, version, "x86")

        roots = [root, root / versions[1], root]
        with (
            patch("onec_context.discovery.os", name="windows") as windows,
            patch("onec_context.discovery._locations", return_value=roots),
            patch("onec_context.discovery.inspect_executable", side_effect=inspect),
        ):
            windows.name = "nt"
            actual = discover()
        self.assertEqual([p.version for p in actual], list(reversed(versions)))
        self.assertEqual([p.exe.name for p in actual], ["1cv8.exe", "1cv8t.exe"])

    def test_only_explicitly_selected_or_unambiguous_platform(self) -> None:
        with (
            patch("onec_context.discovery.discover", return_value=[self.platform, self.platform]),
            self.assertRaises(Problem),
        ):
            select_platform(None)
        with patch("onec_context.discovery.inspect_executable", return_value=self.platform) as get:
            self.assertEqual(select_platform(self.platform.exe), self.platform)
            get.assert_called_once_with(self.platform.exe)
        with self.assertRaises(Problem):
            inspect_executable(self.root / "1cv8ct.exe")
        with self.assertRaises(Problem):
            inspect_executable(self.cf)

    def test_existing_database_cannot_be_passed(self) -> None:
        with self.assertRaises(SystemExit) as failure:
            self.launch(["export", "--cf", "synthetic.cf", "--ib", "existing"])
        self.assertEqual(failure.exception.code, 2)

    def test_repeated_inputs_are_not_silently_discarded(self) -> None:
        for key in ("--cf", "--cfe"):
            args = ["export", "--cf", "test.cf"]
            if key == "--cfe":
                args += ["--cfe", "addon.cfe"]
            with self.subTest(key=key), self.assertRaises(SystemExit) as failure:
                self.launch([*args, key, "extra"])
            self.assertEqual(failure.exception.code, 2)
