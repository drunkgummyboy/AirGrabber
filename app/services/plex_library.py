"""The Library page: what is in the library, as cards, on two shelves (only while there is
one; docs/folder-library/2026-11-16-alongside-plex-design.md), never mixed unless the owner
chose "One list" (below): "plex", what Plex has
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

One list (owner, 2026-12-10; docs/folder-library/2026-12-10-one-list-contract.md): while there
are both and `Settings.library_view` is "one" (`merged`), the shelf "all" is both together
(`merged_titles`): a title in both once, matched by its TMDB id, as Plex's card, with the
folder's title beside it (`LibraryContents.twins`); any other title as it is. Its Continue
watching is both rows, newest first, a video in both once; marking one watched or taking it
off reaches both. "plex" and "downloaded" keep answering as before.

The pure part (filters, sort, search, the cards' lines) is here too, tested without Tk. Nothing
here logs a title.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal

from app.i18n import N_, t, tn
from app.models import FIRST_PROFILE_ID, Show
from app.models.domain import TMDB_IMAGE_BASE
from app.models.plex import PlexContinue, PlexTitle
from app.services.folder_library.playing import (
    FolderPlaying,
    from_folders,
    is_folder_video,
    parse_item,
)
from app.services.library import LibraryService
from app.services.plex import CONTINUE_SIZE, PlexError, PlexService
from app.services.plex_film_fixes import FilmFixes

log = logging.getLogger(__name__)

# The Library page's two lists: what Plex has, what the user's own folders hold; and "all", both
# as one, only while the owner chose that (`PlexLibraryService.merged`).
Shelf = Literal["plex", "downloaded", "all"]
_RESOLUTION_RANK = {"SD": 0, "720p": 1, "1080p": 2, "4K": 3}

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
    # The one list only: a card that is in both, by its key (Plex's) → the folders' title.
    twins: Mapping[str, PlexTitle] = field(default_factory=dict)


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


def _resolution_rank(resolution: str | None) -> int:
    return _RESOLUTION_RANK.get(resolution or "", -1)


def _one_card(main: PlexTitle, copies: Sequence[PlexTitle], folder: PlexTitle) -> PlexTitle:
    """Plex's card of a title the folders have too, with what the folder copy adds."""
    both = (*copies, folder)
    changes: dict[str, object] = {
        "added_at": max((one.added_at for one in both if one.added_at is not None), default=None),
        "resolution": max((one.resolution for one in both), key=_resolution_rank),
        "seasons": max(main.seasons or 0, folder.seasons or 0) or None,
        "episodes": max(main.episodes or 0, folder.episodes or 0) or None,
        "year": main.year or folder.year,
        "show_id": main.show_id if main.show_id is not None else folder.show_id,
        "tvdb_id": main.tvdb_id if main.tvdb_id is not None else folder.tvdb_id,
        "imdb_id": main.imdb_id or folder.imdb_id,
    }
    if not main.thumb and not main.poster_path:
        changes["poster_path"] = folder.thumb  # TMDB's, as the folder's card shows it
    return main.model_copy(update=changes)


def merged_titles(
    plex: Sequence[PlexTitle], folders: Sequence[PlexTitle]
) -> tuple[list[PlexTitle], dict[str, PlexTitle]]:
    """Both as one list, and the folders' title of each card that is in both (by the card's key).

    A title in both (the same kind and TMDB id) is one card: Plex's (of several Plex copies the
    one with most episodes, then the best picture), the others of that title left out. A title
    without a TMDB id, or in one place only, is as it is."""
    copies: dict[tuple[str, int], list[PlexTitle]] = {}
    for title in plex:
        if title.tmdb_id is not None:
            copies.setdefault((title.kind, title.tmdb_id), []).append(title)
    twins: dict[str, PlexTitle] = {}
    cards: dict[str, PlexTitle] = {}
    left_out: set[str] = set()
    folders_only: list[PlexTitle] = []
    for folder in folders:
        found = copies.get((folder.kind, folder.tmdb_id)) if folder.tmdb_id is not None else None
        if not found:
            folders_only.append(folder)
            continue
        main = max(found, key=lambda one: (one.episodes or 0, _resolution_rank(one.resolution)))
        twins[main.key] = folder
        cards[main.key] = _one_card(main, found, folder)
        left_out.update(one.key for one in found if one.key != main.key)
    shown = [cards.get(title.key, title) for title in plex if title.key not in left_out]
    return shown + folders_only, twins


def card_sources(
    twins: Mapping[str, PlexTitle], title: PlexTitle
) -> tuple[Literal["plex", "downloaded"], ...]:
    """Where a card's title is: Plex, the folders ("downloaded") or both."""
    if title.key in twins:
        return ("plex", "downloaded")
    return ("downloaded",) if from_folders(title) else ("plex",)


