"""TDD guardrails: scrolling the bot list (-a) sideways keeps # and Directory in place."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import manager
from pr_react_bot.manager import BotManagerApp, BotTable
from tests.test_manager_tdd import HOME, make_metadata, make_snapshot

# Wider than the 60-column test terminal, so the table can scroll sideways.
LONG_STATUS = "Loop #3 · running · waiting on a long list of pull requests"


class BotListPinTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        metadata = make_metadata(f"{HOME}/w/alpha")
        snapshot = make_snapshot(status=LONG_STATUS)
        self.bots = [(metadata, snapshot)]

        async def get_snapshot(metadata, timeout=1.0):
            return snapshot

        patch.object(manager, "get_live_workspaces", return_value=[metadata]).start()
        patch.object(manager, "get_status_snapshot", new=get_snapshot).start()
        self.addCleanup(patch.stopall)

    async def wait_for_rows(self, app, pilot):
        table = app.query_one(BotTable)
        for _ in range(50):
            await pilot.pause()
            if table.row_count and table.max_scroll_x:
                return table
            await asyncio.sleep(0.01)
        self.fail("bot list never showed a row wider than the terminal")

    async def test_scrolled_right_rows_keep_index_and_directory(self):
        app = BotManagerApp()
        async with app.run_test(size=(60, 14)) as pilot:
            table = await self.wait_for_rows(app, pilot)
            table.scroll_to(x=table.max_scroll_x, animate=False, immediate=True)
            await pilot.pause()

            self.assertGreater(table.scroll_x, 0)
            self.assertEqual(table.render_line(0).text.split()[:2], ["#", "Directory"])
            self.assertEqual(table.render_line(1).text.split()[:2], ["1", "~/w/alpha"])

    async def test_poll_keeps_horizontal_scroll(self):
        app = BotManagerApp()
        async with app.run_test(size=(60, 14)) as pilot:
            table = await self.wait_for_rows(app, pilot)
            table.scroll_to(x=table.max_scroll_x, animate=False, immediate=True)
            scroll_x = table.scroll_x
            # What every poll does: rebuild the rows from fresh snapshots.
            app.show_bots(self.bots)
            await pilot.pause()

            self.assertGreater(scroll_x, 0)
            self.assertEqual(table.scroll_x, scroll_x)


if __name__ == "__main__":
    unittest.main()
