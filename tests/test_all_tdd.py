"""TDD guardrails: -a/--all runs the bot list and each opened bot dashboard in turn."""

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import __main__ as cli
from pr_react_bot import daemon, manager
from pr_react_bot.daemon import SessionError
from tests.test_app import make_metadata
from tests.test_main import MainTestCase


class BotListLoopTest(MainTestCase):
    def setUp(self):
        super().setUp()
        self.bot_list = self.patch(manager, "BotManagerApp")
        self.bot_dir = (Path.cwd() / "bot-a").resolve()
        self.bot_dir.mkdir()
        self.resumed_from = []

        def resume(_store):
            self.resumed_from.append(Path.cwd())
            return make_metadata("run-9")

        self.get_resume_metadata = self.patch(
            daemon, "get_resume_metadata", side_effect=resume
        )

    def open_bots(self, *cwds):
        """The list hands back each of `cwds` in turn, then is quit with q."""
        self.bot_list.return_value.run.side_effect = [*cwds, None]

    def get_list_calls(self, count):
        """How the list was built each time it ran, checked to have run `count` times."""
        self.assertEqual(len(self.bot_list.call_args_list), count)
        return self.bot_list.call_args_list

    def test_all_opens_the_list_without_preflight_or_prompt(self):
        for argv in (["-a"], ["--all"]):
            with self.subTest(argv=argv):
                self.bot_list.reset_mock()
                self.open_bots()

                code, stdout, stderr = self.run_main(argv)

                self.assertEqual((code, stdout, stderr), (0, "", ""))
                self.assertEqual(
                    self.get_list_calls(1),
                    [call(selected_cwd=None, notice=None, hidden_run_ids=frozenset())],
                )
        self.preflight_discover.assert_not_called()
        self.start_daemon.assert_not_called()
        self.assertFalse(self.prompt_path.exists())

    def test_a_bot_opens_in_its_directory_and_left_comes_back_to_it(self):
        self.open_bots(str(self.bot_dir))
        self.dashboard.return_value.run.return_value = "back"

        code, _stdout, _stderr = self.run_main(["-a"])

        self.assertEqual(code, 0)
        self.assertEqual(self.resumed_from, [self.bot_dir])
        self.assertTrue(self.dashboard.call_args.kwargs["can_go_back"])
        self.assertEqual(
            self.get_list_calls(2)[1],
            call(
                selected_cwd=str(self.bot_dir),
                notice=None,
                hidden_run_ids=frozenset(),
            ),
        )

    def test_d_leaves_every_bot_running_and_says_how_to_come_back(self):
        self.open_bots(str(self.bot_dir))
        self.dashboard.return_value.run.return_value = "background"

        code, stdout, _stderr = self.run_main(["-a"])

        self.assertEqual(code, 0)
        self.assertIn("pr-react-bot -a", stdout)
        self.get_list_calls(1)

    def test_ctrl_q_in_a_bot_quits_quietly(self):
        self.open_bots(str(self.bot_dir))
        self.dashboard.return_value.run.return_value = None

        code, stdout, stderr = self.run_main(["-a"])

        self.assertEqual((code, stdout, stderr), (0, "", ""))
        self.get_list_calls(1)

    def test_a_bot_stopped_with_q_is_hidden_from_the_list(self):
        self.open_bots(str(self.bot_dir))
        self.dashboard.return_value.run.return_value = "stopped"
        # The run id comes from the app: a recycle swaps its session.
        self.dashboard.return_value.session.metadata.run_id = "run-10"

        code, _stdout, _stderr = self.run_main(["-a"])

        self.assertEqual(code, 0)
        self.assertEqual(
            self.get_list_calls(2)[1].kwargs["hidden_run_ids"], frozenset({"run-10"})
        )

    def test_a_lost_dashboard_comes_back_to_the_list_with_its_reason(self):
        for result, severity in (
            ("replaced", "warning"),
            ("connection-error", "error"),
            ("disconnected", "error"),
        ):
            with self.subTest(result=result):
                self.bot_list.reset_mock()
                self.open_bots(str(self.bot_dir))
                self.dashboard.return_value.run.return_value = result
                self.dashboard.return_value.exit_message = f"why {result}"

                code, _stdout, stderr = self.run_main(["-a"])

                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(
                    self.get_list_calls(2)[1].kwargs["notice"],
                    (f"why {result}", severity),
                )

    def test_a_bot_that_cannot_be_resumed_never_opens(self):
        self.get_resume_metadata.side_effect = SessionError("daemon is gone")
        self.open_bots(str(self.bot_dir), "/no/such/dir")

        code, _stdout, _stderr = self.run_main(["-a"])

        self.assertEqual(code, 0)
        self.dashboard.assert_not_called()
        notices = [list_call.kwargs["notice"] for list_call in self.get_list_calls(3)]
        self.assertIsNone(notices[0])
        self.assertIn("daemon is gone", notices[1][0])
        self.assertIn("/no/such/dir", notices[2][0])
        self.assertEqual(notices[2][1], "error")


class AllFlagParseTest(unittest.TestCase):
    def test_all_must_be_used_alone(self):
        for argv in (
            ["-a", "--dry-run"],
            ["--all", "-l"],
            ["-a", "--", "--yolo"],
            ["-a", "-r"],
            ["-a", "--kill", "/x"],
            ["codex", "--repo-url", "o/r", "--author", "me", "-a"],
        ):
            with self.subTest(argv=argv):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
                    cli.parse_args(argv)
                self.assertIn("must be used alone", stderr.getvalue())

    def test_help_shows_the_all_example(self):
        self.assertIn("pr-react-bot -a", cli.get_parser().format_help())


if __name__ == "__main__":
    unittest.main()
