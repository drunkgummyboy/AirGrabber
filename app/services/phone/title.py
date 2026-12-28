"""The phone's title page: `GET /v1/title?kind=movie|series&id=<tmdb id>`
(docs/companion/2026-11-20-title-page-design.md).

A full film or series page for any TMDB title, also one the library hasn't (from find's results,
the actor page, the suggestions): exactly `/v1/find`'s result item for it (find.py's `items_of`,
which also remembers it as found, so a download, a follow or an episode list takes it as any
search result) plus the page's details: `backdrop_url`, `tagline`, `genres` (TMDB's English names
split as the library's route does), `rating`, `runtime` (films), `seasons` and `network`
(series), `certification` (films, the PC's region), `trailer` (YouTube's only), `trailers`
(added 2026-12-07: YouTube's trailers then teasers, best first, at most discovery.TRAILERS; what
to try next when one won't play inside the app) and `cast` (at
most TITLE_CAST, billing order, with TMDB's person id for the actor page). `overview` is the
extras' (the PC's language, English where TMDB has none) when there is one.

The title itself (`DiscoveryService.movie` / `show`) is required: TMDB doesn't know it, 404
`not_found`; no key or a refused key, 409 `no_tmdb_key` / `tmdb_key_refused`; TMDB out of reach,
502 `failed` (`/v1/person`'s answers and find's sentences). The extras, the English info and the
film's or series' details are optional: one TMDB can't give (but not for want of a key) only
leaves its fields empty or null.

Added 2026-11-30 (hello's `title_more`): `imdb_id`, `status` (TMDB's: "Released", "Returning Series", …),
a film's `digital_release` (the window's "Out digitally since …"), and with a library a film's `play_key` (what ▶
Play plays, `/v1/play/{key}`) and `plex_key` (Plex's ratingKey: Send to phone), found as the window finds them
(play_keys.py), null otherwise.

A film TMDB doesn't know any more (deleted or merged there: 404) that is on the device's person's watchlist
(added 2026-12-01: "Vengadores Endgame Encore", TMDB 1851733, deleted after it was put on a list) is answered
from the list's saved copy, as the window opens a list card from the card's own film: find's item for it plus the
page's keys, the TMDB-only parts empty, and `tmdb_gone: true` (the app can offer "Find it on TMDB…": `/v1/find`
with its title). Anything else TMDB doesn't know stays 404 `not_found`.

Added 2026-12-18 (hello's `title_similar`; contract in the Server notes): `similar`, at most SIMILAR_SHOWN
find-shaped items (found as every result is) from TMDB's recommendations of the title, TMDB's similar ones when
there are none; what Settings hides by language or genre and the title itself are left out. The key is absent when
there is nothing to show or TMDB couldn't say: it never fails the page, and a deleted film's list copy has none.

The log gets counts and kinds only: never a title, a TMDB id, a name or a character.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from app.i18n import t
from app.models import DiscoverShow, Movie, MovieDetails, TVDetails, WatchlistEntry
from app.models.domain import TitleExtras, TitleInfo, Video
from app.services.discover_hide import hidden_from
from app.services.discovery import ENGLISH, DiscoveryService
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.find import (
    PhoneFind,
    couldnt_search,
    key_refused_message,
    no_key_message,
    tmdb_trouble,
)
from app.services.phone.server import Handler, Reply, Request, bad_request, error_reply
from app.services.phone.suggestions import split_genres
from app.services.profiles import ProfileService
from app.services.settings import SettingsService
from app.services.tmdb import (
    TMDBAuthError,
    TMDBClient,
    TMDBError,
    TMDBNotConfigured,
    TMDBNotFound,
)

log = logging.getLogger(__name__)

TITLE_CAST = 15
SIMILAR_SHOWN = 12
_ID_DIGITS = 10  # longer is no TMDB id
_KINDS = ("movie", "series")

if TYPE_CHECKING:
    from app.services.phone.play_keys import PlayKeys

T = TypeVar("T")
D = TypeVar("D", MovieDetails, TVDetails)
M = TypeVar("M", Movie, DiscoverShow)


def _not_found() -> Reply:
    return error_reply(404, "not_found", t("AirGrabber couldn't find that title on TMDB."))


def _no_key() -> Reply:
    return error_reply(409, "no_tmdb_key", no_key_message())


def _not_asked(failure: BaseException) -> Reply:
    """No key, a refused key (409) or TMDB out of reach (502); anything but a TMDBError is
    raised again."""
    trouble = tmdb_trouble([failure], route="Phone title")
    if trouble == "no_key":
        return _no_key()
    if trouble == "key_refused":
        return error_reply(409, "tmdb_key_refused", key_refused_message())
    return couldnt_search()


def _fatal(result: object) -> bool:
    """A failure no part may swallow: no key, a refused key, cancellation or a bug."""
    return isinstance(result, BaseException) and (
        not isinstance(result, TMDBError)
        or isinstance(result, (TMDBNotConfigured, TMDBAuthError))
    )


def _told(result: T | BaseException, what: str) -> T | None:
    """An optional part's answer; None when TMDB couldn't give it (logged by its kind)."""
    if isinstance(result, BaseException):
        log.info("Phone title: no %s from TMDB: %s", what, type(result).__name__)
        return None
    return result


def _id_of(raw: str) -> int | None:
    if not (raw.isascii() and raw.isdigit() and len(raw) <= _ID_DIGITS):
        return None
    return int(raw) or None  # 0 is no TMDB id


def _video(video: Video | None) -> dict[str, str] | None:
    if video is None or video.watch_url is None:  # only YouTube's
        return None
    return {"youtube_key": video.key, "name": video.name}


def _trailers(extras: TitleExtras | None) -> list[dict[str, str]]:
    videos = extras.trailers if extras is not None else ()
    return [shown for shown in map(_video, videos) if shown is not None]


def _cast(extras: TitleExtras | None) -> list[dict[str, Any]]:
    if extras is None:
        return []
    return [
        {
            "name": member.name,
            "character": member.character,
            "photo_url": safe_poster(member.photo_url()),
            "tmdb_id": member.id,
        }
        for member in extras.cast[:TITLE_CAST]
    ]


def _age_of(details: MovieDetails | TVDetails | None) -> tuple[str, str] | None:
    """(the Dutch or Belgian age mark, its country) of a title's details, when it has one."""
    if details is None or details.age is None or details.age_country is None:
        return None
    return details.age, details.age_country


