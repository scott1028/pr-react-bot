"""Keep daemon tests away from the real runtime dir, for every test module that needs it.

test_daemon.py and test_server.py each call setUpModule and tearDownModule from
their own module hooks. Not named test*.py, so unittest never collects it alone.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_review_bot import daemon
from pr_review_bot.daemon import get_socket_path

ISOLATED_TEMP_DIR = ""
_previous_tempdir = None
_previous_runtime_root = None


def setUpModule() -> None:
    """Pin the runtime root and every tempdir away from the real /tmp runtime dir.

    start_daemon sweeps stale .lock/.sock pairs out of the runtime root:
    unisolated, a test that forces liveness False would delete the files of a
    daemon the user is really running elsewhere. A test that runs start_daemon
    in a child python has to pin daemon.RUNTIME_ROOT there as well.
    """
    global ISOLATED_TEMP_DIR, _previous_tempdir, _previous_runtime_root
    # Short prefix: AF_UNIX socket paths are capped at 108 bytes.
    ISOLATED_TEMP_DIR = tempfile.mkdtemp(prefix="arpd.")
    _previous_tempdir = tempfile.tempdir
    _previous_runtime_root = daemon.RUNTIME_ROOT
    tempfile.tempdir = ISOLATED_TEMP_DIR
    daemon.RUNTIME_ROOT = Path(ISOLATED_TEMP_DIR)


def tearDownModule() -> None:
    global ISOLATED_TEMP_DIR
    tempfile.tempdir = _previous_tempdir
    daemon.RUNTIME_ROOT = _previous_runtime_root
    shutil.rmtree(ISOLATED_TEMP_DIR, ignore_errors=True)
    ISOLATED_TEMP_DIR = ""


class RuntimeDirIsolationTestCase(unittest.TestCase):
    def test_socket_paths_resolve_inside_the_isolated_temp_dir(self):
        runtime_dir = get_socket_path(Path.cwd()).parent
        self.assertEqual(
            runtime_dir,
            Path(ISOLATED_TEMP_DIR) / f"auto-review-pr-dashboard-{os.getuid()}",
        )


def kill_agent(process: subprocess.Popen) -> None:
    """Take a test's stand-in agent down whether or not the test killed it first."""
    with suppress(ProcessLookupError):
        process.kill()
    process.wait()
