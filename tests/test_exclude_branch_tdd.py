"""--pr-discover-exclude-branch: parsed, kept in the config, and handed to pr-discover."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import __main__ as cli
from pr_react_bot import gate, runner
from pr_react_bot.config import RunConfig
from pr_react_bot.discover import get_discover_args
from tests.test_main import DRY_RUN, START, MainTestCase

EXCLUDE = ["--pr-discover-exclude-branch", "TDZ-*", "--pr-discover-exclude-branch", "REL-*"]


class ExcludeBranchConfigTest(unittest.TestCase):
    def test_flag_is_repeatable_and_defaults_to_empty(self):
        self.assertEqual(cli.parse_args(START).pr_discover_exclude_branches, [])
        config = cli.parse_args(START + EXCLUDE)
        self.assertEqual(config.pr_discover_exclude_branches, ["TDZ-*", "REL-*"])

    def test_a_saved_config_without_the_field_still_loads(self):
        # daemon.json written before this flag existed.
        config = RunConfig(**{"ai_cli": "codex", "prompt": "p", "repos": ["o/r"]})
        self.assertEqual(config.pr_discover_exclude_branches, [])

    def test_patterns_go_to_pr_discover_as_exclude_branch(self):
        config = RunConfig(
            ai_cli="codex",
            prompt="p",
            repos=["o/r"],
            authors=["me"],
            pr_discover_exclude_branches=["TDZ-*", "REL-*"],
        )
        self.assertEqual(
            get_discover_args(config),
            [
                "pr-discover",
                "--repo-url",
                "o/r",
                "--author",
                "me",
                "--exclude-branch",
                "TDZ-*",
                "--exclude-branch",
                "REL-*",
            ],
        )


class ExcludeBranchDryRunTest(MainTestCase):
    def run_dry(self, argv):
        self.patch(runner, "discover_prs", return_value=[])
        self.patch(gate, "get_gate_snapshot", side_effect=[])
        return self.run_main(argv)

    def test_dry_run_header_lists_the_excluded_patterns(self):
        code, stdout, _ = self.run_dry(DRY_RUN + EXCLUDE)
        self.assertEqual(code, 0)
        self.assertIn("excluded  : TDZ-*, REL-*\n", stdout)

        code, stdout, _ = self.run_dry(DRY_RUN)
        self.assertEqual(code, 0)
        self.assertIn("excluded  : (none)\n", stdout)


if __name__ == "__main__":
    unittest.main()
