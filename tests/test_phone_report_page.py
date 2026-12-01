"""The problem report from the app (`GET /v1/report`, app/services/phone/report_page.py): the PC's
own report zip (logs and about.txt only), for a manager's device; nothing is kept afterwards."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from app.models import PairedPhone
from app.services.phone.report_page import PhoneReport
from app.services.phone.server import DataReply, Reply, Request

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def phone(manager: bool = True) -> PairedPhone:
    return PairedPhone(id="dev1", name="Tablet", token_hash="h", profile_id=1, paired_at=NOW,
                       manager=manager)


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        self.logs = self.data / "logs"
        self.logs.mkdir()
        (self.logs / "airgrabber.log").write_text("2026-11-30 started\n", encoding="utf-8")
        (self.logs / "install.log").write_text("installed\n", encoding="utf-8")
        (self.data / "settings-secret.txt").write_text("tmdb-key-secret", encoding="utf-8")
        self.routes = PhoneReport(self.logs, self.data, "3.30.0", now=lambda: NOW).routes()

    async def ask(self, *, manager: bool = True) -> object:
        return await self.routes[("GET", "/v1/report")](
            Request("GET", "/v1/report", {}, {}, phone(manager))
        )

    async def test_the_pcs_own_report(self) -> None:
        reply = await self.ask()
        assert isinstance(reply, DataReply)
        self.assertEqual(reply.content_type, "application/zip")
        with zipfile.ZipFile(io.BytesIO(reply.data)) as archive:
            names = sorted(archive.namelist())
            self.assertEqual(names, ["about.txt", "airgrabber.log", "install.log"])
            self.assertIn("AirGrabber 3.30.0", archive.read("about.txt").decode())
            everything = b"".join(archive.read(name) for name in names)
        self.assertNotIn(b"tmdb-key-secret", everything)  # nothing but the logs and about.txt
        leftovers = [one.name for one in self.data.iterdir() if one.name.startswith("report-")]
        self.assertEqual(leftovers, [])  # nothing kept

    async def test_a_manager_only(self) -> None:
        reply = await self.ask(manager=False)
        assert isinstance(reply, Reply)
        self.assertEqual(reply.status, 403)


if __name__ == "__main__":
    unittest.main()
