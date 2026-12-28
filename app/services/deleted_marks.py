"""Titles deleted on purpose (owner 2026-12-28; contract docs/companion/2026-12-28-delete-files-contract.md §2.3).

A film or episode the person had AirGrabber delete is not "missing": nothing fetches it again by itself (the
automatic downloads, the watchlist, "Download missing", a season pack, the gaps and the calendar's marks all go
through `deleted_marks`, see `database._DELETED`). The mark has no end date (not 30 days, not a restart, not "Empty
now"); it ends with a put-back, by this API or History's Undo, or the person's own Download click.

Order of a delete: the marks are written *before* MediaForge is asked to move (`pending`, so the first Plex check after
the move already finds them), trimmed to what really went aside, taken away again when nothing moved. A restart that
cut a job short leaves pending marks behind: `reconcile` settles them against what the groups in Deleted still hold,
and writes the marks of every group again (a database put back from a backup can have lost one), but never one that
was ended: an ended mark (put back, the person's own Download click, refused) is kept as ended (`ended_at`) so it isn't
written again from a group still in Deleted; only a new delete of the title makes it live again. Logs: counts only; the
marks hold ids and numbers, no name and no path.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from app.database import LibraryRepository
from app.models import GrabTarget, MediaType
from app.models.deleted import DeletedMark

log = logging.getLogger(__name__)

ENDED_KEPT_FOR = timedelta(days=45)  # longer than Deleted keeps anything (30 days): no group can hold the title then
PENDING_FOR = timedelta(hours=1)  # a mark still pending after this is a job a restart cut short


class DeletedMarks:
    def __init__(
        self, library: LibraryRepository, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._library = library
        self._now = now
        self._tasks: set[asyncio.Task[None]] = set()

    def picked(self, target: GrabTarget) -> None:
        """`DownloadService.picked`'s listener: the person's own pick of a title ends its mark (in the background)."""
        try:
            task = asyncio.get_running_loop().create_task(self._ended_by(target), name="deleted-marks-picked")
        except RuntimeError:  # no loop: nothing to end it in
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ended_by(self, target: GrabTarget) -> None:
        try:
            await self.downloaded(target)
        except Exception as exc:  # a mark that stays is only a title not fetched by itself
            log.warning("Deleted marks: a download's pick didn't end its mark (%s)", type(exc).__name__)

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def write(self, marks: Iterable[DeletedMark]) -> list[DeletedMark]:
        """Marks before the move (pending); the ones that are new, one per episode, come back."""
        written = await self._library.mark_deleted(marks, now=self._now(), pending=True, revive=True)
        if written:
            await self._library.complete_deleted()
        return written

    async def keep(self, marks: Iterable[DeletedMark]) -> None:
        """The job ended: these marks stay for good (no longer pending)."""
        await self._library.settle_pending(marks)

    async def trim(self, written: Iterable[DeletedMark], went: Iterable[DeletedMark]) -> int:
        """Of the marks this job wrote, take away the ones whose files did not go aside; the rest settle."""
        kept = set(_spots(went))
        loose = [mark for mark in written if _spot(mark) not in kept]
        taken = await self._library.unmark_deleted(loose, now=self._now())
        await self._library.settle_pending(m for m in written if _spot(m) in kept)
        return taken

    async def take_away(self, marks: Iterable[DeletedMark]) -> int:
        """A put-back (by this API or History's Undo) or a refusal: these titles are wanted again."""
        taken = await self._library.unmark_deleted(marks, now=self._now())
        if taken:
            log.info("Deleted marks: %d ended", taken)
        return taken

    async def downloaded(self, target: GrabTarget) -> None:
        """The person's own Download click of a film, an episode or a season: its marks end."""
        movie = target.media_type is MediaType.MOVIE
        taken = await self._library.unmark_download(
            target.media_id, movie=movie, season=target.season, episode=target.episode, now=self._now()
        )
        if taken:
            log.info("Deleted marks: %d ended by a download of the person's own", taken)

    async def reconcile(self, held: Iterable[DeletedMark]) -> int:
        """The daily look and a start-up: pending marks older than an hour settle against what Deleted still holds
        (`held`, every group's titles); `held` is written again; marks of a show matched since get their show."""
        held = list(held)
        went = await self._library.settle_deleted(held, older_than=self._now() - PENDING_FOR)
        await self._library.mark_deleted(held, now=self._now())  # never revives: an ended mark stays ended
        await self._library.complete_deleted()
        await self._library.forget_ended_marks(older_than=self._now() - ENDED_KEPT_FOR)
        if went:
            log.info("Deleted marks: %d never went aside, taken away", went)
        return went


def _spot(mark: DeletedMark) -> tuple[str, int, int | None, int | None]:
    return (mark.kind, mark.tmdb_id, mark.season, mark.episode)


def _spots(marks: Iterable[DeletedMark]) -> Iterable[tuple[str, int, int | None, int | None]]:
    for mark in marks:
        if mark.kind == "movie":
            yield _spot(mark)
        else:
            for number in mark.numbers():
                yield (mark.kind, mark.tmdb_id, mark.season, number)
