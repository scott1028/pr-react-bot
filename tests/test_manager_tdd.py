"""TDD guardrails: the bot list (-a) shows every live daemon and opens the chosen one."""

import asyncio
import sys
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import manager
from pr_react_bot.config import RunConfig
from pr_react_bot.daemon import PROTOCOL_VERSION, RuntimeMetadata
from pr_react_bot.manager import BotManagerApp, BotTable
from pr_react_bot.models import LoopRecord, PrState
from tests.test_app import make_item

HOME = str(Path.home())


def make_metadata(cwd, run_id="run-1", ai_cli="codex", started_at=None):
    config = RunConfig(ai_cli, "review", repos=["o/r"], authors=["me"])
    return RuntimeMetadata(
        protocol_version=PROTOCOL_VERSION,
        run_id=run_id,
        pid=1234,
        cwd=cwd,
        socket_path=f"/tmp/{run_id}.sock",
        started_at=time.time() - 125 if started_at is None else started_at,
        config=asdict(config),
    )


def make_snapshot(status="Loop #3 · running", items=(), **fields):
    record = LoopRecord(index=3, started_at=0.0, items=list(items))
    snapshot = {
        "type": "snapshot",
        "record": record.to_dict(),
        "status": status,
        "paused": False,
        "next_run_at": None,
        "blocked_until": None,
    }
    snapshot.update(fields)
    return snapshot