def _spot(item: PlexContinue) -> tuple[str, int, int | None, int | None] | None:
    """The film or episode a Continue watching card shows, whichever copy: (kind, TMDB id,
    season, episode); None when it has no TMDB id."""
    parsed = parse_item(item.video.key)  # a folder video's key says it all
    if parsed is not None:
        return parsed
    tmdb_id = item.title.tmdb_id
    if tmdb_id is None:
        return None
    if item.title.kind == "movie":
        return "movie", tmdb_id, None, None
    if item.video.season is None or item.video.episode is None:
        return None
    return "episode", tmdb_id, item.video.season, item.video.episode


def one_row(plex: Sequence[PlexContinue], folders: Sequence[PlexContinue]) -> list[PlexContinue]:
    """Both Continue watching rows as one, newest first, a video in both once: the copy watched
    last, on a tie the folders'; at most CONTINUE_SIZE."""
    kept: list[PlexContinue] = []
    seen: set[tuple[str, int, int | None, int | None]] = set()
    for item in last_watched_first([*folders, *plex]):  # a stable sort: the folders' win a tie
        spot = _spot(item)
        if spot is not None:
            if spot in seen:
                continue
            seen.add(spot)
        kept.append(item)
    return kept[:CONTINUE_SIZE]


def without_next_ups(
    plex: Sequence[PlexContinue], folders: Sequence[PlexContinue]
) -> list[PlexContinue]:
    """The folders' row without its next-episode cards (no place in them) for a show Plex's own row
    already goes on in: Plex's say the same for what its account has seen, and a second card for
    the show would differ. A show Plex's row doesn't hold keeps its card."""
    in_plex = {item.title.tmdb_id for item in plex if item.title.tmdb_id is not None}
    return [
        item for item in folders
        if not (
            item.title.kind == "show" and item.video.view_offset_ms == 0 and not item.video.watched
            and item.title.tmdb_id in in_plex
        )
    ]


def _older(first: datetime | None, second: datetime | None) -> datetime | None:
    return min((one for one in (first, second) if one is not None), default=None)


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


