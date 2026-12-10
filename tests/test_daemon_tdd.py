"""TDD guardrails: one daemon per (user, working directory), whatever TMPDIR says."""

import asyncio
import os
import signal
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import daemon, server
from pr_react_bot.config import RunConfig
from pr_react_bot.daemon import (
    SessionError,
    get_socket_path,
    load_runtime_metadata,
    start_daemon,
)
from pr_react_bot.server import SessionServer
from pr_react_bot.store import Store
from tests import runtime_isolation

# A real macOS TMPDIR: /var/folders/<2>/<30>/T
MACOS_TMPDIR = "/var/folders/h_/0k8b4xbs5b9b6t2bq4z0xqnm0000gn/T"
# AF_UNIX sun_path is 104 bytes on macOS, and needs room for the trailing NUL.
MACOS_SOCKET_PATH_LIMIT = 103


def setUpModule() -> None:
    runtime_isolation.setUpModule()


def tearDownModule() -> None:
    runtime_isolation.tearDownModule()


class TmpdirIndependenceTestCase(unittest.TestCase):
    def setUp(self):
        previous_tempdir = tempfile.tempdir
        self.addCleanup(setattr, tempfile, "tempdir", previous_tempdir)

    def test_socket_path_is_the_same_whatever_tmpdir_says(self):
        cwd = Path("/home/dev/work")
        tempfile.tempdir = "/tmp/shell-a"
        first_path = get_socket_path(cwd)
        tempfile.tempdir = "/tmp/shell-b"
        second_path = get_socket_path(cwd)

        self.assertEqual(first_path, second_path)

    def test_socket_path_fits_macos_with_a_long_tmpdir_and_uid(self):
        tempfile.tempdir = MACOS_TMPDIR
        with patch.object(daemon.os, "getuid", return_value=4294967294):
            socket_path = get_socket_path("/Users/dev/work")

        self.assertLessEqual(len(os.fsencode(socket_path)), MACOS_SOCKET_PATH_LIMIT)


class SecondDaemonTestCase(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        previous_cwd = Path.cwd()
        os.chdir(temporary_directory.name)
        self.addCleanup(os.chdir, previous_cwd)
        self.store = Store()
        self.pids: list[int] = []
        self.addCleanup(self.stop_daemons)

    def stop_daemons(self):
        for pid in self.pids:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(
            self.get_is_alive(pid) for pid in self.pids
        ):
            time.sleep(0.05)

    @staticmethod
    def get_is_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def test_a_daemon_serving_this_directory_on_another_socket_refuses_a_second(self):
        first = start_daemon(RunConfig("codex", "review"), self.store)
        self.pids.append(first.pid)
        # Same directory, but this launch computes another socket path, as a
        # different runtime root or a path alias would.
        other_socket_path = (
            Path(runtime_isolation.ISOLATED_TEMP_DIR) / "other" / "x.sock"
        )

        with patch.object(daemon, "get_socket_path", return_value=other_socket_path):
            try:
                second = start_daemon(RunConfig("codex", "review"), self.store)
            except SessionError as error:
                second = None
                self.assertIn(f"pid {first.pid}", str(error))
            else:
                self.pids.append(second.pid)

        self.assertIsNone(second, "a second daemon started in the same directory")
        self.assertTrue(self.get_is_alive(first.pid))
        self.assertEqual(load_runtime_metadata(self.store).pid, first.pid)

    def test_a_directory_whose_records_belong_to_another_user_is_refused(self):
        self.store.prepare()
        owner_uid = os.getuid()

        # This launch runs as another user than the one who owns the records.
        with patch.object(daemon.os, "getuid", return_value=owner_uid + 1):
            try:
                started = start_daemon(RunConfig("codex", "review"), self.store)
            except SessionError as error:
                started = None
                self.assertIn(f"uid {owner_uid}", str(error))
            else:
                self.pids.append(started.pid)

        self.assertIsNone(started, "started in another user's working directory")


class DaemonTmpdirTestCase(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        previous_cwd = Path.cwd()
        os.chdir(temporary_directory.name)
        self.addCleanup(os.chdir, previous_cwd)
        self.workspace = Path(temporary_directory.name).resolve()

    def test_the_daemon_gets_a_tmpdir_inside_its_records(self):
        exited_process = MagicMock()
        exited_process.poll.return_value = 0

        with patch.object(
            daemon.subprocess, "Popen", return_value=exited_process
        ) as popen:
            with self.assertRaises(SessionError):
                start_daemon(RunConfig("codex", "review"), Store())

        tmpdir = popen.call_args.kwargs["env"].get("TMPDIR")
        self.assertEqual(tmpdir, str(self.workspace / ".tmp/pr-react-bot/tmp"))
        self.assertTrue(Path(tmpdir).is_absolute())
        self.assertTrue(Path(tmpdir).is_dir())

    def test_the_daemon_gets_an_npm_cache_inside_its_tmpdir(self):
        exited_process = MagicMock()
        exited_process.poll.return_value = 0

        with patch.object(
            daemon.subprocess, "Popen", return_value=exited_process
        ) as popen:
            with self.assertRaises(SessionError):
                start_daemon(RunConfig("codex", "review"), Store())

        npm_cache = popen.call_args.kwargs["env"].get("npm_config_cache")
        self.assertEqual(
            npm_cache, str(self.workspace / ".tmp/pr-react-bot/tmp/npm-cache")
        )
        self.assertTrue(Path(npm_cache).is_absolute())


class RecycleSocketPathTestCase(unittest.IsolatedAsyncioTestCase):
    async def test_the_successor_takes_over_the_socket_this_daemon_served(self):
        workspace = Path(tempfile.mkdtemp(dir=runtime_isolation.ISOLATED_TEMP_DIR))
        socket_path = workspace / "served.sock"
        store = Store(workspace / "state")
        session_server = SessionServer(
            RunConfig("codex", "review"), store, str(workspace), socket_path, "run-1"
        )

        with patch.object(server, "_start_daemon_locked") as start_daemon_locked:
            await session_server._recycle()

        self.assertEqual(
            start_daemon_locked.call_args.kwargs.get("socket_path"), socket_path
        )


if __name__ == "__main__":
    unittest.main()
