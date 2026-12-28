"""`GET /v1/for-you`: the four rows that replace "Because you follow …" on the apps' home (owner's request
2026-12-22; hello's `for_you_waiting`, `for_you_finish`, `for_you_coming_back`, `for_you_hidden_gems`; the
contract is the "For you" note in the Server team's notes folder). `GET /v1/discover?kind=series` still serves
its `because` shelf for apps from before.

- `waiting` "Waiting on your shelf": titles in the library (Plex's and the folders') the device's person never
  started, the oldest added first. Library cards, as `/v1/library-page` has them (+ `kind`, `shelf`).
- `finish` "Finish what you started": shows the person stopped partway through, the one watched last first,
  each with `left` (episodes still to watch) and `left_text`; a show they are up to date on is left out.
- `coming_back` "Coming back soon": shows the person follows that have a new season, dated (the next episode
  that airs is its first, `state` "dated", `date`, `days`, soonest first) or only announced (the news band
  noticed TMDB counting a new season: `state` "announced", `date` null), after the dated ones.
- `hidden_gems` "Hidden gems for you": highly rated, little-known films and series in the genres the person
  watches most (TMDB's discover with a vote floor and ceiling and a popularity ceiling,
  `DiscoveryService.gem_films` / `gem_shows`), as `/v1/find` items (+ `rating`); what is had, on its way, or
  followed is left out, and so is what Settings' hidden languages and genres leave out of discovery.

A row with nothing in it is left out, so is one that can't be worked out (no library, no TMDB key, TMDB out of
reach); the route itself answers 200 `{"rows": []}` then. Any paired device may ask, a library or not.

Whose state: the folder library's is the device's own person's (`watch_places`); Plex's is the Plex account's
(Plex keeps no AirGrabber persons: its Continue watching is shared the same way), told by the check Plex
already makes (`WatchBook`); a Plex title Plex hasn't been asked about yet (right after a start) is never
claimed unstarted. TMDB is asked only from this PC. The log gets counts only: never a title, a genre, a name
or a TMDB id.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import date, datetime, timedelta
from itertools import zip_longest
from typing import Any, Protocol

from app.i18n import N_, t, tn
from app.models import CalendarEntry, DiscoverShow, Movie, Show
from app.models.news import NewsStore
from app.models.plex import PlexTitle
from app.services.discovery import DiscoveryService
from app.services.folder_library.playing import from_folders
from app.services.library import LibraryService
from app.services.phone.card_details import CardDetails
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.find import PhoneFind
from app.services.phone.library_page import film_card, show_card
from app.services.phone.server import Handler, Reply, Request
from app.services.plex_library import LibraryContents, LibraryShow, Shelf
from app.services.profiles import ProfileService
from app.services.spotlight import air_moment
from app.services.tmdb import TMDBError
from app.services.watch_book import PlaceCount, WatchBook, WatchCount

log = logging.getLogger(__name__)

ROWS = ("waiting", "finish", "coming_back", "hidden_gems")
ROW_SIZE = 20
GEM_ROW_SIZE = 12
GEM_GENRES = 3  # the genres the person watches most that the gems are asked for
COMING_DAYS = 400  # how far ahead a season's first episode counts as dated
RENEWED_DAYS = 14  # how long a noticed "a new season counted" stays an announcement

# (icon, title, tone) as the discover shelves have them (`tone`: hot / new / muted).
_LOOKS: dict[str, tuple[str, str, str]] = {
    "waiting": ("📚", N_("Waiting on your shelf"), "muted"),
    "finish": ("▶️", N_("Finish what you started"), "hot"),
    "coming_back": ("📅", N_("Coming back soon"), "new"),
    "hidden_gems": ("💎", N_("Hidden gems for you"), "muted"),
}

# The library's English genre names (Plex's tags, TMDB's split ones: genre_book.py) → TMDB's ids for
# (films, series). A genre TMDB has for one kind only gives nothing for the other.
_GENRE_IDS: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = {
    "action": ((28,), (10759,)),
    "adventure": ((12,), (10759,)),
    "animation": ((16,), (16,)),
    "comedy": ((35,), (35,)),
    "crime": ((80,), (80,)),
    "documentary": ((99,), (99,)),
    "drama": ((18,), (18,)),
    "family": ((10751,), (10751,)),
    "fantasy": ((14,), (10765,)),
    "history": ((36,), ()),
    "horror": ((27,), ()),
    "kids": ((), (10762,)),
    "music": ((10402,), ()),
    "mystery": ((9648,), (9648,)),
    "romance": ((10749,), ()),
    "science fiction": ((878,), (10765,)),
    "thriller": ((53,), ()),
    "war": ((10752,), (10768,)),
    "western": ((37,), (37,)),
}


class LibraryLists(Protocol):
    """PlexLibraryService: the shelves on and what is on them."""

    def shelves(self) -> tuple[Shelf, ...]: ...

    def merged_for(self, one_list: bool | None) -> bool: ...

    async def contents(
        self, *, profile_id: int, shelf: Shelf | None = None, one_list: bool | None = None
    ) -> LibraryContents: ...


class Places(Protocol):
    """FolderPlaying: the folder library's own person's places."""

    async def watch_counts(self, *, profile_id: int) -> dict[tuple[str, int], PlaceCount]: ...


class Genres(Protocol):
    """GenreBook: a title's English genres as far as they are known."""

    def of(self, title: PlexTitle) -> tuple[str, ...]: ...


