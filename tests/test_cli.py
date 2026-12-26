from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

from onec_context.cli import main
from onec_context.discovery import inspect_executable, select_platform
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
