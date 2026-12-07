"""The Library page: what is in the library, as cards, on two shelves never mixed (only while
there is one; docs/folder-library/2026-11-16-alongside-plex-design.md): "plex", what Plex has
(with a token), and "downloaded", what the user's own folders hold (switched on, with or
without Plex; `folders_on`). `PlexLibraryService.shelves` says which are on, Plex's first.

`PlexLibraryService.contents(shelf=)` gives the page every show and film of a shelf's last
check (Plex's `plex_titles`, or the folders' own titles: `folders`, playing.py) and when that
check was, each show with whether the selected person follows it, its gaps (episodes the
library lacks in the seasons it has some of: LibraryService.gaps, counting both sources) and
whether it ended. A show in both places is on both shelves, each its own card. `follow` adds a
show to My shows (by its TVMaze id when AirGrabber knows it, else looked up by TheTVDB / IMDb
id, the name last), then has Plex checked again so its episodes count. `show` finds the TVMaze
show a card opens. `continue_watching(shelf)` is the row above the tabs (what Plex says to go
on with; on Downloaded the selected person's videos with a place, the newest first). Without
a shelf both answer for the main one (the first on). `library_posters` gets the cards'
pictures: Plex's from the server, a folder title's TMDB poster through the regular TMDB image
cache.

The pure part (filters, sort, search, the cards' lines) is here too, tested without Tk. Nothing
here logs a title.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal

from app.i18n import N_, t, tn
from app.models import FIRST_PROFILE_ID, Show
from app.models.domain import TMDB_IMAGE_BASE
from app.models.plex import PlexContinue, PlexTitle
from app.services.folder_library.playing import FolderPlaying, from_folders, is_folder_video
from app.services.library import LibraryService
from app.services.plex import PlexService
from app.services.plex_film_fixes import FilmFixes

log = logging.getLogger(__name__)

# The Library page's two lists, never mixed: what Plex has, what the user's own folders hold.
Shelf = Literal["plex", "downloaded"]

CHECK_AFTER_MATCH_S = 20.0  # Plex's own refresh after a Fix match takes a moment
RECENT_DAYS = 30  # Films' "Recently added": what came in this many days ago at most


class LibraryKindTab(StrEnum):
    SHOWS = "show"
    FILMS = "movie"


class LibrarySort(StrEnum):
    ADDED = "added"
    NAME = "name"
    YEAR = "year"


class LibraryFilter(StrEnum):
    ALL = "all"
    NOT_FOLLOWED = "not_followed"  # shows
    GAPS = "gaps"  # shows
    ENDED = "ended"  # shows
    UHD = "4k"  # films
    RECENT = "recent"  # films


SHOW_FILTERS = (LibraryFilter.ALL, LibraryFilter.NOT_FOLLOWED, LibraryFilter.GAPS, LibraryFilter.ENDED)
FILM_FILTERS = (LibraryFilter.ALL, LibraryFilter.UHD, LibraryFilter.RECENT)
SORT_NAMES = {
    LibrarySort.ADDED: N_("Recently added"),
    LibrarySort.NAME: N_("A–Z"),
    LibrarySort.YEAR: N_("Year"),
}
FILTER_NAMES = {
    LibraryFilter.ALL: N_("All"),
    LibraryFilter.NOT_FOLLOWED: N_("Not followed"),
    LibraryFilter.GAPS: N_("With gaps"),
    LibraryFilter.ENDED: N_("Ended"),
    LibraryFilter.UHD: N_("4K"),
    LibraryFilter.RECENT: N_("Recently added"),
}


@dataclass(frozen=True, slots=True)
class LibraryShow:
    """A show card: the Plex title, followed by the selected person, its gaps, ended."""

    title: PlexTitle
    following: bool = False
    gaps: int = 0
    ended: bool = False


@dataclass(frozen=True, slots=True)
class LibraryContents:
    shows: tuple[LibraryShow, ...] = ()
    films: tuple[PlexTitle, ...] = ()
    checked_at: datetime | None = None


# -- the pure part -----------------------------------------------------------------------------------


def _folded(text: str) -> str:
    return " ".join(text.casefold().split())


def matches(title: PlexTitle, query: str) -> bool:
    """The search box: every word of `query` in the title (or its year)."""
    words = _folded(query).split()
    haystack = f"{_folded(title.title)} {title.year or ''}"
    return all(word in haystack for word in words)


def _sort_key(title: PlexTitle, sort: LibrarySort) -> tuple[object, ...]:
    name = _folded(title.title)
    if sort is LibrarySort.ADDED:
        added = title.added_at.timestamp() if title.added_at is not None else 0.0
        return (-added, name)
    if sort is LibrarySort.YEAR:
        return (-(title.year or 0), name)
    return (name,)


def shown_shows(
    shows: Iterable[LibraryShow], chosen: LibraryFilter, sort: LibrarySort, query: str = ""
) -> list[LibraryShow]:
    """The show cards the page shows, in order."""
    kept = [
        show
        for show in shows
        if matches(show.title, query)
        and (
            chosen is LibraryFilter.ALL
            or (chosen is LibraryFilter.NOT_FOLLOWED and not show.following)
            or (chosen is LibraryFilter.GAPS and show.gaps > 0)
            or (chosen is LibraryFilter.ENDED and show.ended)
        )
    ]
    return sorted(kept, key=lambda show: _sort_key(show.title, sort))


def shown_films(
    films: Iterable[PlexTitle],
    chosen: LibraryFilter,
    sort: LibrarySort,
    query: str = "",
    *,
    now: datetime | None = None,
) -> list[PlexTitle]:
    """The film cards the page shows, in order."""
    since = (now or datetime.now(UTC)) - timedelta(days=RECENT_DAYS)
    kept = [
        film
        for film in films
        if matches(film, query)
        and (
            chosen is LibraryFilter.ALL
            or (chosen is LibraryFilter.UHD and film.resolution == "4K")
            or (
                chosen is LibraryFilter.RECENT
                and film.added_at is not None
                and film.added_at >= since
            )
        )
    ]
    return sorted(kept, key=lambda film: _sort_key(film, sort))


def show_line(title: PlexTitle) -> str:
    """"3 seasons · 34 episodes" (what Plex has)."""
    parts = []
    if title.seasons:
        parts.append(tn("{n} season", "{n} seasons", title.seasons))
    if title.episodes:
        parts.append(tn("{n} episode", "{n} episodes", title.episodes))
    return " · ".join(parts)


def film_line(title: PlexTitle) -> str:
    """"2024"."""
    return str(title.year) if title.year else ""


def continue_line(item: PlexContinue) -> str:
    """A Continue watching card's line: an episode's "S02E03 · Title", a film's year."""
    video = item.video
    if item.title.kind == "movie":
        return film_line(item.title)
    code = ""
    if video.season is not None:
        code = f"S{video.season:02d}"
        if video.episode is not None:
            code += f"E{video.episode:02d}"
    return " · ".join(part for part in (code, video.title) if part)


