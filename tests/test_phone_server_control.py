"""Stopping and restarting the hidden server from the desktop app on this PC
(app/services/phone/server_control.py): offered on a Windows PC's server only, for a manager's
device asking over loopback only; the answer leaves first."""

from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from app.models import PairedPhone
from app.services.phone import server_control
from app.services.phone.server import Reply, Request
from app.services.phone.server_control import ServerControl, start_command

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="This PC", token_hash="h", profile_id=1, paired_at=NOW, manager=manager
    )


class ControlCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.ended: list[bool] = []
        self.control = ServerControl()
        patcher = mock.patch.object(server_control, "STOP_DELAY_S", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def attach_on_windows(self) -> None:
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(server_control, "in_image", return_value=False),
        ):
            self.control.attach(self.ended.append)

    async def ask(self, path: str, *, peer: str = "127.0.0.1", manager: bool = True) -> Reply:
        handler = self.control.routes()[("POST", path)]
        return await handler(Request("POST", path, {}, {}, phone(manager), peer_address=peer))


class PlayerTests(ControlCase):
    async def test_an_updates_restart_waits_for_the_player(self) -> None:
        open_now = [True]
        self.control = ServerControl(player_open=lambda: open_now[0], player_poll_s=0.01)
        self.attach_on_windows()
        with self.assertLogs(server_control.log, "INFO"):
            self.assertTrue(self.control.restart_soon())
            self.assertTrue(self.control.waits_for_player)
            self.assertTrue(self.control.restart_soon())  # a second tap: still one wait
            await asyncio.sleep(0.05)
            self.assertEqual(self.ended, [])  # someone watches a film
            open_now[0] = False
            await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [True])
        self.assertFalse(self.control.waits_for_player)

    async def test_detaching_ends_the_wait(self) -> None:
        self.control = ServerControl(player_open=lambda: True, player_poll_s=0.01)
        self.attach_on_windows()
        with self.assertLogs(server_control.log, "INFO"):
            self.control.restart_soon()
        self.control.detach()
        await asyncio.sleep(0.03)
        self.assertFalse(self.control.waits_for_player)
        self.assertEqual(self.ended, [])


class OfferedTests(ControlCase):
    async def test_only_on_a_windows_pcs_server(self) -> None:
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(server_control, "in_image", return_value=False),
        ):
            self.control.attach(self.ended.append)
        self.assertFalse(self.control.offered)
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(server_control, "in_image", return_value=True),  # the Docker image
        ):
            self.control.attach(self.ended.append)
        self.assertFalse(self.control.offered)
        self.assertIsNone(self.control.hello())
        reply = await self.ask("/v1/server/stop")
        self.assertEqual(reply.status, 409)
        self.attach_on_windows()
        self.assertTrue(self.control.offered)
        # Offered, but how to start it again never travels (the registry's ServerStart has it).
        self.assertEqual(self.control.hello(), {})
        self.control.detach()
        self.assertFalse(self.control.offered)

    def test_the_start_command(self) -> None:
        command = start_command(Path(r"C:\Users\Alex\AppData\Local\Programs\AirGrabber"),
                                Path(sys.executable))
        self.assertEqual(
            command["arguments"],
            [r"C:\Users\Alex\AppData\Local\Programs\AirGrabber\main.py", "--server"],
        )
        self.assertTrue(command["program"].lower().endswith(("pythonw.exe", "python.exe", "python")))


class EndTests(ControlCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.attach_on_windows()

    async def test_stop_and_restart_answer_first(self) -> None:
        reply = await self.ask("/v1/server/stop")
        self.assertEqual((reply.status, reply.body), (202, {}))
        self.assertEqual(self.ended, [])  # not before the answer has left
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [False])
        await self.ask("/v1/server/restart", peer="::1")
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [False, True])

    async def test_from_anywhere_else_not_local(self) -> None:
        for peer in ("192.168.1.30", "100.64.0.7", ""):
            with self.subTest(peer=peer):
                reply = await self.ask("/v1/server/stop", peer=peer)
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_local"))
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [])

    async def test_a_manager_only(self) -> None:
        reply = await self.ask("/v1/server/restart", manager=False)
        self.assertEqual(reply.status, 403)
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [])


class RetireTests(ControlCase):
    """`POST /v1/server/retire` (the one Windows app, contract 2026-12-31 §4): this PC's server leaves for good, never in
    the middle of a move, and says what it is busy with."""

    busy: list[str]

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.busy = []
        self.control = ServerControl(busy_with=lambda: list(self.busy))
        self.attach_on_windows()

    async def test_it_leaves_after_answering_and_never_restarts(self) -> None:
        reply = await self.ask("/v1/server/retire")
        self.assertEqual((reply.status, reply.body), (202, {"stopping": True}))
        self.assertEqual(self.ended, [])  # the answer leaves first
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [False])  # False: no restart

    async def test_not_in_the_middle_of_a_move(self) -> None:
        self.busy = ["move", "sort"]
        reply = await self.ask("/v1/server/retire")
        self.assertEqual(reply.status, 409)
        self.assertEqual((reply.body["error"], reply.body["busy"]), ("busy", ["move", "sort"]))
        self.assertTrue(reply.body["message"])
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [])  # nothing was changed
        self.busy = []
        self.assertEqual((await self.ask("/v1/server/retire")).status, 202)  # asked again later

    async def test_only_this_pc_and_only_a_manager(self) -> None:
        for peer in ("192.168.1.30", "100.64.0.7", ""):
            with self.subTest(peer=peer):
                reply = await self.ask("/v1/server/retire", peer=peer)
                self.assertEqual((reply.status, reply.body["error"]), (403, "not_local"))
        self.assertEqual((await self.ask("/v1/server/retire", manager=False)).status, 403)
        await asyncio.sleep(0.05)
        self.assertEqual(self.ended, [])

    async def test_where_no_hidden_server_runs_there_is_nothing_to_stop(self) -> None:
        self.control.detach()
        reply = await self.ask("/v1/server/retire")
        self.assertEqual((reply.status, reply.body["error"]), (409, "failed"))
        self.assertIsNone(self.control.retire_hello())

    async def test_hello_says_it_is_offered(self) -> None:
        self.assertEqual(self.control.retire_hello(), {})

    async def test_nothing_is_logged_beyond_the_fact(self) -> None:
        self.busy = ["move"]
        with self.assertLogs(server_control.log, "INFO") as logs:
            await self.ask("/v1/server/retire")
            self.busy = []
            await self.ask("/v1/server/retire")
        text = "\n".join(logs.output)
        self.assertNotIn("127.0.0.1", text)

    async def test_the_default_is_never_busy(self) -> None:
        plain = ServerControl()
        self.assertEqual(plain.busy(), [])


class ServerModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_server_attaches_it_while_it_runs(self) -> None:
        import inspect

        from app import server_mode

        source = inspect.getsource(server_mode.ServerMode.run)
        self.assertIn("services.server_control.attach(", source)
        self.assertIn("services.server_control.detach()", source)


if __name__ == "__main__":
    unittest.main()
