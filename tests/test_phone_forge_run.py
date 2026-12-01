"""MediaForge's progress dock for the desktop app (app/services/phone/forge_run.py): the real RunProgress, a
fake Forge runtime; the notice's throttle with a fake clock."""

from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from app.forge.core.run_progress import AUTO, PAGE, RunProgress
from app.models import PairedPhone
from app.services.notices import Notices
from app.services.phone.forge_run import NoticeThrottle, PhoneForgeRun
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class RunCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.progress = RunProgress()
        self.runtime = SimpleNamespace(services=SimpleNamespace(run_progress=self.progress))
        self.routes = PhoneForgeRun(self.runtime).routes()  # type: ignore[arg-type]

    async def call(self, method: str, path: str, manager: bool = True) -> Reply:
        return await self.routes[(method, path)](Request(method, path, {}, {}, phone(manager)))


class RunTests(RunCase):
    async def test_nothing_runs(self) -> None:
        reply = await self.call("GET", "/v1/forge/run")
        self.assertEqual(reply.body, {"active": False, "text": "", "fraction": None, "can_cancel": False})

    async def test_what_the_dock_says(self) -> None:
        self.progress.report("Renaming 2 of 5 · Dune", 0.4, source=AUTO)
        reply = await self.call("GET", "/v1/forge/run")
        self.assertEqual(
            reply.body, {"active": True, "text": "Renaming 2 of 5 · Dune", "fraction": 0.4, "can_cancel": False}
        )
        self.progress.idle(AUTO)
        self.assertFalse((await self.call("GET", "/v1/forge/run")).body["active"])

    async def test_cancel_does_what_the_docks_cancel_does(self) -> None:
        stopped: list[bool] = []

        def cancel() -> None:
            stopped.append(True)
            self.progress.idle(PAGE)

        self.progress.report("Renaming 1 of 2", 0.0, source=PAGE, cancel=cancel)
        self.assertTrue((await self.call("GET", "/v1/forge/run")).body["can_cancel"])
        reply = await self.call("POST", "/v1/forge/run/cancel")
        self.assertEqual(stopped, [True])
        self.assertEqual((reply.body["cancelled"], reply.body["active"]), (True, False))

    async def test_a_run_without_cancel_isnt_stopped(self) -> None:
        self.progress.report("Renaming 1 of 2", 0.0, source=AUTO)
        reply = await self.call("POST", "/v1/forge/run/cancel")
        self.assertEqual((reply.body["cancelled"], reply.body["active"]), (False, True))

    async def test_before_forge_runs_and_managers_only(self) -> None:
        self.assertEqual((await self.call("GET", "/v1/forge/run", manager=False)).status, 403)
        self.runtime.services = None
        self.assertFalse((await self.call("GET", "/v1/forge/run")).body["active"])
        self.assertFalse((await self.call("POST", "/v1/forge/run/cancel")).body["cancelled"])

    async def test_the_text_is_never_logged(self) -> None:
        self.progress.report("Renaming 1 of 1 · Dune", 0.0, source=PAGE, cancel=lambda: None)
        with self.assertLogs("app.services.phone.forge_run", "INFO") as logs:
            await self.call("POST", "/v1/forge/run/cancel")
        self.assertNotIn("Dune", "\n".join(logs.output))


class ThrottleTests(unittest.IsolatedAsyncioTestCase):
    async def test_at_most_one_a_second_and_the_last_always_told(self) -> None:
        now = [100.0]
        posted: list[float] = []
        throttle = NoticeThrottle(lambda: posted.append(now[0]), every_s=0.05, clock=lambda: now[0])
        self.addCleanup(throttle.close)
        throttle.changed()  # the first at once
        self.assertEqual(len(posted), 1)
        for _ in range(10):
            throttle.changed()  # inside the window: one more, at its end
        self.assertEqual(len(posted), 1)
        now[0] += 0.05
        await asyncio.sleep(0.1)
        self.assertEqual(len(posted), 2)
        now[0] += 1.0
        throttle.changed()  # long after: at once again
        self.assertEqual(len(posted), 3)

    async def test_wired_to_run_progress_and_the_notices(self) -> None:
        notices = Notices()
        progress = RunProgress()
        throttle = NoticeThrottle(notices.post_forge_run)
        self.addCleanup(throttle.close)
        progress.subscribe(throttle.changed)
        progress.report("Renaming 1 of 1", 0.0, source=AUTO)
        (notice,) = notices.after(0)
        self.assertEqual((notice.kind, notice.values), ("forge_run", {}))
