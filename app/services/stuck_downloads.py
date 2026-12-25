"""Downloads that stopped moving: swapped for the next best release (Settings › Automatic).

`StuckWatch` hears every Downloads overview (DownloadStatusService: every minute while something
is on its way) and remembers since when each of AirGrabber's grabs has stood still. A grab is
stuck once its task in the torrent program has been downloading for `stuck_swap_hours` without
gaining MOVED of its size (a task still at 0 % counts from when the program got it). The main
window then removes the task from the program and downloads the same episode or film again,
leaving out the releases fetched for it before (`avoided`). Each grab is swapped once, and a
title at most MAX_SWAPS times a run, and no more once its history holds GIVE_UP_AFTER grabs of it within
GIVE_UP_DAYS (`tried_enough`: the history outlives a restart, the run's count doesn't), so a show nobody
seeds doesn't swap forever: the download stays where it is and the person is told (`gave_up`).

The download journey (app/services/journey.py) reads the same watch (`services.stuck_watch`):
`outlook` (still since when, when it is swapped or why never), `swaps_done`, and `unreplaced`: a
swapped download whose new release hasn't shown yet. Whoever swaps says how it went (`removed`,
`kept`). All of it is this run's only.

Only a program AirGrabber can read (the overview `synced`), only a task that is downloading
(not paused, waiting in the program's own queue or finished), never a task added in the program
itself. Nothing here logs a release title.
"""

from __future__ import annotations

import inspect
import logging
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from app.models import DownloadEntry, DownloadRecord, DownloadsOverview, DownloadState, MediaType


async def say(
    told: Callable[[DownloadEntry], object], entry: DownloadEntry, log: logging.Logger
) -> None:
    """Tell a notice callback about `entry`: awaited when it is async (it may look up the title's ids).
    A callback that fails is logged by its type only and never undoes what it tells."""
    try:
        done = told(entry)
        if inspect.isawaitable(done):
            await done
    except Exception as exc:
        log.warning("A notice about a download couldn't be made (%s)", type(exc).__name__)


MOVED = 0.002  # progress (0.2 % of the size) that counts as moving
MAX_SWAPS = 2  # swaps of one title per run
GIVE_UP_AFTER = 4  # grabs of one title within GIVE_UP_DAYS (all of them failed to arrive): no more swaps for it
GIVE_UP_DAYS = 7
STILL_AFTER = timedelta(minutes=10)  # without gaining MOVED this long: shown as standing still

_Item = tuple[MediaType, int, int | None, int | None]


def _item(record: DownloadRecord) -> _Item:
    return record.media_type, record.media_id, record.season, record.episode


def avoided(grabs: Iterable[DownloadRecord], record: DownloadRecord) -> tuple[str, ...]:
    """What a swap leaves out: the release titles and info hashes of every earlier grab of
    `record`'s episode, season pack or film (`grabs`: the history), `record` itself too."""
    item = _item(record)
    keys: dict[str, None] = {}
    for grab in (record, *grabs):
        if _item(grab) == item:
            keys[grab.release_title.casefold()] = None
            if grab.info_hash:
                keys[grab.info_hash.casefold()] = None
    return tuple(keys)


def tried_enough(grabs: Iterable[DownloadRecord], record: DownloadRecord, now: datetime) -> bool:
    """Whether `record`'s episode, season pack or film was fetched GIVE_UP_AFTER times within the last
    GIVE_UP_DAYS (`grabs`: the history; `record` counts even when it isn't in it yet): swapping it again
    would only fetch one more release that never arrives."""
    item = _item(record)
    since = now - timedelta(days=GIVE_UP_DAYS)
    seen: set[int] = set()
    count = 0
    for grab in (record, *grabs):
        if _item(grab) != item or grab.downloaded_at < since:
            continue
        if grab.id is not None:
            if grab.id in seen:
                continue
            seen.add(grab.id)
        count += 1
    return count >= GIVE_UP_AFTER


@dataclass(frozen=True, slots=True)
class Outlook:
    """A download that stands still (all None: it moves, or nothing is counted for it)."""

    still_since: datetime | None = None
    swap_at: datetime | None = None
    swap_never: str | None = None  # "swaps_off", "tried_enough", "program_unread", "paused"


@dataclass(frozen=True, slots=True)
class Swapping:
    """A swap whose new release hasn't shown yet."""

    entry: DownloadEntry  # the download given up on
    at: datetime
    removed: bool  # it is out of the torrent program


