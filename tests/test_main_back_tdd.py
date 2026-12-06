"""TDD guardrails: ←, q, and d on a dashboard started directly or with -r act as from -a."""

import sys
import unittest
from pathlib import Path
from unittest.mock import call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import daemon, manager
from tests.test_app import make_metadata
from tests.test_main import START, MainTestCase


class DirectDashboardBackTest(MainTestCase):
    def setUp(self):
        super().setUp()
        self.bot_list = self.patch(manager, "BotManagerApp")
        self.metadata = make_metadata("run-1")
        self.start_daemon.return_value = self.metadata
        self.patch(daemon, "get_resume_metadata", return_value=self.metadata)

    def test_left_opens_the_bot_list_on_this_bot(self):
        for argv in (START, ["-r"]):
            with self.subTest(argv=argv):
                self.bot_list.reset_mock()
                # ← on the dashboard, then q on the bot list.
                self.dashboard.return_value.run.return_value = "back"
                self.bot_list.return_value.run.return_value = None

                code, stdout, stderr = self.run_main(argv)

                self.assertEqual((code, stdout, stderr), (0, "", ""))
                self.assertTrue(self.dashboard.call_args.kwargs.get("can_go_back"))
                self.assertEqual(
                    self.bot_list.call_args_list,
                    [
                        call(
                            selected_cwd=self.metadata.cwd,
                            notice=None,
                            hidden_run_ids=frozenset(),
                        )
                    ],
                )

    def test_q_stops_the_bot_then_opens_the_bot_list_without_it(self):
        for argv in (START, ["-r"]):
            with self.subTest(argv=argv):
                self.bot_list.reset_mock()
                # q on the dashboard, then q on the bot list.
                self.dashboard.return_value.run.return_value = "stopped"
                # The run id comes from the app: a recycle swaps its session.
                self.dashboard.return_value.session.metadata.run_id = "run-2"
                self.bot_list.return_value.run.return_value = None

                code, stdout, stderr = self.run_main(argv)

                self.assertEqual((code, stdout, stderr), (0, "", ""))
                self.assertEqual(
                    self.bot_list.call_args_list,
                    [
                        call(
                            selected_cwd=self.metadata.cwd,
                            notice=None,
                            hidden_run_ids=frozenset({"run-2"}),
                        )
                    ],
                )

    def test_d_leaves_every_bot_running_as_it_does_from_the_bot_list(self):
        self.dashboard.return_value.run.return_value = "background"
        # From -a: open this bot, then d.
        self.bot_list.return_value.run.side_effect = [self.metadata.cwd]
        _code, from_bot_list, _stderr = self.run_main(["-a"])
        self.assertIn("pr-react-bot -a", from_bot_list)

        for argv in (START, ["-r"]):
            with self.subTest(argv=argv):
                self.bot_list.reset_mock()

                code, stdout, stderr = self.run_main(argv)

                self.assertEqual((code, stdout, stderr), (0, from_bot_list, ""))
                self.bot_list.assert_not_called()


if __name__ == "__main__":
    unittest.main()