def checked_text(when: datetime | None, *, folders: bool = False, both: bool = False) -> str:
    """"From Plex · checked 08:53", with the folder library (`folders`) "From your folders ·
    checked 08:53", and in the one list (`both`) "From Plex and your folders · checked 08:53"."""
    if both:
        if when is None:
            return t("From Plex and your folders")
        time = when.astimezone().strftime("%H:%M")
        return t("From Plex and your folders · checked {time}", time=time)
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
        one_list: Callable[[], bool] = lambda: False,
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
        self._one_list = one_list  # the owner chose "One list"
        self._was_merged = self.merged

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

    @property
    def can_merge(self) -> bool:
        """There are both Plex and the folders: only then is there a choice to make."""
        return len(self.shelves()) == 2

    @property
    def merged(self) -> bool:
        """The Library shows as one list: chosen, with both there."""
        return self.merged_for(None)

    def merged_for(self, one_list: bool | None) -> bool:
        """`merged` for a device with its own choice (`one_list`; None: the PC's). The methods
        below take the same `one_list`."""
        return (self._one_list() if one_list is None else one_list) and self.can_merge

    def settings_changed(self, _settings: object) -> None:
        """A SettingsService listener: the pages are told when one list becomes two, or back."""
        merged = self.merged
        if merged != self._was_merged:
            self._was_merged = merged
            self._page_changed()

    async def pairs(self, one_list: bool | None = None) -> dict[str, tuple[str, ...]] | None:
        """In the one list: each folder title Plex has too (its key → Plex's keys, the card's
        first), for a device that merges its own Plex list. None in two parts."""
        folders = self._folder_library()
        if not self.merged_for(one_list) or folders is None:
            return None
        plex = await self._plex.titles()
        _, twins = merged_titles(plex, await folders.titles())
        found: dict[str, tuple[str, ...]] = {}
        for key, folder in twins.items():
            others = (
                one.key
                for one in plex
                if (one.kind, one.tmdb_id) == (folder.kind, folder.tmdb_id) and one.key != key
            )
            found[folder.key] = (key, *others)
        return found

    def _shelf(self, shelf: Shelf | None, one_list: bool | None) -> Shelf | None:
        """`shelf` while it is on (without one: the main one), else None. "all" while merged,
        else (an outdated ask) the main one."""
        on = self.shelves()
        if shelf == "all":
            if self.merged_for(one_list):
                return "all"
            shelf = None
        if shelf is None:
            return on[0] if on else None
        return shelf if shelf in on else None

    async def contents(
        self, *, profile_id: int, shelf: Shelf | None = None, one_list: bool | None = None
    ) -> LibraryContents:
        """Every show and film of the shelf's last check (Plex's or the folders'; "all": both as
        one list, `merged_titles`), the shows with the person's follows and gaps; empty for a
        shelf that isn't on."""
        chosen = self._shelf(shelf, one_list)
        folders = self._folder_library()
        twins: dict[str, PlexTitle] = {}
        if chosen == "all" and folders is not None:
            in_plex = await self._plex.titles()
            if self._fixes is not None:  # before merging, so a card is shown as Plex's is
                films_in_plex = tuple(one for one in in_plex if one.kind == "movie")
                in_plex = [one for one in in_plex if one.kind != "movie"]
                in_plex.extend(await self._fixes.shown(films_in_plex))
            titles, twins = merged_titles(in_plex, await folders.titles())
            checked_at = _older(await self._plex.checked_at(), await folders.checked_at())
            titles = await self._counted(titles, twins)
        elif chosen == "plex":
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
        return LibraryContents(shows=shows, films=films, checked_at=checked_at, twins=twins)

    async def _counted(
        self, titles: list[PlexTitle], twins: Mapping[str, PlexTitle]
    ) -> list[PlexTitle]:
        """A show in both counts the episodes of both places together (as far as they are
        matched to TVMaze's)."""
        if not any(one.kind == "show" and one.key in twins for one in titles):
            return titles
        had = await self._library.had_counts()
        counted = []
        for title in titles:
            found = had.get(title.show_id) if title.show_id is not None else None
            if found is not None and title.kind == "show" and title.key in twins:
                seasons, episodes = found
                title = title.model_copy(
                    update={
                        "seasons": max(title.seasons or 0, seasons),
                        "episodes": max(title.episodes or 0, episodes),
                    }
                )
            counted.append(title)
        return counted

    async def continue_watching(
        self,
        shelf: Shelf | None = None,
        *,
        profile_id: int | None = None,
        one_list: bool | None = None,
    ) -> list[PlexContinue]:
        """The shelf's Continue watching row: Plex's (PlexService.continue_watching), or on
        Downloaded the folder library's for `profile_id` (a device's person; without it the
        selected person); "all": both as one (`one_row`; Plex not answering leaves the folders');
        none for a shelf that isn't on. Raises PlexError."""
        chosen = self._shelf(shelf, one_list)
        folders = self._folder_library()
        person = profile_id if profile_id is not None else self._person()
        if chosen == "all" and folders is not None:
            try:
                in_plex = await self._plex.continue_watching()
            except PlexError as exc:
                log.info("Library: Plex's Continue watching didn't read (%s)", type(exc).__name__)
                in_plex = []
            mine = await folders.continue_watching(profile_id=person)
            return one_row(in_plex, without_next_ups(in_plex, mine))
        if chosen == "plex":
            return last_watched_first(await self._plex.continue_watching())
        if chosen != "downloaded" or folders is None:
            return []
        return last_watched_first(await folders.continue_watching(profile_id=person))

    async def continue_watched(
        self, item: PlexContinue, *, profile_id: int | None = None, one_list: bool | None = None
    ) -> None:
        """A Continue watching card's video marked watched (owner's request 2026-12-01): the
        episode or film the card shows, in Plex (a scrobble) or, a folder library video, for
        `profile_id` (a device's person; without it the selected person). In the one list the
        other copy on its row too. Raises PlexError."""
        person = profile_id if profile_id is not None else self._person()
        for one in await self._copies(item, person, one_list):
            if is_folder_video(one.video):
                folders = self._folder_library()
                if folders is None:
                    return
                await folders.mark_watched(one.video, profile_id=person)
            else:
                await self._plex.mark_watched(one.video.key)
        log.info("Library: a Continue watching video marked watched")
        self._continue_changed()

    async def continue_removed(
        self, item: PlexContinue, *, profile_id: int | None = None, one_list: bool | None = None
    ) -> None:
        """A Continue watching card taken off without marking it watched (owner's request
        2026-12-01): Plex's own "Remove from Continue Watching", or, a folder library video, the
        person's place back to the start (`FolderPlaying.clear_place`). In the one list the
        other copy on its row too. Raises PlexError."""
        person = profile_id if profile_id is not None else self._person()
        for one in await self._copies(item, person, one_list):
            if is_folder_video(one.video):
                folders = self._folder_library()
                if folders is None:
                    return
                await folders.clear_place(one.video.key, profile_id=person)
            else:
                await self._plex.remove_from_continue_watching(one.video.key)
        log.info("Library: a Continue watching video taken off")
        self._continue_changed()

    async def _copies(
        self, item: PlexContinue, person: int, one_list: bool | None
    ) -> list[PlexContinue]:
        """The card, and in the one list the same video's card of the other row, read before
        either is changed (a changed one leaves its row)."""
        folders = self._folder_library()
        spot = _spot(item)
        if not self.merged_for(one_list) or folders is None or spot is None:
            return [item]
        if is_folder_video(item.video):
            try:
                others = await self._plex.continue_watching()
            except PlexError as exc:
                log.info("Library: Plex's Continue watching didn't read (%s)", type(exc).__name__)
                return [item]
        else:
            others = await folders.continue_watching(profile_id=person)
        twin = next((one for one in others if _spot(one) == spot), None)
        return [item] if twin is None else [item, twin]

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

    async def follow(
        self, title: PlexTitle, *, profile_id: int, auto_download: bool | None = None
    ) -> bool:
        """Follow a show from Plex; whether it was added. A show AirGrabber didn't know yet has
        Plex checked again, so its episodes count. A folder library title's show is read
        again by the folder library itself (`LibraryService.on_followed`), whatever its id."""
        result = await self._library.import_shows(
            [follow_line(title)], profile_id=profile_id, auto_download=auto_download
        )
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