def _page(
    item: dict[str, Any],
    extras: TitleExtras | None,
    english: TitleInfo | None,
    *,
    runtime: int | None,
    seasons: int | None,
    network: str | None,
    certification: str | None,
    age: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """`item` (find's) with the page's details; the extras' info first, else the English one."""
    info = extras.info if extras is not None else english
    tagline = (extras.info.tagline if extras is not None else "") or (
        english.tagline if english is not None else ""
    )
    page = {
        **item,
        "backdrop_url": safe_poster(info.backdrop_url()) if info is not None else None,
        "tagline": tagline or None,
        "genres": split_genres(english.genres) if english is not None else [],
        "rating": round(info.vote_average, 1) if info is not None and info.vote_count else None,
        "runtime": runtime,
        "seasons": seasons,
        "network": network,
        "certification": certification or None,
        # the Dutch age mark, else the Belgian one (the TV; hello's `age_mark`); the US certification stays
        "age": age[0] if age else None,
        "age_country": age[1] if age else None,
        "trailer": _video(extras.trailer if extras is not None else None),
        "trailers": _trailers(extras),
        "cast": _cast(extras),
    }
    if extras is not None and extras.info.overview:
        page["overview"] = extras.info.overview
    return page


class _Lists(Protocol):
    async def by_release_of(self, profile_id: int) -> tuple[WatchlistEntry, ...]: ...


def on_list(watchlist: _Lists) -> Callable[[int, int], Awaitable[WatchlistEntry | None]]:
    """A film on a person's list by its TMDB id (WatchlistService.by_release_of), for a film TMDB
    no longer has."""

    async def stored(tmdb_id: int, person: int) -> WatchlistEntry | None:
        entries = await watchlist.by_release_of(person)
        return next((entry for entry in entries if entry.movie.id == tmdb_id), None)

    return stored


class PhoneTitle:
    def __init__(
        self,
        find: PhoneFind,
        discovery: DiscoveryService,
        tmdb: TMDBClient,
        profiles: ProfileService,
        play_keys: PlayKeys | None = None,
        stored_film: Callable[[int, int], Awaitable[WatchlistEntry | None]] | None = None,
        settings: SettingsService | None = None,
    ) -> None:
        """`tmdb`: the title's English info (its genres, as the library's route) and its similar
        titles; `play_keys`: a film's ▶ Play and Plex keys (None: none); `settings`: what is hidden
        from `similar` (None: nothing)."""
        self._find = find
        self._discovery = discovery
        self._tmdb = tmdb
        self._profiles = profiles
        self._play_keys = play_keys
        self._settings = settings
        # A film on the person's list by its TMDB id (tmdb id, person) -> its entry; None: not there.
        self._stored_film = stored_film

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/title"): self._title}

    async def _title(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        kind = request.query.get("kind", "")
        tmdb_id = _id_of(request.query.get("id", ""))
        if kind not in _KINDS or tmdb_id is None:
            return bad_request()
        if not self._discovery.has_tmdb_key:
            return _no_key()
        person = request.phone.profile_id
        if kind == "movie":
            return await self._film(tmdb_id, person)
        return await self._series(tmdb_id, person)

    async def _film(self, tmdb_id: int, person: int) -> Reply:
        got = await self._gather(
            self._discovery.movie(tmdb_id),
            self._discovery.movie_extras(tmdb_id),
            self._tmdb.movie_info(tmdb_id, language=ENGLISH),
            self._discovery.movie_details(tmdb_id),
            self._similar("movie", tmdb_id, person),
        )
        if isinstance(got, Reply):
            if got.status == 404 and self._stored_film is not None:
                entry = await self._stored_film(tmdb_id, person)
                if entry is not None:
                    return await self._gone_film(entry, person)
            return got
        movie, extras, english, details, similar = got
        [item], _ = await self._find.items_of([movie], [], person, keep_gone=True)
        info = extras.info if extras is not None else english
        runtime = (info.runtime if info is not None else None) or (
            details.runtime if details is not None else None
        )
        page = _page(
            item,
            extras,
            english,
            runtime=runtime,
            seasons=None,
            network=None,
            certification=details.certification if details is not None else None,
            age=_age_of(details),
        )
        imdb_id = details.imdb_id if details is not None else None
        digital = details.digital_release if details is not None else None
        play_key = plex_key = None
        if self._play_keys is not None:
            play_key, plex_key = await self._play_keys.film(tmdb_id, imdb_id)
        page.update(
            imdb_id=imdb_id,
            status=info.status if info is not None else None,
            digital_release=digital.isoformat() if digital is not None else None,
            play_key=play_key,
            plex_key=plex_key,
        )
        if similar:
            page["similar"] = similar
        _log(page)
        return Reply(200, page)

    async def _gone_film(self, entry: WatchlistEntry, person: int) -> Reply:
        """A film TMDB deleted, from the person's list's saved copy (see the module docstring)."""
        movie = entry.movie
        [item], _ = await self._find.items_of([movie], [], person, keep_gone=True)
        page = _page(
            item, None, None, runtime=None, seasons=None, network=None, certification=None
        )
        play_key = plex_key = None
        imdb_id = entry.imdb_id or movie.imdb_id
        if self._play_keys is not None:
            play_key, plex_key = await self._play_keys.film(movie.id, imdb_id)
        digital = entry.digital_release
        page.update(
            imdb_id=imdb_id,
            status=None,
            digital_release=digital.isoformat() if digital is not None else None,
            play_key=play_key,
            plex_key=plex_key,
            tmdb_gone=True,
        )
        log.info("Phone title: a film TMDB no longer has, from the list's copy")
        return Reply(200, page)

    async def _series(self, tmdb_id: int, person: int) -> Reply:
        got = await self._gather(
            self._discovery.show(tmdb_id),
            self._discovery.tv_extras(tmdb_id),
            self._tmdb.tv_info(tmdb_id, language=ENGLISH),
            self._discovery.tv_details(tmdb_id),
            self._similar("series", tmdb_id, person),
        )
        if isinstance(got, Reply):
            return got
        show, extras, english, details, similar = got
        _, [item] = await self._find.items_of([], [show], person, keep_gone=True)
        info = extras.info if extras is not None else english
        seasons = (info.seasons if info is not None else None) or (
            details.number_of_seasons if details is not None else None
        )
        networks = details.networks if details is not None else ()
        page = _page(
            item,
            extras,
            english,
            runtime=None,
            seasons=seasons,
            network=networks[0] if networks else None,
            certification=None,
            age=_age_of(details),
        )
        page.update(
            imdb_id=details.imdb_id if details is not None else None,
            status=(info.status if info is not None else None)
            or (details.status if details is not None else None),
        )
        if similar:
            page["similar"] = similar
        _log(page)
        return Reply(200, page)

    async def _gather(
        self,
        title: Awaitable[T],
        extras: Awaitable[TitleExtras],
        english: Awaitable[TitleInfo],
        details: Awaitable[D],
        similar: Awaitable[list[dict[str, Any]]],
    ) -> tuple[T, TitleExtras | None, TitleInfo | None, D | None, list[dict[str, Any]]] | Reply:
        """The title and its optional parts at once; a Reply when the title can't be had or
        TMDB can't be asked at all."""
        got_title, got_extras, got_english, got_details, got_similar = await asyncio.gather(
            title, extras, english, details, similar, return_exceptions=True
        )
        if isinstance(got_title, TMDBNotFound):
            log.info("Phone title: not on TMDB")
            return _not_found()
        if isinstance(got_title, BaseException):
            return _not_asked(got_title)
        for part in (got_extras, got_english, got_details, got_similar):
            if _fatal(part):
                assert isinstance(part, BaseException)
                return _not_asked(part)
        return (
            got_title,
            _told(got_extras, "extras"),
            _told(got_english, "English info"),
            _told(got_details, "details"),
            _told(got_similar, "similar titles") or [],
        )

    async def _similar(self, kind: str, tmdb_id: int, person: int) -> list[dict[str, Any]]:
        """The title's `similar` items (see the module docstring); none when TMDB can't say."""
        hidden = hidden_from(self._settings.current) if self._settings is not None else None
        films: list[Movie] = []
        shows: list[DiscoverShow] = []
        try:
            if kind == "movie":
                films = await _first_given(
                    self._tmdb.movie_recommendations, self._tmdb.movie_similar, tmdb_id
                )
                films = [
                    one
                    for one in films
                    if one.id != tmdb_id and (hidden is None or not hidden.film(one))
                ][:SIMILAR_SHOWN]
            else:
                shows = await _first_given(
                    self._tmdb.tv_recommendations, self._tmdb.tv_similar, tmdb_id
                )
                shows = [
                    one
                    for one in shows
                    if one.id != tmdb_id and (hidden is None or not hidden.show(one))
                ][:SIMILAR_SHOWN]
        except (TMDBNotConfigured, TMDBAuthError):
            raise
        except TMDBError as exc:
            log.info("Phone title: no similar titles from TMDB: %s", type(exc).__name__)
            return []
        if not films and not shows:
            return []
        found_films, found_shows = await self._find.items_of(films, shows, person)
        return found_films + found_shows


async def _first_given(
    first: Callable[[int], Awaitable[list[M]]],
    fallback: Callable[[int], Awaitable[list[M]]],
    tmdb_id: int,
) -> list[M]:
    """`first`'s list; `fallback`'s when it is empty or TMDB couldn't give it (no key and a
    refused key are raised: they would fail the fallback too)."""
    try:
        picks = await first(tmdb_id)
    except (TMDBNotConfigured, TMDBAuthError):
        raise
    except TMDBError as exc:
        log.info("Phone title: no recommendations from TMDB: %s", type(exc).__name__)
        picks = []
    return picks or await fallback(tmdb_id)


def _log(page: dict[str, Any]) -> None:
    log.info(
        "Phone title: a %s page, %d cast, %s trailer, %d similar",
        page["kind"],
        len(page["cast"]),
        "a" if page["trailer"] is not None else "no",
        len(page.get("similar", ())),
    )