class _Card:
    """A title of the library as one of the rows' cards, with what is known of its watching."""

    __slots__ = ("card", "count", "known", "title")

    def __init__(
        self,
        title: PlexTitle,
        card: dict[str, Any],
        viewed: int,
        partial: int,
        total: int,
        last: datetime | None,
        known: bool,
    ) -> None:
        self.title = title
        self.card = card
        self.count = (viewed, partial, total, last)
        self.known = known

    @property
    def viewed(self) -> int:
        return self.count[0]

    @property
    def partial(self) -> int:
        return self.count[1]

    @property
    def total(self) -> int:
        return self.count[2]

    @property
    def last(self) -> datetime | None:
        return self.count[3]

    @property
    def started(self) -> bool:
        return self.viewed > 0 or self.partial > 0


class PhoneForYou:
    def __init__(
        self,
        library: LibraryLists,
        folders: Places,
        watched: WatchBook,
        genres: Genres,
        shows: LibraryService,
        news: Callable[[], NewsStore],
        discovery: DiscoveryService,
        find: PhoneFind,
        profiles: ProfileService,
        *,
        tmdb_id_of: Callable[[Show], Awaitable[int | None]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        details: CardDetails | None = None,
    ) -> None:
        """`news`: what the news band kept (its noticed changes); `tmdb_id_of`: a followed (TVMaze) show's
        TMDB id, as the title page opens it (find.remembering); `now`: an aware instant whose time zone
        decides which day "today" is; for tests."""
        self._library = library
        self._folders = folders
        self._watched = watched
        self._genres = genres
        self._shows = shows
        self._news = news
        self._discovery = discovery
        self._find = find
        self._profiles = profiles
        self._tmdb_id_of = tmdb_id_of
        self._now = now
        self._details = details

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/for-you"): self._rows}

    async def _rows(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        cards = await self._cards(person, request.phone.one_list)
        made: dict[str, list[dict[str, Any]]] = {
            "waiting": self._waiting(cards),
            "finish": self._finish(cards),
            "coming_back": await self._coming_back(person),
            "hidden_gems": await self._gems(person, cards),
        }
        rows = [_row(key, made[key]) for key in ROWS if made[key]]
        if self._details is not None and request.query.get("details") == "1":
            for row in rows:  # story, scene picture, genres, rating, length (card_details.py)
                self._details.add(row["items"])
        log.info("For you: %d rows, %d items", len(rows), sum(len(row["items"]) for row in rows))
        return Reply(200, {"rows": rows})

    # -- the library's cards --------------------------------------------------------------------

    async def _cards(self, person: int, one_list: bool | None) -> list[_Card]:
        """Every title on the shelves, once, with what the person (or Plex) has watched of it."""
        shelves: tuple[Shelf, ...] = self._library.shelves()
        if not shelves:
            return []
        parts: tuple[Shelf, ...] = ("all",) if self._library.merged_for(one_list) else shelves
        places = await self._folders.watch_counts(profile_id=person)
        found: dict[tuple[str, object], _Card] = {}
        for shelf in parts:
            contents = await self._library.contents(profile_id=person, shelf=shelf, one_list=one_list)
            titles: list[tuple[PlexTitle, dict[str, Any]]] = [
                (card.title, _show(card, contents)) for card in contents.shows
            ]
            titles += [(film, _film(film, contents)) for film in contents.films]
            for title, card in titles:
                identity = (title.kind, title.tmdb_id if title.tmdb_id is not None else title.key)
                if identity in found:
                    continue
                card["shelf"] = shelf
                found[identity] = self._card(title, card, places)
        return list(found.values())

    def _card(
        self, title: PlexTitle, card: dict[str, Any], places: dict[tuple[str, int], PlaceCount]
    ) -> _Card:
        plex: WatchCount | None = None if from_folders(title) else self._watched.of(title)
        folder = places.get((title.kind, title.tmdb_id)) if title.tmdb_id is not None else None
        viewed = max(plex.viewed if plex else 0, folder.viewed if folder else 0)
        partial = folder.partial if folder else 0
        total = max(plex.total if plex else 0, title.episodes or 0)
        lasts = [one for one in (plex.last if plex else None, folder.last if folder else None) if one]
        # Plex not asked yet (a start): nothing is said of its titles, unless the folders already did.
        known = plex is not None or from_folders(title) or folder is not None
        return _Card(title, card, viewed, partial, total, max(lasts, default=None), known)

    # -- the rows ------------------------------------------------------------------------------

    @staticmethod
    def _waiting(cards: Sequence[_Card]) -> list[dict[str, Any]]:
        never = [one for one in cards if one.known and not one.started]
        never.sort(key=lambda one: (one.title.added_at is None, one.title.added_at, one.title.title))
        return [one.card for one in never[:ROW_SIZE]]

    @staticmethod
    def _finish(cards: Sequence[_Card]) -> list[dict[str, Any]]:
        partway = [
            one
            for one in cards
            if one.title.kind == "show" and one.known and one.started and one.total - one.viewed > 0
        ]
        partway.sort(key=lambda one: (one.last is None, -(one.last.timestamp() if one.last else 0)))
        return [
            {
                **one.card,
                "watched": one.viewed,
                "left": (left := one.total - one.viewed),
                "left_text": tn("{n} episode left", "{n} episodes left", left),
            }
            for one in partway[:ROW_SIZE]
        ]

    async def _coming_back(self, person: int) -> list[dict[str, Any]]:
        today = self._now().date()
        zone = self._now().tzinfo
        entries = await self._shows.calendar(
            today, today + timedelta(days=COMING_DAYS), profile_id=person
        )
        upcoming: dict[int, tuple[date, CalendarEntry]] = {}
        for entry in sorted(entries, key=_airs(zone)):
            if entry.episode.type != "regular" or entry.episode.number is None:
                continue
            day, _ = air_moment(entry.episode, zone)
            if day is not None and day >= today and entry.show.id not in upcoming:
                upcoming[entry.show.id] = (day, entry)
        dated = [
            (entry.show, entry.episode.season, day, (day - today).days)
            for day, entry in upcoming.values()
            if entry.episode.number == 1 and entry.episode.season >= 2
        ]
        dated.sort(key=lambda one: (one[3], one[0].name))
        coming = [*dated, *await self._announced(person, today, upcoming)]
        return [
            _coming(show, season, day, days, await self._tmdb(show))
            for show, season, day, days in coming
        ]

    async def _tmdb(self, show: Show) -> int | None:
        """The show's TMDB id (what its title page opens by); None when TMDB can't place it."""
        if self._tmdb_id_of is None:
            return None
        try:
            return await self._tmdb_id_of(show)
        except TMDBError:
            return None

    async def _announced(
        self, person: int, today: date, upcoming: dict[int, tuple[date, CalendarEntry]]
    ) -> list[tuple[Show, int | None, None, None]]:
        """A followed show TMDB counts a new season of (the news band noticed), no date yet and nothing
        else of it airing; the newest announcement first."""
        followed = {entry.show.id: entry.show for entry in await self._shows.tracked(profile_id=person)}
        cutoff = today - timedelta(days=RENEWED_DAYS)
        announced: dict[int, tuple[date, int | None]] = {}
        for event in self._news().events:
            show_id = event.title.id
            if (
                event.code != "renewed"
                or event.title.media != "series"
                or show_id not in followed
                or show_id in upcoming
                or event.seen < cutoff
            ):
                continue
            if show_id not in announced or event.seen > announced[show_id][0]:
                announced[show_id] = (event.seen, event.season)
        ordered = sorted(announced.items(), key=lambda one: (-one[1][0].toordinal(), one[0]))
        return [(followed[show_id], season, None, None) for show_id, (_, season) in ordered]

    async def _gems(self, person: int, cards: Sequence[_Card]) -> list[dict[str, Any]]:
        names: Counter[str] = Counter()
        for one in cards:
            if one.known and one.started:
                names.update(name.casefold() for name in self._genres.of(one.title))
        ranked = sorted((name for name in names if name in _GENRE_IDS), key=lambda n: (-names[n], n))
        chosen = ranked[:GEM_GENRES]
        film_ids = sorted({i for name in chosen for i in _GENRE_IDS[name][0]})
        show_ids = sorted({i for name in chosen for i in _GENRE_IDS[name][1]})
        if not chosen:
            return []
        try:
            films = await self._discovery.gem_films(film_ids) if film_ids else ()
            shows = await self._discovery.gem_shows(show_ids) if show_ids else ()
            film_items, show_items = await self._find.items_of(films, shows, person)
        except TMDBError as exc:  # no key, a refused key or TMDB out of reach: the row isn't made
            log.info("For you: no hidden gems (%s)", type(exc).__name__)
            return []
        ratings = _ratings(films, shows)
        items = [
            {**one, "rating": ratings.get((one["kind"], one["id"]))}
            for one in _mixed(film_items, show_items)
            if one.get("state") not in {"in_library", "downloading", "following"}
        ]
        return items[:GEM_ROW_SIZE]


def _row(key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    icon, title, tone = _LOOKS[key]
    return {"key": key, "icon": icon, "title": t(title), "tone": tone, "items": items}


def _show(card: LibraryShow, contents: LibraryContents) -> dict[str, Any]:
    return {**show_card(card, contents.twins), "kind": "show"}


def _film(title: PlexTitle, contents: LibraryContents) -> dict[str, Any]:
    return {**film_card(title, contents.twins), "kind": "movie"}


def _airs(zone: Any) -> Callable[[CalendarEntry], tuple[date, int, int]]:
    def key(entry: CalendarEntry) -> tuple[date, int, int]:
        day, _ = air_moment(entry.episode, zone)
        return day or date.max, entry.episode.season, entry.episode.number or 0

    return key


def _coming(
    show: Show, season: int | None, day: date | None, days: int | None, tmdb_id: int | None
) -> dict[str, Any]:
    return {
        "kind": "series",
        "show_id": show.id,
        "tmdb_id": tmdb_id,
        "title": show.name,
        "year": show.year,
        "poster_url": safe_poster(show.poster_url),
        "season": season,
        "season_text": t("Season {n}", n=season) if season else "",
        "date": day.isoformat() if day is not None else None,
        "days": days,
        "state": "dated" if day is not None else "announced",
    }


def _ratings(
    films: Iterable[Movie], shows: Iterable[DiscoverShow]
) -> dict[tuple[str, int], float | None]:
    found: dict[tuple[str, int], float | None] = {}
    for movie in films:
        found[("movie", movie.id)] = round(movie.vote_average, 1) if movie.vote_count else None
    for show in shows:
        found[("series", show.id)] = round(show.vote_average, 1) if show.vote_count else None
    return found


def _mixed(
    films: Sequence[dict[str, Any]], shows: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A film, a series, a film …: neither kind crowds the other out of a short row."""
    return [one for pair in zip_longest(films, shows) for one in pair if one is not None]
