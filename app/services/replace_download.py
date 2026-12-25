"""Replacing a download: "Choose another…" on a download that is still in the torrent program.

`POST /v1/grab` may say which grab the chosen release `replaces` (`"grab:<id>"`, the journey's `row`).
Once the new release was sent, `DownloadReplacer.replace` takes the old task out of the program the
way the automatic swap does (`StuckSwaps`: DownloadStatusService's `remove`, so Download Station keeps
a finished file and says so), tells the stuck watch and posts the same `stuck_swapped` notice. What
is left out next time needs nothing new: `avoided` reads every release fetched for the title from the
history, the old one included.

A finished download whose video starts in another language is the one exception (`flagged`): the new
release is sent and nothing is taken out (the file is MediaForge's by now); the swap is asked for
instead (`swap`, owner 2026-12-21): the new copy then takes the old file's place by itself once
MediaForge has sorted it and its own sound is fine (app/services/english_swap.py).

`lookup` decides before anything is sent: a row that isn't a grab's, another title's, or a download
that finished is refused; one that is gone already is `None` (nothing to take out). Logs give the
grab's id only, never a release, a title or a task.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import Enum
from typing import Protocol

from app.i18n import t
from app.models import DownloadEntry, DownloadsOverview, DownloadState, GrabTarget, ListedDownload
from app.services.stuck_downloads import StuckWatch, say

log = logging.getLogger(__name__)

_GRAB = "grab:"
# The states of a grab that hasn't ended (a finished one is READY, or moved by MediaForge).
_OPEN = frozenset(
    {
        DownloadState.DOWNLOADING,
        DownloadState.WAITING,
        DownloadState.PENDING,
        DownloadState.STOPPED,
        DownloadState.PROBLEM,
        DownloadState.NOT_FOUND,
        DownloadState.UNKNOWN,
    }
)


class Refusal(Enum):
    NOT_A_GRAB = "not_a_grab"  # no `grab:<id>`
    OTHER_TITLE = "other_title"  # another episode, pack or film than the new release is for
    FINISHED = "finished"  # downloaded already: there is nothing to replace


class Status(Protocol):
    """DownloadStatusService as the replacer uses it."""

    @property
    def latest(self) -> DownloadsOverview | None: ...

    async def remove(self, item: ListedDownload) -> str | None: ...


def unfinished(entry: DownloadEntry) -> bool:
    """A grab whose download hasn't ended: not done in the program, not moved by MediaForge."""
    return entry.moved_to is None and entry.state in _OPEN


def same_title(entry: DownloadEntry, target: GrabTarget) -> bool:
    record = entry.record
    return (record.media_type, record.media_id, record.season, record.episode) == (
        target.media_type,
        target.media_id,
        target.season,
        target.episode,
    )


class DownloadReplacer:
    def __init__(
        self,
        status: Status,
        watch: StuckWatch,
        told: Callable[[DownloadEntry], object] = lambda _entry: None,
        flagged: Callable[[DownloadEntry], bool] = lambda _entry: False,
        swap: Callable[[DownloadEntry], object] = lambda _entry: None,
    ) -> None:
        """`told`: the replaced download, for the notices (`stuck_swapped`; may be async, see
        `stuck_downloads.say`). `flagged`:
        what it downloaded starts in another language (journey.py): then there is nothing to take
        out, the new release is sent and `swap` asked for: once MediaForge has sorted the new copy
        and it isn't in another language too, it takes the old file's place by itself
        (app/services/english_swap.py)."""
        self._status = status
        self._watch = watch
        self._told = told
        self._flagged = flagged
        self._swap = swap

    def lookup(self, row: object, target: GrabTarget) -> DownloadEntry | Refusal | None:
        """The grab `row` names, if it is for `target`'s title and not finished; None when it is
        gone already."""
        if not isinstance(row, str) or not row.startswith(_GRAB):
            return Refusal.NOT_A_GRAB
        number = row[len(_GRAB):]
        if not (number.isascii() and number.isdigit() and len(number) < 12):
            return Refusal.NOT_A_GRAB
        latest = self._status.latest
        if latest is None:
            return None
        entry = next((one for one in latest.entries if one.record.id == int(number)), None)
        if entry is None:
            return None
        if not same_title(entry, target):
            return Refusal.OTHER_TITLE
        if not unfinished(entry) and not self._flagged(entry):
            return Refusal.FINISHED
        return entry

    async def replace(self, entry: DownloadEntry) -> str | None:
        """Take the old download out of the program (and the Downloads page). None: done; else
        the plain line why it wasn't (the old one is then still there). A finished one that starts
        in another language isn't taken out: the swap is asked for instead."""
        if not unfinished(entry) and self._flagged(entry):
            self._swap(entry)
            log.info("A replacement was chosen for a video in another language (grab %s)", entry.record.id)
            return None
        try:
            problem = await self._status.remove(entry)
        except Exception as exc:
            log.warning(
                "Replacing a download (grab %s) failed: %s", entry.record.id, type(exc).__name__
            )
            return t("The old download couldn't be removed, so remove it yourself.")
        if problem:
            log.info("The replaced download (grab %s) couldn't be removed", entry.record.id)
            return problem
        self._watch.removed(entry)
        log.info("Replaced a download by hand (grab %s)", entry.record.id)
        await say(self._told, entry, log)
        return None
