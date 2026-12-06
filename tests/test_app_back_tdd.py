"""TDD guardrails: ← leaves a bot opened from the bot list, and nothing else."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Footer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import runner as runner_module
from pr_react_bot.app import ConfirmQuitScreen, DetailScreen, PrReactBotApp, PrTable
from pr_react_bot.config import RunConfig
from pr_react_bot.models import LoopRecord, PrState
from pr_react_bot.store import Store
from tests.test_app import FakeSession, make_item, noop_forever

WIDE_TITLE = "long title that keeps going for a while" * 2


class BackToBotListTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = RunConfig("codex", "review", ["o/r"], ["me"])
        runner_patch = patch.object(
            runner_module.LoopRunner, "run_forever", new=noop_forever
        )
        runner_patch.start()
        self.addCleanup(runner_patch.stop)

    def make_app(self, items=(), can_go_back=True):
        record = LoopRecord(index=1, started_at=0.0, items=list(items))
        self.session = FakeSession(self.config, record)
        return PrReactBotApp(
            self.config,
            store=Store(Path(self.tmp.name)),
            session=self.session,
            can_go_back=can_go_back,
        )

    @staticmethod
    def get_footer_keys(app):
        return {
            footer_key.key: footer_key.description
            for footer_key in app.screen.query_one(Footer).query("FooterKey")
        }

    async def test_left_returns_to_the_bot_list(self):
        app = self.make_app([make_item(12)])
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("left")
            await pilot.pause()

        self.assertEqual(app.return_value, "back")
        self.assertTrue(self.session.is_disconnected)
        self.assertEqual(self.session.commands, [])

    async def test_footer_offers_left_back_to_the_bots(self):
        app = self.make_app([make_item(12)])
        async with app.run_test() as pilot:
            await pilot.pause()
            footer_keys = self.get_footer_keys(app)

        self.assertEqual(footer_keys.get("left"), "bots")
        self.assertEqual(footer_keys.get("enter"), "detail")

    async def test_left_does_nothing_on_a_plain_resume(self):
        app = self.make_app([make_item(12)], can_go_back=False)
        async with app.run_test() as pilot:
            await pilot.pause()
            self.assertNotIn("left", self.get_footer_keys(app))
            await pilot.press("left")
            await pilot.pause()
            self.assertTrue(app.is_running)
            app.exit()

        self.assertIsNone(app.return_value)

    async def test_the_pr_list_has_focus_so_arrows_move_its_cursor(self):
        app = self.make_app([make_item(12), make_item(15)])
        async with app.run_test() as pilot:
            await pilot.pause()
            table = app.query_one(PrTable)
            self.assertIs(app.focused, table)
            await pilot.press("down")
            await pilot.pause()
            self.assertEqual(table.cursor_row, 1)

    async def test_left_on_the_detail_screen_stays_there(self):
        app = self.make_app([make_item(12)])
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, DetailScreen)

            await pilot.press("left")
            await pilot.pause()

            self.assertIsInstance(app.screen, DetailScreen)
            self.assertTrue(app.is_running)

    async def test_left_in_the_quit_dialog_still_moves_to_no(self):
        app = self.make_app([make_item(12, state=PrState.RUNNING)])
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("q")
            await pilot.pause()
            self.assertIsInstance(app.screen, ConfirmQuitScreen)

            await pilot.press("right")
            await pilot.pause()
            await pilot.press("left")
            await pilot.pause()

            self.assertEqual(app.focused.id, "confirm-quit-no")
            self.assertTrue(app.is_running)

    async def test_left_scrolls_a_scrolled_table_back_before_leaving(self):
        app = self.make_app([make_item(12, title=WIDE_TITLE)])
        async with app.run_test(size=(40, 24)) as pilot:
            await pilot.pause()
            table = app.query_one(PrTable)
            for _ in range(2):
                table.scroll_right(animate=False)
            await pilot.pause()

            for _ in range(2):
                await pilot.press("left")
                await pilot.pause()
            self.assertTrue(app.is_running)
            self.assertEqual(table.scroll_target_x, 0)

            await pilot.press("left")
            await pilot.pause()

        self.assertEqual(app.return_value, "back")

    async def test_replaced_keeps_its_reason_for_the_bot_list(self):
        app = self.make_app()
        async with app.run_test() as pilot:
            await pilot.pause()
            app.handle_session_message(
                {
                    "type": "replaced",
                    "message": "this dashboard was replaced by a newer --resume",
                }
            )
            await pilot.pause()

        self.assertEqual(app.return_value, "replaced")
        self.assertEqual(
            app.exit_message, "this dashboard was replaced by a newer --resume"
        )


if __name__ == "__main__":
    unittest.main()
