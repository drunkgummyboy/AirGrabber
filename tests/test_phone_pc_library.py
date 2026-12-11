"""Set up my library for the desktop app (app/services/phone/pc_library.py): a fake LibrarySetup with the
service's own step models; nothing touches a folder or qBittorrent."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from app.models import PairedPhone
from app.services.library_setup import LibraryPlan, Step, StepResult, StepState, Suggestion
from app.services.phone.pc_library import PhoneLibrarySetup
from app.services.phone.server import Reply, Request
from tests.on_windows import WINDOWS_ONLY

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
HERE = "127.0.0.1"


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="This PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class FakeSetup:
    def __init__(self) -> None:
        self.runs: list[Path] = []
        self.program: list[StepState] = [StepState.WAITING, StepState.DONE]
        self.gate = asyncio.Event()  # between the first step and the rest
        self.gate.set()

    async def suggestion(self) -> Suggestion | None:
        return Suggestion(Path("D:/Media"), 500 * 1024**3)

    async def free_space(self, base: Path) -> int | None:
        return 42

    async def run(
        self, base: Path, on_step: Callable[[StepResult], object] = lambda _result: None
    ) -> list[StepResult]:
        self.runs.append(base)
        folders = StepResult(Step.FOLDERS, StepState.DONE, "The Downloads, Series and Movies folders are there.")
        on_step(folders)
        await self.gate.wait()
        program = StepResult(Step.PROGRAM, self.program.pop(0), "Close qBittorrent to finish")
        on_step(program)
        return [folders, program]

    async def program_step(self, plan: LibraryPlan) -> StepResult:
        return StepResult(Step.PROGRAM, self.program.pop(0), "qBittorrent saves its downloads in the Downloads folder.")


class LibrarySetupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.setup = FakeSetup()
        self.told: list[None] = []
        self.windows = True
        self.route = PhoneLibrarySetup(
            cast(Any, self.setup), lambda: self.told.append(None), windows=lambda: self.windows, retry_s=0
        )
        self.routes = self.route.routes()

    async def ask(self, method: str, path: str, *, query: dict[str, str] | None = None,
                  body: dict[str, Any] | None = None, peer: str = HERE, manager: bool = True) -> Reply:
        request = Request(method, path, query or {}, body or {}, phone(manager), peer_address=peer)
        return await self.routes[(method, path)](request)

    @WINDOWS_ONLY
    async def test_the_suggestion_and_free_space(self) -> None:
        body = (await self.ask("GET", "/v1/library-setup")).body
        self.assertEqual(Path(body["base"]), Path("D:/Media"))
        self.assertEqual(Path(body["folders"]["series"]), Path("D:/Media/Series"))
        self.assertEqual((body["free_bytes"], body["running"], body["steps"]), (500 * 1024**3, False, []))
        free = await self.ask("GET", "/v1/library-setup/free", query={"base": "E:\\Films"})
        self.assertEqual(free.body["free_bytes"], 42)
        self.assertEqual((await self.ask("GET", "/v1/library-setup/free", query={"base": "relative"})).status, 400)

    @WINDOWS_ONLY
    async def test_a_run_and_qbittorrents_retry(self) -> None:
        started = await self.ask("POST", "/v1/library-setup/run", body={"base": "D:\\Media"})
        self.assertEqual(started.status, 202)
        self.assertEqual(Path(started.body["base"]), Path(r"D:\Media"))  # the PC's own values (try 21)
        self.assertEqual(Path(started.body["folders"]["movies"]), Path(r"D:\Media") / "Movies")
        await self.route.jobs.wait()
        body = (await self.ask("GET", "/v1/library-setup")).body
        self.assertEqual([(one["step"], one["state"]) for one in body["steps"]],
                         [("folders", "done"), ("program", "done")])  # waited, then tried again
        self.assertFalse(body["running"])
        self.assertGreaterEqual(len(self.told), 3)
        self.assertEqual(self.setup.runs, [Path("D:\\Media")])

    @WINDOWS_ONLY
    async def test_a_finished_step_shows_while_the_run_goes_on(self) -> None:
        self.setup.gate.clear()
        self.setup.program = [StepState.DONE]
        await self.ask("POST", "/v1/library-setup/run", body={"base": "D:\\Media"})
        for _ in range(3):
            await asyncio.sleep(0)
        body = (await self.ask("GET", "/v1/library-setup")).body
        self.assertEqual([one["step"] for one in body["steps"]], ["folders"])
        self.assertTrue(body["running"])
        self.assertEqual(len(self.told), 1)  # the notice for that step
        self.setup.gate.set()
        await self.route.jobs.wait()
        body = (await self.ask("GET", "/v1/library-setup")).body
        self.assertEqual([one["step"] for one in body["steps"]], ["folders", "program"])
        self.assertFalse(body["running"])
        self.assertEqual(len(self.told), 3)  # each step, then the end

    async def test_this_pc_and_windows_only(self) -> None:
        far = await self.ask("POST", "/v1/library-setup/run", body={"base": "D:\\Media"}, peer="192.168.1.9")
        self.assertEqual((far.status, far.body["error"]), (403, "not_local"))
        self.assertEqual((await self.ask("GET", "/v1/library-setup", manager=False)).status, 403)
        self.windows = False
        self.assertEqual((await self.ask("GET", "/v1/library-setup")).status, 409)
        self.assertEqual((await self.ask("POST", "/v1/library-setup/run", body={"base": 5})).status, 409)
        self.windows = True
        self.assertEqual((await self.ask("POST", "/v1/library-setup/run", body={"base": 5})).status, 400)
        await asyncio.sleep(0)
        self.assertEqual(self.setup.runs, [])
