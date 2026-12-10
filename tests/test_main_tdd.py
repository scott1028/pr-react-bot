"""TDD guardrails: main() refuses a start before the preflight, without a traceback."""

import contextlib
import importlib.metadata
import io
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import __main__ as cli
from pr_react_bot import daemon, runner
from tests.test_main import DRY_RUN, START, MainTestCase


class StartRefusalTest(MainTestCase):
    def test_a_refused_start_is_reported_before_the_preflight(self):
        self.patch(
            daemon, "get_start_error", return_value="a daemon is already running"
        )
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            code = cli.main(START)

        self.assertEqual(code, 1)
        self.assertIn("a daemon is already running", stderr.getvalue())
        self.preflight_discover.assert_not_called()
        self.start_daemon.assert_not_called()
        self.assertFalse(self.prompt_path.exists())

    def test_a_dry_run_still_runs_beside_a_live_daemon(self):
        self.patch(
            daemon, "get_start_error", return_value="a daemon is already running"
        )
        self.patch(runner, "discover_prs", return_value=[])

        with contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(DRY_RUN)

        self.assertEqual(code, 0)
        self.preflight_discover.assert_called()

    def test_a_permission_error_is_one_line_not_a_traceback(self):
        self.start_daemon.side_effect = PermissionError(
            13, "Permission denied", ".tmp/pr-react-bot/daemon.log"
        )
        stderr = io.StringIO()

        with contextlib.redirect_stderr(stderr):
            try:
                code = cli.main(START)
            except PermissionError:
                code = "raised"

        self.assertEqual(code, 1)
        self.assertIn("pr-react-bot: ", stderr.getvalue())
        self.assertIn("Permission denied", stderr.getvalue())


class VersionFlagTest(unittest.TestCase):
    def get_version_output(self, build_module):
        stdout = io.StringIO()
        with (
            patch.dict(sys.modules, {"pr_react_bot._build": build_module}),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exit_context,
        ):
            cli.main(["--version"])
        self.assertEqual(exit_context.exception.code, 0)
        return stdout.getvalue()

    def test_a_build_with_a_commit_prints_the_release_tag(self):
        build_module = types.ModuleType("pr_react_bot._build")
        build_module.COMMIT = "abcdef12"
        version = importlib.metadata.version("pr-react-bot")

        self.assertEqual(
            self.get_version_output(build_module), f"v{version}-abcdef12\n"
        )

    def test_a_source_run_without_a_commit_prints_only_the_version(self):
        version = importlib.metadata.version("pr-react-bot")

        self.assertEqual(self.get_version_output(None), f"v{version}\n")


if __name__ == "__main__":
    unittest.main()