# A Library film below 1080p gets "⬆ Upgrade" (the owner's line, 2026-11-11): Plex's 720p and SD.
UPGRADABLE = frozenset({"720p", "SD"})


def can_upgrade(title: PlexTitle) -> bool:
    """A film Plex has only below 1080p, that its releases can be looked up for (a TMDB id);
    an unknown quality never counts."""
    return title.kind == "movie" and title.resolution in UPGRADABLE and title.tmdb_id is not None


def gaps_text(count: int) -> str:
    return tn("{n} gap", "{n} gaps", count) if count else ""


def checked_text(when: datetime | None, *, folders: bool = False) -> str:
    """"From Plex · checked 08:53", or with the folder library (`folders`) "From your folders ·
    checked 08:53"."""
    if when is None:
        return t("From your folders") if folders else t("From Plex")
    time = when.astimezone().strftime("%H:%M")
    if folders:
        return t("From your folders · checked {time}", time=time)
    return t("From Plex · checked {time}", time=time)


def follow_line(title: PlexTitle) -> str:
    """The import line `follow` hands LibraryService.import_shows."""
    if title.show_id is not None:
        return str(title.show_id)
    if title.tvdb_id is not None:
        return f"tvdb:{title.tvdb_id} {title.title}"
    if title.imdb_id is not None:
        return f"imdb:{title.imdb_id} {title.title}"
    return title.title


Fetch = Callable[[str], Awaitable[bytes | None]]


def library_posters(plex: Fetch, tmdb: Fetch) -> Fetch:
    """The Library page's pictures (its ImageCache's `fetch`): a folder title's TMDB poster
    (`poster_url`) from `tmdb` (the regular TMDB ImageCache's `raw`: no Plex, no token), every
    other "url" from `plex` (PlexService.poster: "plex:…", the token in its header only)."""

    async def fetch(url: str) -> bytes | None:
        if url.startswith(TMDB_IMAGE_BASE):
            return await tmdb(url)
        return await plex(url)

    return fetch


