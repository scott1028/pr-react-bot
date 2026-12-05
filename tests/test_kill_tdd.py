"""TDD guardrails: --kill DIR stops one directory's daemon, --kill-all every one."""

import contextlib
import io
import os
import signal
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_review_bot import __main__ as cli
from pr_review_bot import daemon
from pr_review_bot.config import RunConfig
from pr_review_bot.daemon import get_runtime_path, start_daemon
from pr_review_bot.store import Store
from tests import runtime_isolation


def setUpModule() -> None:
    runtime_isolation.setUpModule()


def tearDownModule() -> None:
    runtime_isolation.tearDownModule()


def get_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def run_main(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = cli.main(argv)
        except SystemExit as exit_error:
            code = exit_error.code
    return code, stdout.getvalue(), stderr.getvalue()


class KillTestCase(unittest.TestCase):
    def setUp(self):
        previous_cwd = Path.cwd()
        self.addCleanup(os.chdir, previous_cwd)
        self.daemons: list[tuple[int, Path]] = []

    def stop_test_daemons(self):
        for pid, _cwd in self.daemons:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(
            get_is_alive(pid) for pid, _cwd in self.daemons
        ):
            time.sleep(0.05)

    def start_test_daemon(self) -> tuple[int, Path]:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        # Cleanups run last-in first-out: stop the daemons before their dirs go.
        self.addCleanup(self.stop_test_daemons)
        cwd = Path(temporary_directory.name).resolve()
        os.chdir(cwd)
        metadata = start_daemon(RunConfig("codex", "review"), Store())
        self.daemons.append((metadata.pid, cwd))
        return metadata.pid, cwd

    def test_kill_stops_only_the_named_directory(self):
        first_pid, first_cwd = self.start_test_daemon()
        second_pid, second_cwd = self.start_test_daemon()

        code, stdout, _stderr = run_main(["--kill", str(first_cwd)])

        self.assertEqual(code, 0)
        self.assertRegex(stdout, rf"stopped +{first_cwd} +pid {first_pid}")
        self.assertFalse(get_is_alive(first_pid))
        # A clean stop, the same as `q`: it leaves no daemon.json behind.
        first_store = Store(first_cwd / daemon.DEFAULT_BASE_DIR)
        self.assertFalse(get_runtime_path(first_store).exists())
        self.assertTrue(get_is_alive(second_pid))
        self.assertNotIn(str(second_cwd), stdout)

    def test_kill_reports_a_directory_without_a_daemon(self):
        empty_directory = tempfile.TemporaryDirectory()
        self.addCleanup(empty_directory.cleanup)
        empty_cwd = Path(empty_directory.name).resolve()

        code, stdout, _stderr = run_main(["--kill", str(empty_cwd)])

        self.assertEqual(code, 1)
        self.assertRegex(stdout, rf"not running +{empty_cwd}")

    def test_kill_all_stops_every_daemon(self):
        self.start_test_daemon()
        self.start_test_daemon()

        # Only this test's daemons are visible, never the user's real ones.
        def get_test_daemon_processes():
            return [(pid, cwd) for pid, cwd in self.daemons if get_is_alive(pid)]

        with patch.object(
            daemon, "get_daemon_processes", get_test_daemon_processes, create=True
        ):
            code, stdout, _stderr = run_main(["--kill-all"])

        self.assertEqual(code, 0)
        for pid, cwd in self.daemons:
            self.assertFalse(get_is_alive(pid))
            self.assertRegex(stdout, rf"stopped +{cwd} +pid {pid}")
        self.assertIn("2 daemons stopped", stdout)

    def test_kill_and_kill_all_must_be_used_alone(self):
        for argv, flag in (
            (["--kill", "/x", "codex"], "--kill"),
            (["--kill-all", "--kill", "/x"], "--kill-all"),
            (["codex", "--kill-all"], "--kill-all"),
        ):
            with self.subTest(argv=argv):
                code, _stdout, stderr = run_main(argv)

                self.assertEqual(code, 2)
                self.assertIn(f"{flag} must be used alone", stderr)


if __name__ == "__main__":
    unittest.main()
