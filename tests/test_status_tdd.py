"""TDD guardrails: a one-shot status request reads a snapshot without taking over."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_react_bot import daemon
from pr_react_bot.client import get_status_snapshot
from pr_react_bot.config import RunConfig
from pr_react_bot.daemon import PROTOCOL_VERSION, RuntimeMetadata
from pr_react_bot.runner import LoopRunner
from pr_react_bot.server import SessionServer
from pr_react_bot.store import Store
from tests import runtime_isolation
from tests.test_server import FakeRunner


def setUpModule() -> None:
    runtime_isolation.setUpModule()


def tearDownModule() -> None:
    runtime_isolation.tearDownModule()


def make_metadata(socket_path: Path, config: RunConfig) -> RuntimeMetadata:
    return RuntimeMetadata(
        protocol_version=PROTOCOL_VERSION,
        run_id="run-123",
        pid=os.getpid(),
        cwd=str(Path.cwd().resolve()),
        socket_path=str(socket_path),
        started_at=123.5,
        config=asdict(config),
    )


class StatusRequestTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        base_path = Path(temporary_directory.name)
        self.config = RunConfig("codex", "review", repos=["o/r"], authors=["me"])
        self.socket_path = base_path / "session.sock"
        self.store = Store(base_path / "state")
        self.session_server = SessionServer(
            self.config,
            self.store,
            str(Path.cwd().resolve()),
            self.socket_path,
            "run-123",
        )
        self.fake_runner = FakeRunner(self.session_server.emit_runner_event)
        self.session_server.runner = cast(LoopRunner, self.fake_runner)
        self.session_server.status = "Loop #4 · running"
        self.session_server._event_loop = asyncio.get_running_loop()
        self.session_server._server = await asyncio.start_unix_server(
            self.session_server._handle_client, path=str(self.socket_path)
        )
        self.store.prepare()
        self.session_server._write_runtime_metadata()
        self.writers = []
        self.addAsyncCleanup(self.cleanup_session)

    async def cleanup_session(self):
        for writer in self.writers:
            writer.close()
            with suppress(ConnectionError, OSError):
                await writer.wait_closed()
        await self.session_server._shutdown()
        await asyncio.sleep(0)

    async def open_and_send(self, message: dict):
        reader, writer = await asyncio.open_unix_connection(str(self.socket_path))
        self.writers.append(writer)
        writer.write(daemon.encode_message(message))
        await writer.drain()
        return reader, writer

    async def read_message(self, reader):
        line = await asyncio.wait_for(reader.readline(), timeout=1)
        self.assertTrue(line, "connection closed before a message arrived")
        return json.loads(line)

    async def test_status_replies_one_snapshot_then_closes(self):
        reader, _writer = await self.open_and_send(
            {"type": "status", "protocol_version": PROTOCOL_VERSION}
        )

        snapshot = await self.read_message(reader)

        self.assertEqual(snapshot["type"], "snapshot")
        self.assertEqual(snapshot["status"], "Loop #4 · running")
        self.assertEqual(snapshot["record"], self.fake_runner.record.to_dict())
        self.assertEqual(await asyncio.wait_for(reader.readline(), timeout=1), b"")

    async def test_status_leaves_the_attached_dashboard_attached(self):
        attached_reader, attached_writer = await self.open_and_send(
            {
                "type": "attach",
                "protocol_version": PROTOCOL_VERSION,
                "run_id": "run-123",
                "cwd": str(Path.cwd().resolve()),
            }
        )
        await self.read_message(attached_reader)

        snapshot = await get_status_snapshot(
            make_metadata(self.socket_path, self.config)
        )
        attached_writer.write(
            daemon.encode_message({"type": "command", "action": "run_now"})
        )
        await attached_writer.drain()

        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["type"], "snapshot")
        # The next message is the run_now snapshot, not `replaced`.
        self.assertEqual((await self.read_message(attached_reader))["type"], "snapshot")
        self.assertEqual(self.fake_runner.commands, [("run_now", None)])

    async def test_get_status_snapshot_reads_a_snapshot_over_64kib(self):
        self.fake_runner.record.items[0].error = "x" * 70_000

        snapshot = await get_status_snapshot(
            make_metadata(self.socket_path, self.config)
        )

        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["record"]["items"][0]["error"], "x" * 70_000)


class StatusFailureTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.socket_path = Path(temporary_directory.name) / "stub.sock"
        self.metadata = make_metadata(self.socket_path, RunConfig("codex", "review"))

    async def serve(self, handle_client):
        stub_server = await asyncio.start_unix_server(
            handle_client, path=str(self.socket_path)
        )
        self.addAsyncCleanup(stub_server.wait_closed)
        self.addCleanup(stub_server.close)

    async def test_a_daemon_that_refuses_status_gives_none(self):
        async def refuse(reader, writer):
            await reader.readline()
            writer.write(
                daemon.encode_message(
                    {
                        "type": "error",
                        "message": "first message must be attach",
                        "fatal": True,
                    }
                )
            )
            await writer.drain()
            writer.close()

        await self.serve(refuse)

        self.assertIsNone(await get_status_snapshot(self.metadata))

    async def test_a_daemon_that_never_answers_gives_none(self):
        hang = asyncio.Event()

        async def stall(reader, writer):
            await hang.wait()
            writer.close()

        await self.serve(stall)
        self.addCleanup(hang.set)

        self.assertIsNone(await get_status_snapshot(self.metadata, timeout=0.1))

    async def test_a_missing_socket_gives_none(self):
        self.assertIsNone(await get_status_snapshot(self.metadata))


if __name__ == "__main__":
    unittest.main()
