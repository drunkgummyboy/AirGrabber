"""A film leaves a person's followed list by itself once it is really ready (owner 2026-12-28;
docs/companion/2026-12-28-remove-ready-films-contract.md).

Off for everyone (`Settings.remove_ready_films`: the people who have it on, each set on their own
device). A film leaves the list of such a person when all of this holds, by what the download
journey says of it (`Journey.titles`: its "ready" is the one truth, no second definition here):

- it was grabbed after it was put on that person's list (`Title.found_at` against the list's
  `added_at`; a film put back by hand stays until a new download of it is ready);
- the journey's newest download of it is ready (`step` "ready", `group` "done", nothing stuck: a
  download still under way, paused, given up, refused, removed from the program, waiting in
  MediaForge, in a language nobody asked for, or a second one under way, keeps it) and `settled`: a
  finished download that MediaForge has sorted, or that has had ADDING_FOR since it finished (no rule
  moves it) - so an upgrade of a film the library has from the start waits for its new download;
- the library has it (`in_library`) wherever there is a library; without one, `settled` alone.

Nothing polls: it listens to what already carries the news (a check of the downloads, a change in the
library, Settings gaining a person), so it works while the automatic downloads are paused, in the
window and in `--server`, and after a restart (the first check of the downloads finds what got ready
while AirGrabber was closed). The state is the lists and the history: nothing is remembered here.
Switching it on clears the films already ready by the same rule; switching it off brings nothing back.
Only the films of the Downloads page's last DAYS_MAX days are looked at.

Logs counts only: never a film, a person or an id.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from app.models import DownloadsOverview, Settings, WatchlistEntry
from app.services.journey import DAYS_MAX, Title

log = logging.getLogger(__name__)


class Titles(Protocol):
    async def titles(self, overview: DownloadsOverview, days: int) -> list[Title]: ...


def is_ready(title: Title, *, has_library: bool) -> bool:
    """Whether the journey's title of a film says the film is really ready."""
    return (
        title.kind == "movie"
        and title.step == "ready"
        and title.group == "done"
        and title.stuck is None
        and title.other_audio is None
        and not title.downloads
        and title.settled
        and (title.in_library or not has_library)
    )


class ReadyFilms:
    def __init__(
        self,
        journey: Titles,
        overview: Callable[[], DownloadsOverview | None],
        *,
        people: Callable[[], tuple[int, ...]],  # who has it on
        lists: Callable[[int], Awaitable[Sequence[WatchlistEntry]]],  # a person's followed films
        remove: Callable[[int, int], Awaitable[None]],  # (film's TMDB id, person)
        exists: Callable[[int], bool],  # the person is still there
        has_library: Callable[[], bool],
    ) -> None:
        self._journey = journey
        self._overview = overview
        self._people = people
        self._lists = lists
        self._remove = remove
        self._exists = exists
        self._has_library = has_library
        self._seen = people()
        self._task: asyncio.Task[None] | None = None
        self._again = False

    def heard(self, *_: object) -> None:
        """Something that can make a film ready happened (the downloads were checked, the library
        changed): look, one look at a time."""
        if not self._people():
            return
        if self._task is not None and not self._task.done():
            self._again = True
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._run(), name="ready-films")

    def on_settings(self, settings: Settings) -> None:
        """Settings changed: a person gaining the switch is looked after at once (the films
        already ready go); losing it, or any other change, is nothing to do."""
        gained = set(settings.remove_ready_films) - set(self._seen)
        self._seen = settings.remove_ready_films
        if gained:
            self.heard()

    async def settle(self) -> None:
        if self._task is not None:
            await self._task

    async def aclose(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        self._again = True
        while self._again:
            self._again = False
            try:
                await self.check()
            except Exception as exc:  # noqa: BLE001 - the next event looks again; the type only
                log.warning("Taking ready films off the lists failed (%s)", type(exc).__name__)

    async def check(self) -> int:
        """Take every ready film off the lists of the people who have it on; how many went."""
        overview = self._overview()
        if overview is None:  # the downloads aren't checked yet: nothing is known
            return 0
        wanted: list[tuple[int, list[WatchlistEntry]]] = []
        for person in self._people():
            if not self._exists(person):
                continue
            # Cheap first: only a film grabbed since it was put on the list can be ready for it.
            fetched = [
                film
                for film in await self._lists(person)
                if film.downloaded_at is not None and film.downloaded_at >= film.added_at
            ]
            if fetched:
                wanted.append((person, fetched))
        if not wanted:
            return 0
        titles = {
            title.movie_id: title
            for title in await self._journey.titles(overview, DAYS_MAX)
            if title.kind == "movie" and title.movie_id is not None
        }
        has_library = self._has_library()
        gone = 0
        for person, films in wanted:
            for film in films:
                title = titles.get(film.movie_id)
                if (
                    title is None
                    or title.found_at is None
                    or title.found_at < film.added_at
                    or not is_ready(title, has_library=has_library)
                ):
                    continue
                try:
                    await self._remove(film.movie_id, person)
                except Exception as exc:  # noqa: BLE001 - the others still go; the type only
                    log.warning("A ready film stayed on its list (%s)", type(exc).__name__)
                    continue
                gone += 1
        if gone:
            log.info("%d ready films left the lists they were followed on", gone)
        return gone