class StuckWatch:
    """Since when each grab stood still, and which ones to swap now."""

    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._now = now
        self._still: dict[int, tuple[float, datetime]] = {}  # grab id -> (progress, since)
        self._swapped: set[int] = set()
        self._swaps: Counter[_Item] = Counter()
        self._kept: Counter[_Item] = Counter()  # swaps that didn't happen
        self._given_up: set[_Item] = set()  # titles not swapped any more (`tried_enough`)
        self._swapping: dict[_Item, Swapping] = {}
        self._checked: datetime | None = None  # the last overview with the program's word

    def stuck(self, overview: DownloadsOverview, hours: int) -> list[DownloadEntry]:
        """The grabs of `overview` to swap now (each one once); none while `hours` is 0."""
        for entry in overview.entries:  # a swapped title's new release
            key = _item(entry.record)
            waiting = self._swapping.get(key)
            if waiting is not None and (entry.record.id or 0) > (waiting.entry.record.id or 0):
                del self._swapping[key]
        if not overview.synced:
            return []  # nothing known about the program this time: keep what was seen
        now = self._checked = self._now()
        limit = timedelta(hours=hours)
        due: list[DownloadEntry] = []
        live: set[int] = set()
        for entry in overview.entries:
            record, task = entry.record, entry.task
            if (
                record.id is None
                or task is None
                or task.task_id is None
                or entry.state is not DownloadState.DOWNLOADING
                or entry.moved_to is not None
            ):
                continue
            live.add(record.id)
            progress = entry.progress or 0.0
            seen = self._still.get(record.id)
            if seen is None or progress >= seen[0] + MOVED:
                since = task.added_at if progress == 0 and task.added_at is not None else now
                self._still[record.id] = (progress, min(since, now))
                if seen is not None:
                    continue
                seen = self._still[record.id]
            if (
                hours > 0
                and now - seen[1] >= limit
                and record.id not in self._swapped
                and self._swaps[_item(record)] < MAX_SWAPS
            ):
                self._swapped.add(record.id)
                self._swaps[_item(record)] += 1
                self._swapping[_item(record)] = Swapping(entry, now, removed=False)
                due.append(entry)
        for grab_id in set(self._still) - live:
            del self._still[grab_id]
        return due

    def removed(self, entry: DownloadEntry) -> None:
        """A due grab is out of the torrent program."""
        key = _item(entry.record)
        if (waiting := self._swapping.get(key)) is not None:
            self._swapping[key] = replace(waiting, removed=True)

    def kept(self, entry: DownloadEntry) -> None:
        """A due grab couldn't be taken out: nothing was swapped."""
        key = _item(entry.record)
        if self._swapping.pop(key, None) is not None:
            self._kept[key] += 1

    def gave_up(self, entry: DownloadEntry) -> None:
        """A due grab is left where it is: its title was swapped enough (`tried_enough`)."""
        key = _item(entry.record)
        self._swapping.pop(key, None)
        self._swaps[key] -= 1  # nothing was swapped away
        self._given_up.add(key)

    def unreplaced(self) -> tuple[Swapping, ...]:
        return tuple(self._swapping.values())

    def stop_looking(self, entry: DownloadEntry) -> bool:
        """The person stops looking for the release that replaces a download that is out of the
        torrent program: its memory goes (the card with it). Only this run's note is dropped: the
        title's follow, its automatic downloads and its swap counts stay as they are."""
        key = _item(entry.record)
        waiting = self._swapping.get(key)
        if waiting is None or not waiting.removed:
            return False
        del self._swapping[key]
        return True

    def swaps_done(
        self, media_type: MediaType, media_id: int, season: int | None, episode: int | None
    ) -> int:
        """How many releases of this title were given up on this run."""
        key = (media_type, media_id, season, episode)
        return self._swaps[key] - self._kept[key]

    def outlook(self, entry: DownloadEntry, hours: int, *, synced: bool) -> Outlook:
        """What to show of `entry`'s download (`hours`: `stuck_swap_hours`)."""
        if entry.state is DownloadState.STOPPED:
            return Outlook(swap_never="paused")
        record = entry.record
        seen = self._still.get(record.id) if record.id is not None else None
        since = None
        if seen is not None and self._checked is not None:
            if self._checked - seen[1] >= STILL_AFTER:
                since = seen[1]
        if not synced:
            return Outlook(since, swap_never="program_unread")
        if since is None or entry.state is not DownloadState.DOWNLOADING:
            return Outlook()
        if hours <= 0:
            return Outlook(since, swap_never="swaps_off")
        if (
            record.id in self._swapped
            or self._swaps[_item(record)] >= MAX_SWAPS
            or _item(record) in self._given_up
        ):
            return Outlook(since, swap_never="tried_enough")
        return Outlook(since, swap_at=since + timedelta(hours=hours))