# -- the service ---------------------------------------------------------------------------------------


class PlexLibraryService:
    def __init__(
        self,
        plex: PlexService,
        library: LibraryService,
        *,
        folders: FolderPlaying | None = None,
        person: Callable[[], int] | None = None,
        fixes: FilmFixes | None = None,
        check_after_s: float = CHECK_AFTER_MATCH_S,
    ) -> None:
        """`folders`: the folder library (the Downloaded shelf's titles and Continue watching
        while it is on), for `person` (the PC's selected person; the first without it)."""
        self._plex = plex
        self._library = library
        self._folders = folders
        self._person = person or (lambda: FIRST_PROFILE_ID)
        self._continue_listeners: list[Callable[[], None]] = []
        # Plex films Plex got wrong, shown with TMDB's title and poster (plex_film_fixes.py).
        self._fixes = fixes
        self._check_after_s = check_after_s
        self._page_listeners: list[Callable[[], None]] = []
        self._checks: set[asyncio.Task[None]] = set()
        if fixes is not None:
            fixes.on_ready(self._page_changed)

    def on_page_change(self, listener: Callable[[], None]) -> None:
        """`listener()` when Plex's cards changed without a check of their own being asked: late
        film looks landed, or Plex was checked again after a Fix match (the phone notice
        `library_page`)."""
        self._page_listeners.append(listener)

    def _page_changed(self) -> None:
        for listener in self._page_listeners:
            listener()

    def on_continue_change(self, listener: Callable[[], None]) -> None:
        """`listener()` after a Continue watching card was marked watched or taken off (here,
        from the window or a device); no values (the phone notice `continue_changed`)."""
        self._continue_listeners.append(listener)

    def _continue_changed(self) -> None:
        for listener in self._continue_listeners:
            listener()

    def _folder_library(self) -> FolderPlaying | None:
        """The folder library while it is on (with or without Plex)."""
        folders = self._folders
        return folders if folders is not None and folders.on else None

    def shelves(self) -> tuple[Shelf, ...]:
        """The shelves on: "plex" with Plex connected, "downloaded" with the folders on; Plex's
        first."""
        found: list[Shelf] = []
        if self._plex.connected:
            found.append("plex")
        if self._folder_library() is not None:
            found.append("downloaded")
        return tuple(found)

    @property
    def available(self) -> bool:
        """There is a library (Plex connected, or the folder library): the Library page shows
        on the switch."""
        return bool(self.shelves())

    def _shelf(self, shelf: Shelf | None) -> Shelf | None:
        """`shelf` while it is on (without one: the main one), else None."""
        on = self.shelves()
        if shelf is None:
            return on[0] if on else None
        return shelf if shelf in on else None

    async def contents(self, *, profile_id: int, shelf: Shelf | None = None) -> LibraryContents:
        """Every show and film of the shelf's last check (Plex's or the folders', never both),
        the shows with the person's follows and gaps; empty for a shelf that isn't on."""
        chosen = self._shelf(shelf)
        folders = self._folder_library()
        if chosen == "plex":
            titles = await self._plex.titles()
            checked_at = await self._plex.checked_at()
        elif chosen == "downloaded" and folders is not None:
            titles = await folders.titles()
            checked_at = await folders.checked_at()
        else:
            return LibraryContents()
        tracked = await self._library.tracked_ids(profile_id=profile_id)
        gaps: dict[int, int] = {}
        for entry in await self._library.gaps(profile_id=profile_id):
            if not entry.is_downloaded:
                gaps[entry.show.id] = gaps.get(entry.show.id, 0) + 1
        known = await self._library.cached_shows(
            title.show_id for title in titles if title.show_id is not None
        )
        shows = tuple(
            LibraryShow(
                title=title,
                following=title.show_id in tracked,
                gaps=gaps.get(title.show_id, 0) if title.show_id is not None else 0,
                ended=_ended(known.get(title.show_id) if title.show_id is not None else None),
            )
            for title in titles
            if title.kind == "show"
        )
        films = tuple(title for title in titles if title.kind == "movie")
        if chosen == "plex" and self._fixes is not None:
            films = await self._fixes.shown(films)
        return LibraryContents(shows=shows, films=films, checked_at=checked_at)

    async def continue_watching(
        self, shelf: Shelf | None = None, *, profile_id: int | None = None
    ) -> list[PlexContinue]:
        """The shelf's Continue watching row: Plex's (PlexService.continue_watching), or on
        Downloaded the folder library's for `profile_id` (a device's person; without it the
        selected person); none for a shelf that isn't on. Raises PlexError."""
        chosen = self._shelf(shelf)
        if chosen == "plex":
            return last_watched_first(await self._plex.continue_watching())
        folders = self._folder_library()
        if chosen != "downloaded" or folders is None:
            return []
        person = profile_id if profile_id is not None else self._person()
        return last_watched_first(await folders.continue_watching(profile_id=person))

    async def continue_watched(self, item: PlexContinue, *, profile_id: int | None = None) -> None:
        """A Continue watching card's video marked watched (owner's request 2026-12-01): the
        episode or film the card shows, in Plex (a scrobble) or, a folder library video, for
        `profile_id` (a device's person; without it the selected person). Raises PlexError."""
        video = item.video
        if is_folder_video(video):
            folders = self._folder_library()
            if folders is None:
                return
            person = profile_id if profile_id is not None else self._person()
            await folders.mark_watched(video, profile_id=person)
        else:
            await self._plex.mark_watched(video.key)
        log.info("Library: a Continue watching video marked watched")
        self._continue_changed()

    async def continue_removed(self, item: PlexContinue, *, profile_id: int | None = None) -> None:
        """A Continue watching card taken off without marking it watched (owner's request
        2026-12-01): Plex's own "Remove from Continue Watching", or, a folder library video, the
        person's place back to the start (`FolderPlaying.clear_place`). Raises PlexError."""
        video = item.video
        if is_folder_video(video):
            folders = self._folder_library()
            if folders is None:
                return
            person = profile_id if profile_id is not None else self._person()
            await folders.clear_place(video.key, profile_id=person)
        else:
            await self._plex.remove_from_continue_watching(video.key)
        log.info("Library: a Continue watching video taken off")
        self._continue_changed()

    async def fix_match(self, title: PlexTitle, tmdb_id: int) -> bool:
        """Plex's Fix match for a Plex film card, to the TMDB film `tmdb_id`, on the owner's
        click (owner's findings 2026-12-02); whether Plex found it and matched. Plex is checked
        again CHECK_AFTER_MATCH_S later (its own refresh takes a moment), then the page is told.
        Raises PlexError, and TMDBError for a film TMDB doesn't know or can't be asked about."""
        if self._fixes is None or title.kind != "movie" or from_folders(title):
            return False
        film = await self._fixes.film(tmdb_id)
        matched = await self._plex.fix_match(title.key, tmdb_id, name=film.title, year=film.year)
        if matched:
            task = asyncio.create_task(self._check_later())
            self._checks.add(task)
            task.add_done_callback(self._checks.discard)
        return matched

    async def _check_later(self) -> None:
        await asyncio.sleep(self._check_after_s)
        try:
            await self._plex.check(again=True)
        except Exception as exc:  # noqa: BLE001 - a background check: logged, never raised
            log.info("Library: the check after a fixed match didn't go (%s)", type(exc).__name__)
            return
        self._page_changed()

    async def follow(self, title: PlexTitle, *, profile_id: int) -> bool:
        """Follow a show from Plex; whether it was added. A show AirGrabber didn't know yet has
        Plex checked again, so its episodes count. A folder library title's show is read
        again by the folder library itself (`LibraryService.on_followed`), whatever its id."""
        result = await self._library.import_shows([follow_line(title)], profile_id=profile_id)
        if result.added and title.show_id is None:
            await self._plex.check(again=True)
        return bool(result.added or result.already_tracked)

    async def show(self, title: PlexTitle) -> Show | None:
        """The TVMaze show a show card opens: the cached one, else looked up by its ids or
        its name; None when TVMaze knows none."""
        return await self._library.find_show(
            show_id=title.show_id, tvdb_id=title.tvdb_id, imdb_id=title.imdb_id, name=title.title
        )


def _ended(show: Show | None) -> bool:
    return show is not None and (show.status or "").casefold() == "ended"


def last_watched_first(items: Sequence[PlexContinue]) -> list[PlexContinue]:
    """Continue watching newest first (owner's note 2026-11-29: "ordered last watched first"), by
    when each video was last watched; one without a time last, the rest in the order they came."""
    return sorted(
        items,
        key=lambda item: -(item.video.last_viewed_at or 0) if item.video.last_viewed_at else 1,
    )


def library_counts(contents: LibraryContents) -> tuple[int, int]:
    return len(contents.shows), len(contents.films)


def page_slice[T](items: Sequence[T], shown: int) -> tuple[Sequence[T], int]:
    """The first `shown` items and how many more there are."""
    return items[:shown], max(0, len(items) - shown)