class BotListTest(unittest.IsolatedAsyncioTestCase):
    def show(self, *bots):
        """Serve `bots` as (metadata, snapshot) pairs to the list's poll."""
        snapshots = {metadata.run_id: snapshot for metadata, snapshot in bots}

        async def get_snapshot(metadata, timeout=1.0):
            return snapshots[metadata.run_id]

        for name, kwargs in (
            ("get_live_workspaces", {"return_value": [m for m, _s in bots]}),
            ("get_status_snapshot", {"new": get_snapshot}),
        ):
            patcher = patch.object(manager, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def wait_for_rows(self, app, pilot, count):
        table = app.query_one(BotTable)
        for _ in range(50):
            await pilot.pause()
            if table.row_count == count:
                return table
            await asyncio.sleep(0.01)
        self.fail(f"bot list never showed {count} rows")

    @staticmethod
    def get_plain_row(table, row_index):
        return [str(getattr(cell, "plain", cell)) for cell in table.get_row_at(row_index)]

    async def test_rows_show_each_bots_directory_cli_status_and_progress(self):
        running = make_snapshot(
            items=[
                make_item(1, state=PrState.DONE),
                make_item(2, state=PrState.RUNNING),
                make_item(3),
            ]
        )
        self.show(
            (make_metadata(f"{HOME}/work/front", "run-1"), running),
            (make_metadata("/srv/back", "run-2", ai_cli="claude"), None),
        )
        app = BotManagerApp()
        async with app.run_test(size=(160, 24)) as pilot:
            table = await self.wait_for_rows(app, pilot, 2)
            first = self.get_plain_row(table, 0)
            second = self.get_plain_row(table, 1)

        self.assertEqual(first[:5], ["1", "~/work/front", "codex", "Loop #3 · running", "1/3 · 1 running"])
        self.assertEqual(first[5], "2m05s")
        self.assertIn("o/r", first[6])
        # A daemon that answers no status request still lists, with no live numbers.
        self.assertEqual(second[:5], ["2", "/srv/back", "claude", "-", "-"])

    async def test_enter_opens_the_highlighted_bot(self):
        self.show(
            (make_metadata("/w/a", "run-1"), make_snapshot()),
            (make_metadata("/w/b", "run-2"), make_snapshot()),
        )
        app = BotManagerApp()
        async with app.run_test() as pilot:
            await self.wait_for_rows(app, pilot, 2)
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()

        self.assertEqual(app.return_value, "/w/b")

    async def test_q_leaves_without_opening_a_bot(self):
        self.show((make_metadata("/w/a"), make_snapshot()))
        app = BotManagerApp()
        async with app.run_test() as pilot:
            await self.wait_for_rows(app, pilot, 1)
            await pilot.press("q")
            await pilot.pause()

        self.assertFalse(app.is_running)
        self.assertIsNone(app.return_value)

    async def test_the_last_opened_bot_keeps_the_cursor_and_the_notice_shows(self):
        self.show(
            (make_metadata("/w/a", "run-1"), make_snapshot()),
            (make_metadata("/w/b", "run-2"), make_snapshot()),
        )
        app = BotManagerApp(
            selected_cwd="/w/b",
            notice=("connection to background daemon closed", "error"),
        )
        async with app.run_test() as pilot:
            table = await self.wait_for_rows(app, pilot, 2)
            cursor_row = table.cursor_row
            toasts = [str(notification.message) for notification in app._notifications]

        self.assertEqual(cursor_row, 1)
        self.assertIn("connection to background daemon closed", toasts)

    async def test_a_stopped_bot_is_left_out_while_its_daemon_winds_down(self):
        self.show(
            (make_metadata("/w/a", "run-1"), make_snapshot()),
            (make_metadata("/w/b", "run-2"), make_snapshot()),
        )
        app = BotManagerApp(hidden_run_ids=frozenset({"run-1"}))
        async with app.run_test() as pilot:
            table = await self.wait_for_rows(app, pilot, 1)
            row = self.get_plain_row(table, 0)

        self.assertEqual(row[1], "/w/b")

    async def test_no_bot_shows_how_to_start_one(self):
        self.show()
        app = BotManagerApp()
        async with app.run_test() as pilot:
            for _ in range(5):
                await pilot.pause()
            empty = app.query_one("#empty")
            is_shown = empty.display
            text = str(empty.content)

        self.assertTrue(is_shown)
        self.assertIn("no live background daemon found", text)

    async def test_a_markup_like_directory_renders_literally(self):
        self.show((make_metadata("/w/[b]x[/b]"), make_snapshot(status="[red]x")))
        app = BotManagerApp()
        async with app.run_test(size=(160, 24)) as pilot:
            table = await self.wait_for_rows(app, pilot, 1)
            row = self.get_plain_row(table, 0)

        self.assertEqual(row[1], "/w/[b]x[/b]")
        self.assertEqual(row[3], "[red]x")

    async def test_the_cursor_follows_its_bot_when_the_rows_reorder(self):
        bot_a = (make_metadata("/w/a", "run-1"), make_snapshot())
        bot_b = (make_metadata("/w/b", "run-2"), make_snapshot())
        self.show(bot_a, bot_b)
        app = BotManagerApp()
        async with app.run_test() as pilot:
            table = await self.wait_for_rows(app, pilot, 2)
            await pilot.press("down")
            await pilot.pause()

            app.show_bots([bot_b, bot_a])
            await pilot.pause()
            cursor_row = table.cursor_row

        self.assertEqual(cursor_row, 0)


class StatusTextTest(unittest.TestCase):
    def test_blocked_paused_and_countdown_follow_the_status(self):
        now = 1000.0
        cases = (
            (make_snapshot(status="Loop #7 · finished", next_run_at=now + 125), "Loop #7 · finished · next in 2m05s"),
            (make_snapshot(blocked_until=now + 30, next_run_at=now + 999), "Loop #3 · running · blocked · retry in 30s"),
            (make_snapshot(paused=True), "Loop #3 · running · paused"),
            (None, "-"),
        )
        for snapshot, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(manager.get_status_text(snapshot, now).plain, expected)

    def test_progress_without_a_record_is_a_dash(self):
        self.assertEqual(manager.get_progress_text(make_snapshot()), "0/0")
        self.assertEqual(manager.get_progress_text(make_snapshot(record=None)), "-")
        self.assertEqual(manager.get_progress_text(None), "-")


if __name__ == "__main__":
    unittest.main()
