"""The "Download missing" runs a device started (shows.py), as the window's cards follow theirs:
which episode of how many is being fetched, then how it went. In memory only, one run per person
and show; a finished one stays DONE_S, then goes. `changed` is told on every change a device would
see (the `missing_run` notice): a start, each episode finished, the end, and the going. Never one
per episode queued.

A run follows the download queue's events for its own downloads, so it hears of a failed grab (which
drops the rest of the batch) and of a download taken out on the Downloads page. Its log lines are
the queue's own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.models import QueueEvent, QueueKey
from app.services.download_queue import DownloadQueue
from app.services.missing import queued_run_report

DONE_S = 30.0  # a finished run is still listed this long

_RunKey = tuple[int, int]  # (person, the show's TMDB id)


@dataclass(slots=True)
class MissingRun:
    show_id: int  # TVMaze
    keys: tuple[QueueKey, ...] = ()  # its downloads (none while they are still being found)
    ended: dict[QueueKey, QueueEvent] = field(default_factory=dict)
    left: int = 0  # missing beyond the run's cap
    done: bool = False

    def item(self, tmdb_id: int) -> dict[str, Any]:
        """The run as `GET /v1/shows/missing-runs` lists it. `index`: 0 while finding."""
        events = [self.ended[key] for key in self.keys if key in self.ended]
        report = queued_run_report(self.show_id, len(self.keys), events, self.left)
        return {
            "id": tmdb_id,
            "index": min(len(self.ended) + 1, len(self.keys)),
            "total": len(self.keys),
            "done": self.done,
            "downloaded": len(report.downloaded) + len(report.already),
            "not_found": len(report.not_found),
            "left": report.left_over,
            "error": report.error,
        }


class MissingRuns:
    def __init__(
        self, queue: DownloadQueue, changed: Callable[[], None], *, done_s: float = DONE_S
    ) -> None:
        self._queue = queue
        self._changed = changed
        self._done_s = done_s
        self._runs: dict[_RunKey, MissingRun] = {}
        queue.subscribe(self._on_event)

    def of(self, person: int) -> list[dict[str, Any]]:
        return [run.item(tmdb_id) for (who, tmdb_id), run in self._runs.items() if who == person]

    def finding(self, person: int, tmdb_id: int, show_id: int) -> MissingRun:
        """The show's run, a new one ("Finding missing episodes…") unless one is at work."""
        run = self._runs.get((person, tmdb_id))
        if run is None or run.done:
            run = self._runs[(person, tmdb_id)] = MissingRun(show_id)
            self._changed()
        return run

    def is_current(self, person: int, tmdb_id: int, run: MissingRun) -> bool:
        """False once `run` was stopped (or replaced) while its episodes were being found."""
        return self._runs.get((person, tmdb_id)) is run

    def abandon(self, person: int, tmdb_id: int, run: MissingRun) -> None:
        """Finding the episodes failed: a run that has none yet goes."""
        if self.is_current(person, tmdb_id, run) and not run.keys:
            del self._runs[(person, tmdb_id)]
            self._changed()

    def queued(
        self, person: int, tmdb_id: int, run: MissingRun, keys: Sequence[QueueKey], left: int
    ) -> None:
        """`keys`: the run's downloads that wait or run in the queue now."""
        run.keys = tuple(dict.fromkeys((*run.keys, *keys)))
        for key in keys:
            run.ended.pop(key, None)  # asked for again: not finished after all
        run.left = left
        if len(run.ended) >= len(run.keys):  # nothing to fetch
            self._finish((person, tmdb_id), run)
        self._changed()

    def stop(self, person: int, tmdb_id: int) -> None:
        """Take what still waits out of the queue (what is being fetched finishes); a run still
        finding its episodes goes."""
        run = self._runs.get((person, tmdb_id))
        if run is None or run.done:
            return
        if not run.keys:
            self.abandon(person, tmdb_id, run)
            return
        for key in run.keys:
            if key not in run.ended:
                self._queue.remove(key)  # a DROPPED event for each that waited

    def _on_event(self, event: QueueEvent) -> None:
        if event.state.active:
            return
        for where, run in list(self._runs.items()):
            if run.done or event.key not in run.keys:
                continue
            run.ended[event.key] = event
            if len(run.ended) >= len(run.keys):
                self._finish(where, run)
            self._changed()

    def _finish(self, where: _RunKey, run: MissingRun) -> None:
        run.done = True
        asyncio.get_running_loop().call_later(self._done_s, self._expire, where, run)

    def _expire(self, where: _RunKey, run: MissingRun) -> None:
        if self._runs.get(where) is run:
            del self._runs[where]
            self._changed()
