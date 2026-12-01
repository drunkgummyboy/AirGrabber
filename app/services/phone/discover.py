"""`GET /v1/discover` and `GET /v1/discover/more`: the PC window's Discover (series) and Movies shelves
for the desktop app (contract docs/companion/2026-11-30-discover-shelves-contract.md; hello's
`"discover_shelves": true`).

The shelves come from the same `DiscoveryService` dashboards as the window's pages
(app/ui/views/discover_view.py, movie_view.py), in the same order, with the same titles, colours
(`tone`) and See more (films only: the window's Discover page has none). Everything is sent;
the device filters as the window does, on what it loaded, without asking again (genre chips,
the series' services, the hide switch), so what See more added stays when the filter changes.
Each item therefore says its chips (`genres`, app/services/shelf_filter.py's ids) and, for a
series, where it airs (`services`, TMDB's network names, from its details as the window's
service menu has them). `words` holds the window's sentences, translated; `{genre}` and
`{service}` are left for the device to fill in.

What the phone's person follows (`following`) is theirs; what is had (`had`, `only_in_folders`
beside Plex) is never said without a library (`can_hide` is then false for films: there is
nothing to hide). Every film and series offered here, See more's too, is honoured by the routes
a tap goes to: `POST /v1/download` (`Suggestions.remember`), `POST /v1/follow` and the series
page, and the watchlist's ★ (`PhoneFind.offer_films`).

Any paired device may ask (no library needed). No TMDB key or a refused one: 409 `no_tmdb_key`
/ `tmdb_key_refused`; TMDB out of reach: 502 `failed`; each with the window's sentence. The
log gets counts and kinds only: never a title, a name or a TMDB id.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from app.i18n import N_, t
from app.models import DiscoverShowEntry, Movie, MovieDetails, TVDetails
from app.models.plex import PlexShows
from app.services.discovery import MOVIE_SHELVES, DiscoveryService
from app.services.library import LibraryService
from app.services.library_source import folders_on
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.find import PhoneFind
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply
from app.services.phone.suggestions import Suggestions, as_entry, details_of
from app.services.profiles import ProfileService
from app.services.settings import SettingsService
from app.services.shelf_filter import (
    ALL_SERVICES,
    ALL_TEXT,
    HIDE_FOLLOWED_TEXT,
    HIDE_OWNED_TEXT,
    MOVIE_GENRES,
    TV_GENRES,
    Genre,
    genre_name,
    genres_of,
)
from app.services.tmdb import TMDBAuthError, TMDBError, TMDBNotConfigured
from app.services.watchlist import WatchlistService, is_out

log = logging.getLogger(__name__)

Tone = Literal["hot", "new", "muted"]

_POSTER_SIZE = "w342"
_MAX_PAGE = 500  # TMDB's own last page
_KINDS = ("series", "movie")

# The window's words (app/ui/views/discover_view.py, movie_view.py, shelves.py).
NO_KEY_TEXT = N_("Add your TMDB API key in ⚙ Settings to see trending, airing and upcoming titles.")
KEY_REFUSED_TEXT = N_("Check the key in ⚙ Settings.")
OUT_OF_REACH_TEXT = N_("AirGrabber couldn't reach TMDB just now, so try again in a moment.")
FOLLOWED_TIP = N_("Hides the shows you already follow")
HAD_TIP_PLEX = N_("Hides the films you have in Plex (your watchlist always stays)")
HAD_TIP_FOLDERS = N_("Hides the films you have in your library (your watchlist always stays)")


@dataclass(frozen=True, slots=True)
class _Shelf:
    key: str
    icon: str
    title: str
    tone: Tone


_SERIES_SHELVES = (
    _Shelf("trending", "🔥", N_("Trending This Week"), "hot"),
    _Shelf("on_air", "📺", N_("Currently Airing"), "muted"),
    _Shelf("premieres", "🌟", N_("Upcoming Premieres"), "new"),
)
_BECAUSE = _Shelf("because", "💡", N_("Because you follow {name}"), "muted")
_MOVIE_SHELVES = (
    _Shelf("just_dropped", "📀", N_("Just Dropped (Digital)"), "new"),
    _Shelf("trending", "🔥", N_("Trending Movies"), "hot"),
    _Shelf("upcoming", "📅", N_("Upcoming Digital"), "muted"),
)
assert tuple(shelf.key for shelf in _MOVIE_SHELVES) == MOVIE_SHELVES


def chip_id(genre: Genre) -> str:
    """A genre chip's id: "action", "sci_fi"."""
    return genre.name.lower()


def _rating(vote_average: float, vote_count: int) -> float | None:
    """TMDB's average vote, or None without any votes (the window's cards say nothing then)."""
    return round(vote_average, 1) if vote_count else None


def _chips(genre_ids: Iterable[int], table: Mapping[int, Genre]) -> list[str]:
    """The item's chips, in the bar's order."""
    found = genres_of(genre_ids, table)
    return [chip_id(genre) for genre in Genre if genre in found]


