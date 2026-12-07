""""Send to the developer…" for the desktop app (app/services/phone/report_send.py): a fake ReportDrop; nothing is
built, sealed or uploaded, and Explorer is a fake."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.models import PairedPhone
from app.services.phone.report_send import PhoneReportSend
from app.services.phone.server import Reply, Request
from app.services.report_drop import ReportDropError

NOW = datetime(2026, 12, 2, 21, 0, tzinfo=UTC)
HERE = "127.0.0.1"


def device(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="d1", name="This PC", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class FakeDrop:
    def __init__(self, folder: Path) -> None:
        self.problem: str | None = None
        self.error: str | None = None
        self.sent = 0
        self.notes: list[str] = []
        self.from_apps: list[Mapping[str, Any] | None] = []
        self.receiving = False
        self.reports_folder = folder / "reports"
        self.gate: asyncio.Event | None = None
        self.at_once = 0
        self.most_at_once = 0

    def cannot_send(self) -> str | None:
        return self.problem

    async def send(self, note: str = "", *, from_app: Mapping[str, Any] | None = None) -> None:
        self.notes.append(note)
        self.from_apps.append(from_app)
        self.at_once += 1
        self.most_at_once = max(self.most_at_once, self.at_once)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise ReportDropError(self.error)
            self.sent += 1
        finally:
            self.at_once -= 1


class ReportSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.drop = FakeDrop(Path(folder.name))
        self.opened: list[Path] = []
        self.windows = True
        self.open_error: OSError | None = None

        def opener(path: Path) -> None:
            if self.open_error is not None:
                raise self.open_error
            self.opened.append(path)

        self.routes = PhoneReportSend(self.drop, windows=lambda: self.windows, opener=opener).routes()

    async def ask(
        self,
        method: str,
        path: str,
        *,
        manager: bool = True,
        peer: str = HERE,
        body: dict[str, object] | None = None,
    ) -> Reply:
        request = Request(method, path, {}, body or {}, device(manager), peer_address=peer)
        reply = await self.routes[(method, path)](request)
        json.dumps(reply.body)
        return reply

    async def test_what_this_pc_can_do(self) -> None:
        reply = await self.ask("GET", "/v1/report/drop", manager=False)
        self.assertEqual(reply.body, {"can_send": True, "problem": None, "receiving": False})
        self.drop.problem, self.drop.receiving = "Needs a package.", True
        reply = await self.ask("GET", "/v1/report/drop")
        self.assertEqual(reply.body, {"can_send": False, "problem": "Needs a package.", "receiving": True})

    async def test_sending(self) -> None:
        reply = await self.ask("POST", "/v1/report/send")
        self.assertEqual((reply.status, reply.body), (200, {"sent": True}))
        self.assertEqual(self.drop.sent, 1)

    async def test_the_optional_note_goes_with_the_report(self) -> None:
        await self.ask("POST", "/v1/report/send")
        await self.ask("POST", "/v1/report/send", body={"note": None})
        reply = await self.ask("POST", "/v1/report/send", body={"note": "Play stops."})
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.drop.notes, ["", "", "Play stops."])
        longest = await self.ask("POST", "/v1/report/send", body={"note": "x" * 2000})
        self.assertEqual(longest.status, 200)

    async def test_a_note_that_is_no_text_or_too_long_is_refused(self) -> None:
        for note in (5, ["a"], {"a": 1}, True, "x" * 2001):
            reply = await self.ask("POST", "/v1/report/send", body={"note": note})
            self.assertEqual((reply.status, reply.body["error"]), (400, "bad_request"), note)
        self.assertEqual(self.drop.notes, [])  # nothing was sent

    async def test_the_note_is_never_logged(self) -> None:
        with self.assertLogs("app", "INFO") as logs:
            await self.ask("POST", "/v1/report/send", body={"note": "secret words about the player"})
        self.assertNotIn("secret words", "\n".join(logs.output))

    async def test_the_apps_health_goes_along_cleaned(self) -> None:
        await self.ask(
            "POST",
            "/v1/report/send",
            body={"app_health": {"app": "windows", "version": "42", "title": "A private title"}},
        )
        await self.ask("POST", "/v1/report/send", body={"app_health": "not an object"})
        await self.ask("POST", "/v1/report/send")

        self.assertEqual(self.drop.from_apps, [{"app": "windows", "version": "42"}, None, None])
        self.assertEqual(self.drop.sent, 3)  # a health that doesn't fit never refuses a report

    async def test_what_cant_be_sent_says_why(self) -> None:
        self.drop.problem = "Sending isn't set up."
        reply = await self.ask("POST", "/v1/report/send")
        self.assertEqual((reply.status, reply.body), (409, {"error": "cannot_send", "message": "Sending isn't set up."}))
        self.drop.problem, self.drop.error = None, "The report couldn't be sent."
        reply = await self.ask("POST", "/v1/report/send")
        self.assertEqual((reply.status, reply.body["error"], reply.body["message"]),
                         (502, "failed", "The report couldn't be sent."))
        self.assertEqual(self.drop.sent, 0)

    async def test_a_managers_and_one_at_a_time(self) -> None:
        reply = await self.ask("POST", "/v1/report/send", manager=False)
        self.assertEqual((reply.status, reply.body["error"]), (403, "not_manager"))
        self.drop.gate = asyncio.Event()
        both = asyncio.gather(self.ask("POST", "/v1/report/send"), self.ask("POST", "/v1/report/send"))
        await asyncio.sleep(0.01)
        self.drop.gate.set()
        self.assertEqual([one.status for one in await both], [200, 200])
        self.assertEqual((self.drop.sent, self.drop.most_at_once), (2, 1))

    async def test_the_reports_folder_opens_on_the_developers_pc_only(self) -> None:
        nothing = await self.ask("POST", "/v1/report/received/open")
        self.assertEqual((nothing.status, nothing.body["error"]), (404, "not_found"))
        self.drop.receiving = True
        opened = await self.ask("POST", "/v1/report/received/open")
        self.assertEqual(opened.status, 204)
        self.assertEqual(self.opened, [self.drop.reports_folder])
        self.assertTrue(self.drop.reports_folder.is_dir())
        self.open_error = OSError("no explorer")
        failed = await self.ask("POST", "/v1/report/received/open")
        self.assertEqual((failed.status, failed.body["error"]), (409, "failed"))

    async def test_the_folder_from_this_pc_and_windows_only(self) -> None:
        self.drop.receiving = True
        far = await self.ask("POST", "/v1/report/received/open", peer="192.168.1.9")
        self.assertEqual((far.status, far.body["error"]), (403, "not_local"))
        viewer = await self.ask("POST", "/v1/report/received/open", manager=False)
        self.assertEqual(viewer.status, 403)
        self.windows = False
        elsewhere = await self.ask("POST", "/v1/report/received/open")
        self.assertEqual((elsewhere.status, elsewhere.body["error"]), (409, "failed"))
        self.assertEqual(self.opened, [])

    async def test_the_log_never_holds_a_path(self) -> None:
        self.drop.receiving = True
        with self.assertLogs("app", "INFO") as logs:
            await self.ask("POST", "/v1/report/send")
            self.open_error = OSError(str(self.drop.reports_folder))
            await self.ask("POST", "/v1/report/received/open")
        self.assertNotIn(str(self.drop.reports_folder.parent), "\n".join(logs.output))


class NoticeTests(unittest.TestCase):
    def test_report_received_reaches_the_devices_events(self) -> None:
        from app.services.notices import Notices

        notices = Notices()
        notices.post("report_received", count=2)  # as app/services/__init__.py's when_received does
        [notice] = notices.after(0)
        event = notice.as_json()
        self.assertEqual((event["kind"], event["count"]), ("report_received", 2))  # /v1/events' shape
