"""TDD guardrails: --kill and --kill-all still find daemons started before the rename."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import daemon


class OldDaemonModuleTestCase(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.proc_dir = self.root / "proc"
        self.proc_dir.mkdir()

    def add_process(self, pid: int, argv: list[str]) -> Path:
        cwd = self.root / f"work-{pid}"
        cwd.mkdir()
        entry = self.proc_dir / str(pid)
        entry.mkdir()
        (entry / "cmdline").write_bytes(b"\0".join(map(os.fsencode, argv)) + b"\0")
        (entry / "cwd").symlink_to(cwd)
        return cwd.resolve()

    def test_daemons_of_every_app_name_are_found(self):
        current_cwd = self.add_process(101, ["python3", "-m", "pr_react_bot.daemon"])
        previous_cwd = self.add_process(102, ["python3", "-m", "pr_review_bot.daemon"])
        first_cwd = self.add_process(
            103, ["python3", "-m", "auto_review_pr_dashboard.daemon"]
        )
        self.add_process(104, ["python3", "-m", "some_other_tool.daemon"])

        with patch.object(daemon, "PROC_DIR", self.proc_dir):
            processes = daemon.get_daemon_processes()

        self.assertEqual(
            sorted(processes),
            [(101, current_cwd), (102, previous_cwd), (103, first_cwd)],
        )


if __name__ == "__main__":
    unittest.main()