def _words(kind: str, *, folders: bool) -> dict[str, str]:
    """The window's sentences, translated. `{genre}` / `{service}`: the chip's or the service's name,
    filled in by the device."""
    if kind == "series":
        hide, tip = HIDE_FOLLOWED_TEXT, FOLLOWED_TIP
        all_hidden = N_("You already follow every show here.")
    else:
        hide, tip = HIDE_OWNED_TEXT, HAD_TIP_FOLDERS if folders else HAD_TIP_PLEX
        all_hidden = N_("You already have every film here.")
    every = t(ALL_TEXT)
    return {
        "all": every,
        "all_services": t(ALL_SERVICES),
        "hide": t(hide),
        "hide_tip": t(tip),
        "all_hidden": t(all_hidden),
        "nothing_in": t(
            "Nothing in {genre} here right now. Pick another genre or {all}.",
            genre="{genre}",
            all=every,
        ),
        "nothing_new_in": t(
            "Nothing new in {genre} here right now. Pick another genre or {all}.",
            genre="{genre}",
            all=every,
        ),
        "nothing_from": t(
            "Nothing from {service} here right now. Pick another service or {all}.",
            service="{service}",
            all=t(ALL_SERVICES),
        ),
        "see_more": t("See more"),
        "loading": t("Loading…"),
    }


def service_list(sources: Iterable[Sequence[str]]) -> list[str]:
    """The services to choose from: those with the most shows here first, then by name (the
    window's `service_names`)."""
    counts: dict[str, int] = {}
    for names in sources:
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    return sorted(counts, key=lambda name: (-counts[name], name.casefold()))


