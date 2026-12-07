"""Settings › Updates & backup's "Send to the developer…" for the desktop app (app/services/report_drop.py; hello's
`"report_send": true`; `GET /v1/report`, the report file itself, is report_page.py's; contract docs/companion/2026-11-30-old-window-contract.md part 27):

- `GET /v1/report/drop`: `{"can_send", "problem", "receiving"}`: whether this PC can send a report (`problem`: the
  window's sentence why not, `ReportDrop.cannot_send`), and whether it is the developer's PC (`receiving`: reports
  from friends arrive here, notice `report_received {count}` on `/v1/events`).
- `POST /v1/report/send` (library managers: it sends this PC's logs off the PC): the window's send, one at a time.
  Body `{"note": "…"}`, optional: what the sender says is wrong (a string of at most NOTE_MAX characters; empty or
  missing sends none; anything else is 400), written into the sealed zip as note.txt. Never logged.
  `"app_health": {…}`, optional (hello's `report_health`; contract part 32): the app's own numbers, written as
  app-health.json after `health.app_health` kept only the agreed ones; what doesn't fit is dropped, never refused.
  200 `{"sent": true}`; 409 `cannot_send` with the reason; 502 `failed` with ReportDropError's plain sentence.
- `POST /v1/report/received/open` (the app on this PC only, Windows only): Explorer at the reports folder, as the
  window's "Open the folder" on its status line. 204; 404 `not_found` on a PC that receives none; 409 `failed`
  when Explorer couldn't open it.

The log gets what report_drop.py's does (sent or not, sizes) and which device asked; never a path or the note.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from app.i18n import N_, t
from app.health import app_health
from app.services.phone.downloads_page import NOT_OPENED_TEXT
from app.services.phone.pc_settings import here_only, on_windows, windows_only
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.report_drop import NOTE_MAX, ReportDropError

log = logging.getLogger(__name__)

NOT_RECEIVING_TEXT = N_("Reports from friends don't arrive on this PC.")


class Drop(Protocol):
    """ReportDrop."""

    def cannot_send(self) -> str | None: ...

    async def send(self, note: str = "", *, from_app: Mapping[str, Any] | None = None) -> None: ...

    @property
    def receiving(self) -> bool: ...

    @property
    def reports_folder(self) -> Path: ...


def _open_folder(folder: Path) -> None:
    """Explorer at `folder` (its realpath: the Store's Python keeps AppData in a private copy)."""
    startfile = getattr(os, "startfile", None)
    if startfile is None:
        raise OSError(0, "Opening folders is only supported on Windows")
    startfile(os.path.realpath(folder))


class PhoneReportSend:
    def __init__(
        self,
        drop: Drop,
        *,
        windows: Callable[[], bool] = on_windows,
        opener: Callable[[Path], None] = _open_folder,
    ) -> None:
        """`windows`, `opener`: for tests."""
        self._drop = drop
        self._windows = windows
        self._opener = opener
        self._sending = asyncio.Lock()

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/report/drop"): self._state,
            ("POST", "/v1/report/send"): manager_only(self._send),
            ("POST", "/v1/report/received/open"): here_only(windows_only(self._open, self._windows)),
        }

    async def _state(self, request: Request) -> Reply:
        problem = self._drop.cannot_send()
        return Reply(
            200,
            {"can_send": problem is None, "problem": problem, "receiving": self._drop.receiving},
        )

    async def _send(self, request: Request) -> Reply:
        note = request.body.get("note", "")
        if note is None:
            note = ""
        if not isinstance(note, str) or len(note) > NOTE_MAX:
            return bad_request()
        problem = self._drop.cannot_send()
        if problem is not None:
            return error_reply(409, "cannot_send", problem)
        async with self._sending:
            try:
                await self._drop.send(note, from_app=app_health(request.body.get("app_health")))
            except ReportDropError as exc:  # plain words, no address or path
                return error_reply(502, "failed", str(exc))
        assert request.phone is not None
        log.info("Device %s sent a report to the developer", request.phone.id)
        return Reply(200, {"sent": True})

    async def _open(self, request: Request) -> Reply:
        if not self._drop.receiving:
            return error_reply(404, "not_found", t(NOT_RECEIVING_TEXT))
        folder = self._drop.reports_folder
        try:
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
            self._opener(folder)
        except OSError as exc:
            log.info("The reports folder didn't open (%s)", type(exc).__name__)
            return error_reply(409, "failed", t(NOT_OPENED_TEXT))
        return Reply(204, {})
