"""The problem report from the app (docs/companion/2026-11-30-report-contract.md; `/v1/hello` says
`"report": true`): Settings › Updates & backup's "Report a problem", for a library manager's
device to keep or send on (a NAS has no desktop to put it on).

`GET /v1/report`: the very zip the PC's report makes (problem_report.py's `make_report`): the
logs (`airgrabber.log` with its older parts, `install.log`) and `about.txt` (versions and when it
was made). Nothing else: no settings, no database. What the logs hold is what CLAUDE.md's logging
rules already keep free of tokens, keys, passwords, links, addresses, paths and titles. The zip
is made in a folder of its own under the data folder and removed once read; nothing is kept.

Managers only (403 `not_manager`). Logs: that one was made, and its size.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from app.i18n import N_, t
from app.services.phone.server import AnyReply, DataReply, Request, Route, error_reply
from app.services.phone.server import not_manager as _not_manager
from app.services.problem_report import make_report

log = logging.getLogger(__name__)

FAILED_TEXT = N_("AirGrabber couldn't make the report file just now, so try again.")


def _made(logs: Path, data: Path, version: str, now: datetime) -> bytes:
    """The report's bytes, made in a temporary folder under `data` and removed (blocking)."""
    folder = Path(tempfile.mkdtemp(prefix="report-", dir=data))
    try:
        return make_report(logs, folder, version=version, now=now).read_bytes()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class PhoneReport:
    def __init__(
        self,
        logs: Path,
        data: Path,
        version: str,
        *,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        """`logs`: the logs folder; `data`: the data folder (where the zip is made a moment)."""
        self._logs = logs
        self._data = data
        self._version = version
        self._now = now

    def routes(self) -> dict[tuple[str, str], Route]:
        return {("GET", "/v1/report"): self._report}

    async def _report(self, request: Request) -> AnyReply:
        if request.phone is None or not request.phone.manager:
            return _not_manager()
        try:
            data = await asyncio.to_thread(
                _made, self._logs, self._data, self._version, self._now()
            )
        except OSError as exc:
            log.warning("A device's problem report couldn't be made (%s)", type(exc).__name__)
            return error_reply(500, "failed", t(FAILED_TEXT))
        log.info("Made a problem report for a device (%d KB)", len(data) // 1024)
        return DataReply("application/zip", data)