class PhoneDiscover:
    def __init__(
        self,
        discovery: DiscoveryService,
        library: LibraryService,
        watchlist: WatchlistService,
        profiles: ProfileService,
        suggestions: Suggestions,
        find: PhoneFind,
        settings: SettingsService,
        *,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        """`settings`: whether the folders count (the films' hide tip says "your library" then,
        as the window's does); `now`: an aware instant whose time zone decides which day "today"
        is; for tests."""
        self._discovery = discovery
        self._library = library
        self._watchlist = watchlist
        self._profiles = profiles
        self._suggestions = suggestions
        self._find = find
        self._settings = settings
        self._now = now

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/discover"): self._discover,
            ("GET", "/v1/discover/more"): self._more,
        }

    # -- the page --------------------------------------------------------------------------------

    async def _discover(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        kind = request.query.get("kind")
        refresh = request.query.get("refresh", "0")
        if kind not in _KINDS or refresh not in ("0", "1"):
            return bad_request()
        force = refresh == "1"
        try:
            if kind == "series":
                body = await self._series(person, force=force)
            else:
                body = await self._movies(person, force=force)
        except TMDBError as exc:
            return _not_asked(exc)
        shelves = body["shelves"]
        log.info(
            "Phone discover: %s, %d shelves, %d items",
            kind,
            len(shelves),
            sum(len(shelf["items"]) for shelf in shelves),
        )
        return Reply(200, body)

    async def _series(self, person: int, *, force: bool) -> dict[str, Any]:
        board = await self._discovery.tv_dashboard(profile_id=person, force=force)
        lists: list[tuple[_Shelf, str, tuple[DiscoverShowEntry, ...]]] = [
            (shelf, t(shelf.title), getattr(board, shelf.key)) for shelf in _SERIES_SHELVES
        ]
        if board.because:
            title = t(_BECAUSE.title, name=board.because_name)
            lists.append((_BECAUSE, title, board.because))
        entries = [entry for _, _, shelf in lists for entry in shelf]
        self._suggestions.remember(shows=[entry.show for entry in entries])
        details = await details_of(
            self._discovery.tv_details, dict.fromkeys(entry.show.id for entry in entries)
        )
        plex = await self._discovery.plex_shows()
        failed = set(board.failed)
        return {
            "kind": "series",
            "can_hide": True,
            "genres": self._genres(),
            "services": [
                {"id": name, "name": name}
                for name in service_list(found.networks for found in details.values())
            ],
            "words": _words("series", folders=False),
            "shelves": [
                _shelf_body(
                    shelf,
                    title,
                    [_show_item(entry, details.get(entry.show.id), plex) for entry in items],
                    failed=shelf.key in failed,
                    more=False,
                )
                for shelf, title, items in lists
            ],
        }

    async def _movies(self, person: int, *, force: bool) -> dict[str, Any]:
        board = await self._discovery.movie_dashboard(force=force)
        films = [movie for shelf in _MOVIE_SHELVES for movie in getattr(board, shelf.key)]
        items = await self._film_items(films, person, board.in_plex, board.in_folders)
        failed = set(board.failed)
        shelves = []
        for shelf in _MOVIE_SHELVES:
            movies: tuple[Movie, ...] = getattr(board, shelf.key)
            shelves.append(
                _shelf_body(
                    shelf,
                    t(shelf.title),
                    [items[movie.id] for movie in movies],
                    failed=shelf.key in failed,
                    more=shelf.key in board.more,
                )
            )
        return {
            "kind": "movie",
            "listing": board.listing,
            "can_hide": board.plex_connected,
            "genres": self._genres(),
            "services": [],
            "words": _words("movie", folders=folders_on(self._settings.current)),
            "shelves": shelves,
        }

    async def _film_items(
        self,
        films: Sequence[Movie],
        person: int,
        in_plex: frozenset[int],
        in_folders: frozenset[int],
    ) -> dict[int, dict[str, Any]]:
        """The films as items, by TMDB id; each remembered as offered."""
        unique = list({movie.id: movie for movie in films}.values())
        self._suggestions.remember(films=unique)
        self._find.offer_films(unique)
        details = await details_of(self._discovery.movie_details, [movie.id for movie in unique])
        listed = {entry.movie_id for entry in await self._watchlist.by_release_of(person)}
        now = self._now()
        return {
            movie.id: _film_item(
                movie,
                details.get(movie.id),
                now,
                listed=movie.id in listed,
                had=movie.id in in_plex or movie.id in in_folders,
                only_in_folders=movie.id in in_folders,
            )
            for movie in unique
        }

    @staticmethod
    def _genres() -> list[dict[str, str]]:
        return [{"id": chip_id(genre), "name": genre_name(genre)} for genre in Genre]

    # -- See more --------------------------------------------------------------------------------

    async def _more(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        query = request.query
        shelf = query.get("shelf", "")
        page = _whole(query.get("page", ""), _MAX_PAGE)
        listing = _whole(query.get("listing", "0"), None)
        if query.get("kind") != "movie" or shelf not in MOVIE_SHELVES:
            return bad_request()  # the window's Discover (series) page has no See more
        if page is None or page < 2 or listing is None:
            return bad_request()
        try:
            found = await self._discovery.more_movies(shelf, page, listing=listing)
        except TMDBError as exc:
            return _not_asked(exc)
        items = await self._film_items(
            found.movies, request.phone.profile_id, found.in_plex, found.in_folders
        )
        log.info("Phone discover: a shelf's next page, %d films", len(found.movies))
        return Reply(
            200, {"items": [items[movie.id] for movie in found.movies], "more": found.more}
        )


def _whole(text: str, most: int | None) -> int | None:
    """A whole number of at most `most` (and 9 digits), or None."""
    if not text.isdigit() or len(text) > 9:
        return None
    value = int(text)
    return value if most is None or value <= most else None


def _shelf_body(
    shelf: _Shelf, title: str, items: list[dict[str, Any]], *, failed: bool, more: bool
) -> dict[str, Any]:
    return {
        "key": shelf.key,
        "icon": shelf.icon,
        "title": title,
        "tone": shelf.tone,
        "failed": failed,
        "failed_text": t("Couldn't load {title} right now.", title=title) if failed else None,
        "more_failed_text": t("Couldn't load more of {title} right now.", title=title),
        "items": [] if failed else items,
        "more": more and not failed,
    }


def _date(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _show_item(
    entry: DiscoverShowEntry, details: TVDetails | None, plex: PlexShows
) -> dict[str, Any]:
    show = entry.show
    networks = details.networks if details is not None else ()
    had = details is not None and plex.has(details.tvdb_id, details.imdb_id)
    return {
        "kind": "series",
        "id": show.id,
        "title": show.name,
        "year": show.year,
        "date": _date(show.first_air_date),
        "rating": _rating(show.vote_average, show.vote_count),
        "poster_url": safe_poster(show.poster_url(_POSTER_SIZE)),
        "overview": show.overview,
        "genres": _chips(show.genre_ids, TV_GENRES),
        "network": networks[0] if networks else None,
        "services": list(networks),
        "following": entry.is_tracked,
        "had": had,
        "only_in_folders": had
        and details is not None
        and plex.only_in_folders(details.tvdb_id, details.imdb_id),
    }


def _film_item(
    movie: Movie,
    details: MovieDetails | None,
    now: datetime,
    *,
    listed: bool,
    had: bool,
    only_in_folders: bool,
) -> dict[str, Any]:
    return {
        "kind": "movie",
        "id": movie.id,
        "title": movie.title,
        "year": movie.year,
        "date": _date(movie.release_date),
        "rating": _rating(movie.vote_average, movie.vote_count),
        "poster_url": safe_poster(movie.poster_url(_POSTER_SIZE)),
        "overview": movie.overview,
        "genres": _chips(movie.genre_ids, MOVIE_GENRES),
        "out": is_out(as_entry(movie, details, now), now.date()),
        "on_watchlist": listed,
        "had": had,
        "only_in_folders": only_in_folders,
    }


def _not_asked(failure: TMDBError) -> Reply:
    """No key, a refused key (409) or TMDB out of reach (502), in the window's words."""
    if isinstance(failure, TMDBNotConfigured):
        return error_reply(409, "no_tmdb_key", t(NO_KEY_TEXT))
    if isinstance(failure, TMDBAuthError):
        return error_reply(409, "tmdb_key_refused", t(KEY_REFUSED_TEXT))
    log.info("Phone discover: TMDB couldn't be asked: %s", type(failure).__name__)
    return error_reply(502, "failed", t(OUT_OF_REACH_TEXT))
