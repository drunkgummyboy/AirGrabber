"""The bell's notices (4.1; docs/companion/2026-12-13-bell-contract.md): those of `services.notices`
worth reading later (KEPT_KINDS: what AirGrabber did or could not do), kept KEEP_FOR in
airgrabber.db with each device's read marks. Page signals (`shows_changed`, the download count and
the like) are not kept.

`hear` (a listener of `Notices`, on the loop) queues one and writes it from a task; reading waits
for what is queued. Logs the error's type only: a notice holds titles.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from app.database import NoticeRepository
from app.services.notices import Notice

log = logging.getLogger(__name__)

KEEP_FOR = timedelta(days=7)
KEPT_KINDS = frozenset({
    "auto_downloaded", "auto_gave_up", "auto_movie_downloaded", "auto_movie_gave_up",
    "auto_error", "program_caught", "title_ready", "request_created", "request_approved", "request_declined",
    "went_back", "prowlarr_setup", "report_received", "video_tools_blocked", "stuck_swapped", "stuck_given_up",
    "database_repaired", "database_damaged",
    "forge", "update_ready", "update_available", "moved_to",
    "files_deleted", "self_check_missing",
})


class NoticeStore:
    """`kept_one`: told after each write (the bell's "something new")."""

    def __init__(
        self,
        repository: NoticeRepository,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        kept_one: Callable[[], object] | None = None,
    ) -> None:
        self._repository = repository
        self._now = now
        self._kept_one = kept_one
        self._pending: list[Notice] = []
        self._writer: asyncio.Task[None] | None = None

    def hear(self, notice: Notice) -> None:
        if notice.kind not in KEPT_KINDS:
            return
        self._pending.append(notice)
        if self._writer is None or self._writer.done():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:  # posted outside the loop: written at the next read
                return
            self._writer = loop.create_task(self._write(), name="keep-notices")

    async def flush(self) -> None:
        """Wait until everything heard is written."""
        while self._writer is not None and not self._writer.done():
            await asyncio.shield(self._writer)
        if self._pending:
            await self._write()

    async def _write(self) -> None:
        while self._pending:
            notice = self._pending.pop(0)
            try:
                await self._repository.add(
                    at=notice.at,
                    kind=notice.kind,
                    payload=json.dumps(dict(notice.values)),
                    for_person=notice.for_person,
                    for_managers=notice.for_managers,
                    drop_before=self._now() - KEEP_FOR,
                )
            except (sqlite3.Error, ValueError) as exc:
                log.warning("A notice could not be kept (%s)", type(exc).__name__)
                continue
            if self._kept_one is not None:
                self._kept_one()

    async def kept(self, kind: str | None = None) -> list[Notice]:
        """The notices of the last KEEP_FOR, newest first, with their lasting ids."""
        await self.flush()
        rows = await self._repository.since(self._now() - KEEP_FOR, kind)
        found = []
        for row in rows:
            try:
                values = json.loads(row["payload"])
                found.append(Notice(
                    row["id"], datetime.fromisoformat(row["at"]), row["kind"], values,
                    row["for_person"], bool(row["for_managers"]),
                ))
            except ValueError:
                log.warning("A kept notice can't be read: left out")
        return found

    async def read_by(self, device_id: str) -> frozenset[int]:
        return await self._repository.read_by(device_id)

    async def mark_read(self, device_id: str, notice_ids: Iterable[int]) -> None:
        await self.flush()
        await self._repository.mark_read(device_id, notice_ids)
