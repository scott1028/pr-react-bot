"""The bot list (-a): every live daemon this user runs; enter opens one.

Live numbers come from a one-shot status request per daemon, which never
replaces a dashboard attached to it elsewhere.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Static

from .app import get_scope_text
from .client import get_status_snapshot
from .config import RunConfig
from .daemon import RuntimeMetadata, get_live_workspaces
from .models import LoopRecord, PrState
from .stats import format_duration

POLL_INTERVAL_SEC = 2.0

# Column label, key, and fixed width; None width means the column fits its content.
BOT_COLUMNS = [
    ("#", "index", 3),
    ("Directory", "cwd", None),
    ("AI CLI", "ai_cli", None),
    ("Status", "status", None),
    ("Progress", "progress", None),
    ("Up", "up", None),
    ("Scope", "scope", None),
]


class BotTable(DataTable):
    # Stock enter is hidden; this one says what it does in the footer.
    BINDINGS = [Binding("enter", "select_cursor", "open")]


def get_status_text(snapshot: dict | None, now: float) -> Text:
    """The daemon's status, then its countdown and pause; "-" without a snapshot."""
    if snapshot is None:
        return Text("-")
    parts = [str(snapshot.get("status", "-"))]
    blocked_until = snapshot.get("blocked_until")
    next_run_at = snapshot.get("next_run_at")
    if blocked_until is not None:
        retry_in = format_duration(max(0.0, blocked_until - now))
        parts.append(f"blocked · retry in {retry_in}")
    elif next_run_at is not None:
        parts.append(f"next in {format_duration(max(0.0, next_run_at - now))}")
    if snapshot.get("paused"):
        parts.append("paused")
    # A Text is never parsed; the status is the daemon's, not markup.
    return Text(" · ".join(parts))


def get_progress_text(snapshot: dict | None) -> str:
    """Settled/total PRs of the current loop, plus how many run right now."""
    try:
        record = LoopRecord.from_dict(snapshot["record"])
    except (KeyError, TypeError, ValueError):
        return "-"
    progress = f"{record.settled_count}/{len(record.items)}"
    running_count = record.count_state(PrState.RUNNING)
    return f"{progress} · {running_count} running" if running_count else progress


def get_bot_row_cells(
    index: int, metadata: RuntimeMetadata, snapshot: dict | None, now: float
) -> list:
    """The cells of one bot row, in BOT_COLUMNS order."""
    home = str(Path.home())
    cwd = metadata.cwd
    if cwd == home or cwd.startswith(home + "/"):
        cwd = "~" + cwd[len(home) :]
    # get_live_workspaces has already checked this config builds.
    config = RunConfig(**metadata.config)
    return [
        str(index),
        # A str cell is parsed as markup; a path and a CLI name are not ours to parse.
        Text(cwd),
        Text(config.ai_cli),
        get_status_text(snapshot, now),
        get_progress_text(snapshot),
        format_duration(now - metadata.started_at),
        Text(get_scope_text(config)),
    ]


class BotManagerApp(App):
    CSS = """
    BotTable {
        height: 1fr;
    }
    #empty {
        padding: 1 2;
        display: none;
    }
    """

    BINDINGS = [Binding("q", "quit", "quit")]

    TITLE = "PR-React-Bot · bots"

    def __init__(
        self,
        selected_cwd: str | None = None,
        notice: tuple[str, str] | None = None,
        hidden_run_ids: frozenset[str] = frozenset(),
    ):
        super().__init__()
        # The bot last opened, so coming back lands on its row.
        self.selected_cwd = selected_cwd
        # (message, severity) left by the bot dashboard that just closed.
        self.notice = notice
        # Bots stopped with q: their daemon still answers while it winds down.
        self.hidden_run_ids = hidden_run_ids

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(
            "no live background daemon found; start one with pr-react-bot <ai_cli> ...",
            id="empty",
        )
        # The # and Directory columns stay put while the rest scroll sideways.
        yield BotTable(
            id="bot-table", cursor_type="row", zebra_stripes=True, fixed_columns=2
        )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(BotTable).focus()
        if self.notice is not None:
            message, severity = self.notice
            self.notify(message, severity=severity, timeout=10, markup=False)
        self.run_worker(self.poll_bots(), name="poll-bots")

    async def poll_bots(self) -> None:
        while True:
            # /proc is read off the event loop, so the list keeps responding.
            workspaces = [
                metadata
                for metadata in await asyncio.to_thread(get_live_workspaces)
                if metadata.run_id not in self.hidden_run_ids
            ]
            snapshots = await asyncio.gather(
                *(get_status_snapshot(metadata) for metadata in workspaces)
            )
            self.show_bots(list(zip(workspaces, snapshots)))
            await asyncio.sleep(POLL_INTERVAL_SEC)

    def show_bots(self, bots: list[tuple[RuntimeMetadata, dict | None]]) -> None:
        """Rebuild the rows; the cursor stays on its bot, not on its row number."""
        table = self.query_one(BotTable)
        cursor_cwd = (
            table.ordered_rows[table.cursor_row].key.value
            if table.row_count
            else self.selected_cwd
        )
        # clear() scrolls back to the left edge.
        scroll_x = table.scroll_x
        # Columns too: re-adding them is what lets a column shrink again.
        table.clear(columns=True)
        for label, key, width in BOT_COLUMNS:
            table.add_column(label, key=key, width=width)
        now = time.time()
        for index, (metadata, snapshot) in enumerate(bots, start=1):
            table.add_row(
                *get_bot_row_cells(index, metadata, snapshot, now), key=metadata.cwd
            )
        # Now, not after a refresh, so no frame is drawn at the left edge.
        table.scroll_to(x=scroll_x, animate=False, immediate=True)
        cwds = [metadata.cwd for metadata, _snapshot in bots]
        if cursor_cwd in cwds:
            table.move_cursor(row=cwds.index(cursor_cwd))
        self.query_one("#empty", Static).display = not bots

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.exit(str(event.row_key.value))
