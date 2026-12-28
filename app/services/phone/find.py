"""Find on the phone: films and series by name, also what the library hasn't
(docs/companion/2026-11-18-find-design.md).

- `GET /v1/find?q=<text>`: TMDB's films, then its series (`/search/movie`, `/search/tv`), at most
  FIND_LIMIT of each in TMDB's order, with what the PC knows of each (`state`) and whether it's
  out. The text is stripped and must be SHORTEST to LONGEST characters. Without a TMDB key (or
  with one TMDB refuses) the answer is empty and says so; TMDB out of reach is a plain 502. One
  title TMDB can't detail just keeps its simplest answer (out, not had by an outside id): never an
  error.
- `GET /v1/find/series/{id}`: a found series' numbered episodes by season (no specials), through
  its TVMaze counterpart (`DiscoveryService.resolve`) and `LibraryService.show_details` (a show
  nobody follows is fetched from TVMaze and kept in memory, nothing stored). Besides `following`
  and `seasons` (each episode with its air `date`, null when unknown): the show's `overview`
  (TMDB's, else TVMaze's), `network`, `poster_url`, `status` (as `/v1/shows`: shows.py's
  `show_status`) and `auto_download` (its switch while followed, else null); old phones read
  none of these (docs/companion/2026-11-23-tracking-contract.md).
- `POST /v1/follow {"id"}`: follow a found (or suggested) series for the phone's own person. Library
  managers' phones only since 2026-12-09 (a viewer's gets 403 `not_manager`; so does fix-match).
  Answers without a library too since 2026-12-10 (the others here need one).
- `POST /v1/shows/{id}/fix-match {"tvmaze_id"}` (added 2026-12-07, hello's `fix_show_match`): the
  window's "Fix match" for a show matched to the wrong TVMaze one, for the device's person: the
  given TVMaze show is followed, and the one followed under this TMDB `{id}` (if any) is not any
  more. `{id}`: followed, found or handed out, as `/v1/follow`. → `{"message", "id"}` (the new
  show's TMDB id, or null); 404 `no_such_show`; 502 `failed` (no address in the message).

Every `id` is a **TMDB id**. Only what was found can be fetched: what `/v1/find` answered is
remembered for this run (per kind, by TMDB id, the newest FOUND_KEEP each), and an episode list, a
follow or a download (`PhoneDownloads`: a found film, a found series' `season` or
`found_episode`) asks for one of those, or for a series the suggestions offered, or (an episode
list, a series' download) for one the phone's person follows (the tablet's My shows, shows.py:
its TMDB id as `DiscoveryService.show_tmdb_id` says). Anything else is 410: after a restart the
phone searches again. Nothing is ever searched for by text a phone sent
to a download, or any phone could download anything by naming it.

A title this run doesn't remember (the PC restarted since the phone searched) is asked of TMDB by its id
alone (`_look_up_show`, `film`): what a new search would have found, kept as found from then on, and
none the person couldn't have searched for (an adult title is left out, as the searches leave it out). A
TMDB that doesn't know the id is still 410 `no_longer_there`; hello's `find_by_id` says the PC does this
(2026-12-21, owner: "why dont it research it?").

States. Film: `in_library` (Plex or the folders) beats `downloading` (AirGrabber grabbed it)
beats `on_list` (the phone's person's watchlist) beats `new`. Series: `in_library` beats
`following` (the phone's person follows it, as Discover tells: its TVMaze match or its name) beats
`new`. Episode: `in_library` beats `downloading` (in the download history, itself or its season's
pack) beats `new`. Without a library nothing is had (and the phone connection answers 409 anyway).
A `downloading` film or episode also says how far it is (`progress`, progress.py); the others
carry no `progress`. The actor page (person.py) lists its credits as these results (`items_of`),
so they are found too.

What's had of a series counts whether AirGrabber's shows cache knows the show or not (Plex's and
the folders' episode rows hold only shows it knows): Plex's show by its TMDB, TheTVDB or IMDb id
among the last check's titles (`PlexService.titles`), its episodes read from Plex itself for an
episode list (`PlexService.episodes`, under its screen time limit; a Plex that doesn't answer
counts nothing, never an error), and the folders' files of that TMDB id (`library_files`), besides
the cached episodes' own marks (`LibraryService.had_episodes`).

The log gets counts and kinds only: never the search text, a title or a TMDB id (a search is
something a person typed). A `poster_url` that could hold a secret isn't sent.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeGuard, TypeVar

from app.i18n import N_, t
from app.models import (
    DiscoverShow,
    Episode,
    GrabTarget,
    MediaType,
    Movie,
    MovieDetails,
    Show,
    ShowDetails,
)
from app.database import LibraryFileRepository
from app.models.folder_library import LibraryFile
from app.models.plex import PlexFilms, PlexTitle
from app.services.approvals import Ask, Subject
from app.services.discovery import DiscoveryService, NoTVMazeMatch
from app.services.download_status import DownloadStatusService
from app.services.downloads import DownloadService
from app.services.library import JUST_GRABBED, LibraryService
from app.services.library_source import folders_on
from app.services.phone.asking import CANT_TEXT, AskRule
from app.services.phone.coming_up import person_gone, safe_poster
from app.services.phone.progress import Progress, progress_now
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    auto_download_for,
    bad_request,
    error_reply,
    follow_only,
)
from app.services.phone.shows import ID_DIGITS, show_status, tmdb_id_in
from app.services.phone.suggestions import (
    Suggestions,
    as_entry,
    cant_find,
    details_of,
    no_lookup,
)
from app.services.plex import PlexError, PlexService, plex_connected
from app.services.search import normalize_text
from app.services.profiles import ProfileService
from app.services.settings import SettingsService
from app.services.tmdb import TMDBAuthError, TMDBError, TMDBNotConfigured, TMDBNotFound
from app.services.tvmaze import TVMazeError, TVMazeNotFound
from app.services.watchlist import WatchlistService, is_out

if TYPE_CHECKING:
    from app.services.phone.play_keys import EpisodeWatch, PlayKeys

log = logging.getLogger(__name__)

FIND_LIMIT = 10  # of each kind
FOUND_KEEP = 500  # of each kind, the newest
SHORTEST = 2
LONGEST = 100
_MOST_EPISODES = 100  # a file named "S01E01-E99" covers at most this many
_POSTER_SIZE = "w342"

FilmState = Literal["in_library", "downloading", "on_list", "new"]
SeriesState = Literal["in_library", "following", "new"]
EpisodeState = Literal["in_library", "downloading", "new"]
HaveWhere = Literal["plex", "folders", "left"]  # an episode's `have`: where it is, or left a while ago


@dataclass(frozen=True, slots=True)
class _Had:
    """A series' episodes had, (season, number) each: Plex's, the folders' (not Plex's), and the
    ones that left the folders lately (in neither)."""

    plex: frozenset[tuple[int, int]]
    folders: frozenset[tuple[int, int]]
    left: frozenset[tuple[int, int]]


def _season_counts(episodes: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """What a season's episodes are, one each: in Plex, in the user's folders, on their way
    (`downloading`), left the folders, not fetched and out (`missing`), not out yet (`later`).
    Their sum is the season's episode count."""
    counts = dict.fromkeys(("plex", "folders", "downloading", "left", "missing", "later"), 0)
    for one in episodes:
        if one["state"] == "in_library":
            counts["plex" if one.get("have") == "plex" else "folders"] += 1
        elif one["state"] == "downloading":
            counts["downloading"] += 1
        elif one.get("have") == "left":
            counts["left"] += 1
        elif one["out"]:
            counts["missing"] += 1
        else:
            counts["later"] += 1
    return counts


def _season_summary(counts: Mapping[str, int]) -> str:
    """The season's one line: "5 in Plex · 4 on their way · 1 missing" (a count of 0 is left out)."""
    parts = (
        ("plex", N_("{n} in Plex")),
        ("folders", N_("{n} in your folders")),
        ("downloading", N_("{n} on its way")),
        ("left", N_("{n} left your folders")),
        ("missing", N_("{n} missing")),
    )
    return " · ".join(t(text, n=counts[key]) for key, text in parts if counts[key])

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class FoundFilm:
    """A film found here, ready to search for."""

    movie: Movie
    imdb_id: str | None
    out: bool


class _Newest(Generic[T]):
    """What was found, by TMDB id; the newest FOUND_KEEP are kept."""

    def __init__(self, heard: Callable[[T], object] | None = None) -> None:
        """`heard`: told of each item kept."""
        self._heard = heard
        self._items: OrderedDict[int, T] = OrderedDict()

    def keep(self, id: int, item: T) -> None:
        self._items.pop(id, None)  # found again: the newest
        self._items[id] = item
        if self._heard is not None:
            self._heard(item)
        while len(self._items) > FOUND_KEEP:
            self._items.popitem(last=False)

    def get(self, id: int) -> T | None:
        return self._items.get(id)


def _minutes(milliseconds: int | None) -> int | None:
    """A length in whole minutes (at least one); None when it isn't known."""
    return max(1, (milliseconds + 30_000) // 60_000) if milliseconds else None


def _watch_fields(episode: Episode | None, watch: EpisodeWatch | None) -> dict[str, Any]:
    """The TV's extras of an episode or a special (docs/companion/2026-12-26-tv-episodes-contract.md):
    its picture (TVMaze's, when it has one), its length (the copy that counts, else TVMaze's runtime),
    the seen mark and the place of that copy. Without a copy there is nothing to say, and nothing said
    is *not known* (null), never unseen."""
    length = _minutes(watch.length_ms) if watch is not None else None
    if length is None and episode is not None and episode.runtime:
        length = episode.runtime
    return {
        "still_url": safe_poster(episode.image_url) if episode is not None else None,
        "length_min": length,
        "seen": watch.seen if watch is not None else None,
        "position_ms": watch.position_ms if watch is not None else None,
        "seen_in": watch.where if watch is not None else None,
        "watch_key": watch.key if watch is not None else None,
    }


def _specials(
    episodes: Sequence[Episode],
    watching: Mapping[tuple[int, int], EpisodeWatch],
    keys: Mapping[tuple[int, int], str],
) -> list[dict[str, Any]]:
    """The specials the copies hold (Plex's and the folders' season 0), by number: what the TV
    lists as its Specials. TVMaze's own specials (no number) lend their date and picture to the one
    with the same name; one the library has no copy of isn't listed (nothing to play)."""
    named = {
        normalize_text(one.name): one for one in episodes if one.number is None and one.name
    }
    numbered = {one.number for one in episodes if one.season == 0 and one.number is not None}
    found: list[dict[str, Any]] = []
    for (season, number), watch in sorted(watching.items()):
        if season != 0 or number in numbered:
            continue
        folded = normalize_text(watch.name)
        lent = named.get(folded) if folded else None
        found.append(
            {
                "number": number,
                "name": watch.name,
                "date": lent.air_date.isoformat() if lent is not None and lent.air_date else None,
                "play_key": keys.get((0, number)),
                **_watch_fields(lent, watch),
            }
        )
    return found


def _whole_number(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def search_again() -> Reply:
    """For what this run's searches didn't find (or no longer remember)."""
    return error_reply(
        410, "no_longer_there", t("That search isn't there any more, so search again.")
    )


TMDBTrouble = Literal["no_key", "key_refused", "out_of_reach"]


def no_key_message() -> str:
    return t("Searching needs a TMDB key: add one in AirGrabber's Settings.")


def key_refused_message() -> str:
    return t("TMDB refused the key in AirGrabber's Settings, so check it there.")


def couldnt_search() -> Reply:
    """TMDB out of reach: a plain 502."""
    message = t("AirGrabber couldn't search just now, so try again in a moment.")
    return error_reply(502, "failed", message)


def tmdb_trouble(failures: Sequence[BaseException], *, route: str) -> TMDBTrouble:
    """Why TMDB couldn't be asked (at least one of `failures`): no key, a refused key, or out
    of reach (logged by its kind under `route`, "Phone find"). Anything but a TMDBError is
    raised again."""
    for failure in failures:
        if not isinstance(failure, TMDBError):
            raise failure
    if any(isinstance(failure, TMDBNotConfigured) for failure in failures):
        return "no_key"
    if any(isinstance(failure, TMDBAuthError) for failure in failures):
        return "key_refused"
    log.info("%s: TMDB couldn't be asked: %s", route, type(failures[0]).__name__)
    return "out_of_reach"


def _no_key() -> Reply:
    return Reply(200, {"results": [], "message": no_key_message()})


def _key_refused() -> Reply:
    return Reply(200, {"results": [], "message": key_refused_message()})


def _same_show(title: PlexTitle, tmdb_id: int, tvdb_id: int | None, imdb_id: str | None) -> bool:
    """A Plex show is this series: by its TMDB id, else TheTVDB's or IMDb's (as `match_scan`)."""
    return title.kind == "show" and (
        title.tmdb_id == tmdb_id
        or (tvdb_id is not None and title.tvdb_id == tvdb_id)
        or (imdb_id is not None and title.imdb_id == imdb_id)
    )


def _file_episodes(files: list[LibraryFile]) -> set[tuple[int, int]]:
    """(season, number) of each episode the folders' files hold ("S01E02-E03": both)."""
    had: set[tuple[int, int]] = set()
    for file in files:
        if file.season is None or file.episode is None:
            continue
        end = max(file.episode_end or file.episode, file.episode)
        last = min(end, file.episode + _MOST_EPISODES)
        had.update((file.season, number) for number in range(file.episode, last + 1))
    return had


# An address in an error's text: never handed to a device (the fix-match's 502).
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"]+")


def _now_tracking(show: Show, tmdb_id: int | None) -> Reply:
    message = t("Now tracking {name} (TVMaze {id})", name=show.name, id=show.id)
    return Reply(200, {"message": message, "id": tmdb_id})


def _cant_follow(title: str) -> Reply:
    message = t("AirGrabber can't find {title} to follow, so choose something else.", title=title)
    return error_reply(502, "failed", message)


def _found_film(movie: Movie, details: MovieDetails | None, now: datetime) -> FoundFilm:
    """Out as a list entry would be; without TMDB's details simply out (a search then says)."""
    if details is None:
        return FoundFilm(movie, movie.imdb_id, True)
    out = is_out(as_entry(movie, details, now), now.date())
    return FoundFilm(movie, details.imdb_id or movie.imdb_id, out)


def _item(
    kind: str,
    id: int,
    title: str,
    year: int | None,
    poster: str | None,
    overview: str,
    state: str,
    out: bool,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": id,
        "title": title,
        "year": year,
        "poster_url": safe_poster(poster),
        "overview": overview,
        "state": state,
        "out": out,
    }


def _apart(show: Show, other: Show) -> str:
    """A show's name, with its year when the other has the same one."""
    if show.name.casefold() == other.name.casefold() and show.premiered is not None:
        return f"{show.name} ({show.premiered.year})"
    return show.name


class PhoneFind:
    def __init__(
        self,
        library: LibraryService,
        watchlist: WatchlistService,
        discovery: DiscoveryService,
        downloads: DownloadService,
        profiles: ProfileService,
        suggestions: Suggestions,
        *,
        settings: SettingsService,
        plex: PlexService,
        files: LibraryFileRepository,
        status: DownloadStatusService,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        on_film: Callable[[Movie], object] | None = None,
    ) -> None:
        """`on_film`: told of each film found (its poster is known from then on; FilmPosters.learn).
        `plex`, `files`: what Plex and the folders have of a series the shows cache doesn't
        know. `status`: the Downloads page, only its `latest` read (`progress`). `now`: an aware
        instant, whose time zone decides which day "today" is; for tests."""
        self._settings = settings
        self._status = status
        self._plex = plex
        self._files = files
        self._library = library
        self._watchlist = watchlist
        self._discovery = discovery
        self._downloads = downloads
        self._profiles = profiles
        self._suggestions = suggestions
        self._now = now
        self._films: _Newest[Movie] = _Newest(on_film)
        self._shows: _Newest[DiscoverShow] = _Newest()
        # Series the tracking pages handed out this run (My shows, the week, a show's page): their
        # TMDB id → TVMaze id, so /v1/follow can follow one again after an unfollow (2026-11-29).
        self._handed: _Newest[int] = _Newest()
        # ▶ Play's key per (season, episode) of a TVMaze show (play_keys.py; set by the wiring).
        self.episode_keys: PlayKeys | None = None

    def remembering(
        self, lookup: Callable[[Show], Awaitable[int | None]]
    ) -> Callable[[Show], Awaitable[int | None]]:
        """`lookup` (a TVMaze show's TMDB id), keeping each answer as a series handed out this
        run: what shows.py and coming_up.py give the phone."""

        async def tmdb_id_of(show: Show) -> int | None:
            tmdb_id = await lookup(show)
            if tmdb_id is not None:
                self._handed.keep(tmdb_id, show.id)
            return tmdb_id

        return tmdb_id_of

    def routes(self) -> dict[tuple[str, str], Handler]:
        """All answer without a library too (2026-12-11)."""
        return {
            ("GET", "/v1/find"): self._find,
            ("GET", "/v1/find/series/{id}"): self._episodes,
            ("POST", "/v1/shows/{id}/fix-match"): follow_only(self._fix_match),
            ("POST", "/v1/follow"): follow_only(self._follow),
        }

    # -- searching -------------------------------------------------------------------------------

    async def _find(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        text = request.query.get("q", "").strip()
        if not SHORTEST <= len(text) <= LONGEST:
            return bad_request()
        if not self._discovery.has_tmdb_key:
            return _no_key()
        films, shows = await asyncio.gather(
            self._discovery.search_movies(text, limit=FIND_LIMIT),
            self._discovery.search_shows(text, limit=FIND_LIMIT),
            return_exceptions=True,
        )
        if isinstance(films, BaseException) or isinstance(shows, BaseException):
            return _not_searched(films, shows)
        films, shows = films[:FIND_LIMIT], shows[:FIND_LIMIT]
        film_items, series_items = await self.items_of(films, shows, person)
        results = [*film_items, *series_items]
        log.info("Phone find: %d films and %d series found", len(film_items), len(series_items))
        if not results:
            message = t("Nothing was found by that name, so try other words.")
            return Reply(200, {"results": [], "message": message})
        return Reply(200, {"results": results})

    async def items_of(
        self,
        films: Sequence[Movie],
        shows: Sequence[DiscoverShow],
        person: int,
        *,
        keep_gone: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """These films' and series' result items, in their order, as `person` sees them; each
        is remembered as found from here on (the actor page's credits too). One TMDB doesn't know
        any more (its details answer 404: deleted or merged there, e.g. "Vengadores Endgame
        Encore", 2026-12-01) is left out, unless `keep_gone` (a title page asking for that one);
        a series only where its details are fetched anyway (with Plex's outside ids)."""
        for movie in films:
            self._films.keep(movie.id, movie)
        for show in shows:
            self._shows.keep(show.id, show)
        return (
            await self._film_items(films, person, keep_gone),
            await self._series_items(shows, person, keep_gone),
        )

    async def _film_items(
        self, films: Sequence[Movie], person: int, keep_gone: bool
    ) -> list[dict[str, Any]]:
        if not films:
            return []
        now = self._now()
        progress = progress_now(self._status)
        gone: set[int] = set()
        details = await details_of(
            self._discovery.movie_details, [movie.id for movie in films], gone
        )
        if not keep_gone:
            films = [movie for movie in films if movie.id not in gone]
        plex = await self._library.plex_films()
        listed = {entry.movie_id for entry in await self._watchlist.by_release_of(person)}
        items = []
        for movie in films:
            found = _found_film(movie, details.get(movie.id), now)
            state = await self._film_state(found, plex, listed, progress, now)
            item = _item(
                "movie",
                movie.id,
                movie.title,
                movie.year,
                movie.poster_url(_POSTER_SIZE),
                movie.overview,
                state,
                found.out,
            )
            if state == "downloading":
                item["progress"] = progress.film(movie.id)
            items.append(item)
        return items

    async def _film_state(
        self,
        found: FoundFilm,
        plex: PlexFilms,
        listed: set[int],
        progress: Progress,
        now: datetime,
    ) -> FilmState:
        movie_id = found.movie.id
        if plex.has(movie_id, found.imdb_id):
            return "in_library"
        target = GrabTarget(media_type=MediaType.MOVIE, media_id=movie_id)
        # In the history, and still on the Downloads page (on its way or finished there) or just
        # grabbed: an older grab that left the page (cleared, lost by the program) is not on its
        # way (2026-12-19, as the episodes').
        if await self._downloads.has_grabbed(target) and (
            progress.film_listed(movie_id)
            or await self._downloads.film_grabbed_since(movie_id, now - JUST_GRABBED)
        ):
            return "downloading"
        return "on_list" if movie_id in listed else "new"

    async def _series_items(
        self, shows: Sequence[DiscoverShow], person: int, keep_gone: bool
    ) -> list[dict[str, Any]]:
        if not shows:
            return []
        today = self._now().date()
        plex = await self._library.plex_shows()
        in_plex = await self._plex_shows()
        gone: set[int] = set()
        details = (  # the outside ids take a call per show, cached by Discovery
            await details_of(self._discovery.tv_details, [show.id for show in shows], gone)
            if plex.tvdb or plex.imdb or in_plex
            else {}
        )
        if not keep_gone:
            shows = [show for show in shows if show.id not in gone]
        followed = await self._discovery.tracked_matcher(person)
        items = []
        for show in shows:
            ids = details.get(show.id)
            tvdb_id, imdb_id = (ids.tvdb_id, ids.imdb_id) if ids is not None else (None, None)
            state: SeriesState
            if (
                plex.has(tvdb_id, imdb_id)
                or any(_same_show(title, show.id, tvdb_id, imdb_id) for title in in_plex)
                or await self._in_folders(show.id)
            ):
                state = "in_library"
            else:
                state = "following" if followed(show) else "new"
            out = show.first_air_date is None or show.first_air_date <= today
            items.append(
                _item(
                    "series",
                    show.id,
                    show.name,
                    show.year,
                    show.poster_url(_POSTER_SIZE),
                    show.overview,
                    state,
                    out,
                )
            )
        return items

    # -- what's had of a series ------------------------------------------------------------------

    async def _plex_shows(self) -> list[PlexTitle]:
        """Plex's shows as the last check stored them (all of them, known here or not); none
        without Plex."""
        if not plex_connected(self._settings.current):
            return []
        return [title for title in await self._plex.titles() if title.kind == "show"]

    async def _in_folders(self, tmdb_id: int) -> bool:
        if not folders_on(self._settings.current):
            return False
        return bool(await self._files.of_title("episode", tmdb_id))

    async def _had(self, tmdb_id: int, details: ShowDetails) -> _Had:
        """(season, number) of the series' episodes had, by where: the cached episodes' marks,
        Plex's own list of that show's episodes, and the folders' files of its TMDB id. `left`:
        gone from the folders a day or two ago, still counted as had elsewhere (the calendar, the
        automatic downloads) but with nothing to play."""
        in_plex_ids, in_folder_ids, left_ids = await self._library.had_split(details.show.id)

        def numbers(ids: frozenset[int]) -> set[tuple[int, int]]:
            return {
                (episode.season, episode.number)
                for episode in details.episodes
                if episode.id in ids and episode.number is not None
            }

        plex = numbers(in_plex_ids) | await self._plex_episodes(tmdb_id, details.show)
        folders = numbers(in_folder_ids)
        if folders_on(self._settings.current):
            folders |= _file_episodes(await self._files.of_title("episode", tmdb_id))
        return _Had(frozenset(plex), frozenset(folders - plex), frozenset(numbers(left_ids) - plex - folders))

    async def _plex_episodes(self, tmdb_id: int, show: Show) -> set[tuple[int, int]]:
        """What Plex has of the series now, read from Plex itself; nothing when it doesn't hold
        the show or doesn't answer in time."""
        titles = await self._plex_shows()
        if not titles:
            return set()
        ids = (await details_of(self._discovery.tv_details, [tmdb_id])).get(tmdb_id)
        tvdb_id = show.tvdb_id or (ids.tvdb_id if ids is not None else None)
        imdb_id = show.imdb_id or (ids.imdb_id if ids is not None else None)
        title = next(
            (
                one
                for one in titles
                if one.show_id == show.id or _same_show(one, tmdb_id, tvdb_id, imdb_id)
            ),
            None,
        )
        if title is None:
            return set()
        try:
            episodes = await self._plex.episodes(title)
        except PlexError as exc:
            log.info("Phone find: Plex's episodes not read: %s", type(exc).__name__)
            return set()
        return {
            (episode.season, episode.episode)
            for episode in episodes
            if episode.season is not None and episode.episode is not None
        }

    # -- what was found, for the other routes ----------------------------------------------------

    def offer_films(self, films: Iterable[Movie]) -> None:
        """Films another page offered this run (the Discover shelves, discover.py): kept as found,
        so the watchlist's ★ takes them as it takes a search's."""
        for movie in films:
            self._films.keep(movie.id, movie)

    def remembered(self, tmdb_id: int) -> dict[str, Any]:
        """What this run knows of a found or offered title, to keep with a request ("Ask first"),
        so it can still be done after a restart."""
        offered_film, offered_show = self._suggestions.remembered(tmdb_id)
        movie = self._films.get(tmdb_id) or offered_film
        show = self._shows.get(tmdb_id) or offered_show
        return {
            "film": movie.model_dump(mode="json") if movie is not None else None,
            "show": show.model_dump(mode="json") if show is not None else None,
            "handed": self._handed.get(tmdb_id),
        }

    def recall(self, tmdb_id: int, kept: Mapping[str, Any]) -> None:
        """`remembered`, taken back."""
        if kept.get("film"):
            movie = Movie.model_validate(kept["film"])
            self._films.keep(movie.id, movie)
            self._suggestions.remember(films=[movie])
        if kept.get("show"):
            show = DiscoverShow.model_validate(kept["show"])
            self._shows.keep(show.id, show)
            self._suggestions.remember(shows=[show])
        if kept.get("handed") is not None:
            self._handed.keep(tmdb_id, kept["handed"])

    async def film(self, movie_id: int) -> FoundFilm | Reply | None:
        """A film found in this run, or (after a restart) asked of TMDB by its id (its release
        dates from TMDB, cached by Discovery); None when TMDB doesn't know it, a Reply when TMDB
        can't be asked just now."""
        movie = self._films.get(movie_id)
        if movie is None:
            try:
                movie = await self._discovery.movie(movie_id)
            except TMDBNotFound:
                return None
            except TMDBError as exc:
                log.info("Phone find: a film not looked up: %s", type(exc).__name__)
                return couldnt_search()
            self._films.keep(movie_id, movie)
            log.info("Phone find: a film looked up again by its id")
        details = await details_of(self._discovery.movie_details, [movie_id])
        return _found_film(movie, details.get(movie_id), self._now())

    async def series(self, tmdb_id: int, person: int) -> ShowDetails | Reply:
        """A series found in this run or offered by the suggestions: its TVMaze counterpart with
        its episodes, as the person sees it (`show_details`). A Reply when it wasn't found (410)
        or can't be found out just now (502)."""
        found = await self._series_of(tmdb_id, person)
        return found if isinstance(found, Reply) else found[1]

    async def _series_of(
        self, tmdb_id: int, person: int
    ) -> tuple[DiscoverShow | None, ShowDetails] | Reply:
        """`series`, with TMDB's show when it was found or offered (None: one the person
        follows, known by its TVMaze show alone)."""
        show = await self._show(tmdb_id, person)
        if isinstance(show, Reply):
            followed = await self._followed_show(tmdb_id, person)
            if followed is None:
                return show
            details = await self._details(followed.id, followed.name, person)
            return details if isinstance(details, Reply) else (None, details)
        match = await self._counterpart(show, cant_find)
        if isinstance(match, Reply):
            return match
        details = await self._details(match.id, show.name, person)
        return details if isinstance(details, Reply) else (show, details)

    async def _details(self, show_id: int, name: str, person: int) -> ShowDetails | Reply:
        try:
            return await self._library.show_details(show_id, profile_id=person, now=self._now())
        except TVMazeError as exc:
            log.info("Phone find: no episodes from TVMaze: %s", type(exc).__name__)
            return no_lookup(name)

    async def _followed_show(self, tmdb_id: int, person: int) -> Show | None:
        """The show the person follows whose TMDB id this is (as shows.py names them); None
        when none is."""
        for entry in await self._library.tracked(profile_id=person):
            if await self._discovery.show_tmdb_id(entry.show) == tmdb_id:
                self._handed.keep(tmdb_id, entry.show.id)
                return entry.show
        return None

    async def _show(self, tmdb_id: int, person: int) -> DiscoverShow | Reply:
        found = self._shows.get(tmdb_id)
        if found is not None:
            return found
        offered = await self._suggestions.show(tmdb_id, person)
        return await self._look_up_show(tmdb_id) if offered is None else offered

    async def _look_up_show(self, tmdb_id: int) -> DiscoverShow | Reply:
        """A series this run doesn't remember, asked of TMDB by its id alone: kept as found when TMDB
        knows it, else 410 (search again); a Reply says TMDB can't be asked just now."""
        try:
            show = await self._discovery.show(tmdb_id)
        except TMDBNotFound:
            return search_again()
        except TMDBError as exc:
            log.info("Phone find: a series not looked up: %s", type(exc).__name__)
            return couldnt_search()
        self._shows.keep(tmdb_id, show)
        log.info("Phone find: a series looked up again by its id")
        return show

    async def _counterpart(
        self, show: DiscoverShow, no_match: Callable[[str], Reply]
    ) -> Show | Reply:
        try:
            return await self._discovery.resolve(show)
        except NoTVMazeMatch:
            return no_match(show.name)
        except (TMDBError, TVMazeError) as exc:
            log.info("Phone find: no TVMaze counterpart just now: %s", type(exc).__name__)
            return no_lookup(show.name)

    # -- a series' episodes ----------------------------------------------------------------------

    async def _episodes(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        tmdb_id = tmdb_id_in(request.query.get("id", ""))
        if tmdb_id is None:
            return bad_request()
        found = await self._series_of(tmdb_id, request.phone.profile_id)
        if isinstance(found, Reply):
            return found
        tmdb_show, details = found
        had = await self._had(tmdb_id, details)
        # ▶ Play's key per episode, as the window's picker finds them (play_keys.py; 2026-11-30).
        person = request.phone.profile_id
        keys: dict[tuple[int, int], str] = {}
        series_keys: dict[str, str | None] = {"play_key": None, "plex_key": None, "folder_key": None}
        watching: Mapping[tuple[int, int], EpisodeWatch] = {}
        watch_complete = False
        if self.episode_keys is not None:  # the device's person's marks (2026-12-01)
            keys = await self.episode_keys.episodes(details.show, person)
            series_keys = await self.episode_keys.series(details.show, person)
            # What the list just read says of each copy; nothing more is read (2026-12-26).
            known = await self.episode_keys.watching(details.show, person)
            watching, watch_complete = known.episodes, known.complete
        now = self._now()
        progress = progress_now(self._status)
        seasons: dict[int, list[dict[str, Any]]] = {}
        numbered = [(one, one.number) for one in details.episodes if one.number is not None]
        for episode, number in sorted(numbered, key=lambda pair: (pair[0].season, pair[1])):
            state: EpisodeState
            place = (episode.season, number)
            have: HaveWhere | None = None
            if place in had.plex:
                state, have = "in_library", "plex"
            elif place in had.folders:
                state, have = "in_library", "folders"
            elif details.is_downloaded(episode) and (
                episode.id in details.just_grabbed
                or progress.listed(details.show.id, episode.season, number)
            ):
                # Not on any row of the history alone: a grab that is long gone from the Downloads
                # page (cleared, or the program lost it) is not on its way (2026-12-19).
                state = "downloading"
            else:
                state = "new"
            if place in had.left and state != "in_library":
                have = "left"  # a file was there a day or two ago; none to play now
            item: dict[str, Any] = {
                "number": number,
                "name": episode.name,
                "out": episode.has_aired(now),
                "state": state,
                "date": episode.air_date.isoformat() if episode.air_date else None,
                "play_key": keys.get((episode.season, number)),
                **_watch_fields(episode, watching.get((episode.season, number))),
            }
            if have is not None:
                item["have"] = have  # added 2026-12-20; only when there is one
            if state == "downloading":
                item["progress"] = progress.episode(details.show.id, episode.season, number)
            seasons.setdefault(episode.season, []).append(item)
        log.info("Phone find: a series' episodes, %d seasons", len(seasons))
        show = details.show
        poster = tmdb_show.poster_url(_POSTER_SIZE) if tmdb_show is not None else None
        return Reply(
            200,
            {
                "following": details.tracked,
                "overview": (tmdb_show.overview if tmdb_show is not None else "") or show.summary,
                "network": show.network,
                "poster_url": safe_poster(poster or show.poster_url),
                "status": show_status(show),
                "auto_download": details.auto_download if details.tracked else None,
                # The top ▶ Play's episode and Send to phone's title keys (play_keys.py; 2026-12-01).
                **series_keys,
                # The TV's extras (2026-12-26): the specials the copies hold, and whether Plex's side
                # of the seen marks was read (false: not known, whatever the folders said).
                "specials": _specials(details.episodes, watching, keys),
                "watch_complete": watch_complete,
                "seasons": [
                    {
                        "number": number,
                        "out": any(one["out"] for one in episodes),
                        "counts": (counts := _season_counts(episodes)),
                        "summary": _season_summary(counts),
                        "episodes": episodes,
                    }
                    for number, episodes in sorted(seasons.items())
                ],
            },
        )

    # -- following -------------------------------------------------------------------------------

    def asks(self) -> dict[tuple[str, str], AskRule]:
        return {
            ("POST", "/v1/follow"): AskRule("follow", self._ask_follow, self._do_follow),
            ("POST", "/v1/shows/{id}/fix-match"): AskRule("follow", self._ask_fix, self._do_fix),
        }

    async def _ask_follow(self, request: Request) -> Ask | Reply | None:
        """Only a show they don't follow yet is asked for."""
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        tmdb_id = request.body.get("id")
        if not _whole_number(tmdb_id):
            return bad_request()
        show = await self._show(tmdb_id, person)
        if isinstance(show, Reply):
            handed = self._handed.get(tmdb_id)
            if handed is None:
                return show
            cached = (await self._library.cached_shows([handed])).get(handed)
            name, show_id = cached.name if cached is not None else "", handed
        else:
            match = await self._counterpart(show, _cant_follow)
            if isinstance(match, Reply):
                return match
            name, show_id = show.name, match.id
        if show_id in await self._library.tracked_ids(profile_id=person):
            return None
        return self._asked_follow(tmdb_id, show_id, name)

    async def _ask_fix(self, request: Request) -> Ask | Reply | None:
        """A new match is another show followed, so it is asked for like a follow, for a show
        they follow too; the match they follow already changes nothing."""
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        tmdb_id = tmdb_id_in(request.query.get("id", ""))
        new_id = request.body.get("tvmaze_id")
        if tmdb_id is None or not _whole_number(new_id) or not 0 < new_id < 10**ID_DIGITS:
            return bad_request()
        old = await self._followed_show(tmdb_id, person)
        if old is not None and old.id == new_id:
            return None
        if old is None and self._handed.get(tmdb_id) is None:
            known = await self._show(tmdb_id, person)
            if isinstance(known, Reply):
                return known
        # Named after the show it would follow, and a request of its own: it must never take the
        # place of an open follow, which a manager reads by another name.
        target = await self._library.find_show(show_id=new_id)
        if target is None:
            return error_reply(502, "failed", t(CANT_TEXT))
        name = target.name
        if old is not None:  # the manager reads that it takes the place of one
            name = t("{new} instead of {old}", new=_apart(target, old), old=_apart(old, target))
        ask = self._asked_follow(tmdb_id, new_id, name)
        return replace(ask, thing=f"fix:{tmdb_id}:{new_id}")

    def _asked_follow(self, tmdb_id: int, show_id: int, name: str) -> Ask:
        subject = Subject(media="tv", tmdb_id=tmdb_id, show_id=show_id)
        keep = {"id": tmdb_id, "memory": self.remembered(tmdb_id)}
        return Ask(f"follow:{tmdb_id}", "follow", name, subject, keep)

    async def _do_follow(self, request: Request, keep: Mapping[str, Any]) -> Reply:
        self.recall(keep["id"], keep["memory"])
        return await self._follow(request)

    async def _do_fix(self, request: Request, keep: Mapping[str, Any]) -> Reply:
        self.recall(keep["id"], keep["memory"])
        return await self._fix_match(request)

    async def _follow(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        tmdb_id = request.body.get("id")
        if not _whole_number(tmdb_id):
            return bad_request()
        show = await self._show(tmdb_id, person)
        if isinstance(show, Reply):
            handed = self._handed.get(tmdb_id)
            if handed is None:
                return show
            return await self._follow_handed(handed, person, auto_download_for(request))
        match = await self._counterpart(show, _cant_follow)
        if isinstance(match, Reply):
            return match
        if match.id in await self._library.tracked_ids(profile_id=person):
            log.info("Phone find: a series followed already")
            message = t("You already follow {title}.", title=show.name)
            return Reply(200, {"outcome": "already", "message": message})
        try:
            await self._discovery.track(
                show, profile_id=person, match=match, auto_download=auto_download_for(request)
            )
        except NoTVMazeMatch:
            return _cant_follow(show.name)
        except (TMDBError, TVMazeError) as exc:
            log.info("Phone find: a series not followed: %s", type(exc).__name__)
            return no_lookup(show.name)
        log.info("Phone find: a series followed")
        message = t("You follow {title} now.", title=show.name)
        return Reply(200, {"outcome": "following", "message": message})

    async def _fix_match(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        person = request.phone.profile_id
        tmdb_id = tmdb_id_in(request.query.get("id", ""))
        new_id = request.body.get("tvmaze_id")
        if tmdb_id is None or not _whole_number(new_id) or not 0 < new_id < 10**ID_DIGITS:
            return bad_request()
        old = await self._followed_show(tmdb_id, person)
        if old is None and self._handed.get(tmdb_id) is None:
            known = await self._show(tmdb_id, person)
            if isinstance(known, Reply):
                return known
        if old is not None and old.id == new_id:  # that is the one followed already
            return _now_tracking(old, tmdb_id)
        try:
            show = await self._library.track(
                new_id, profile_id=person, auto_download=auto_download_for(request)
            )
        except TVMazeNotFound:
            return error_reply(
                404, "no_such_show", t("TVMaze has no show with ID {id}.", id=new_id)
            )
        except TVMazeError as exc:
            log.info("Phone find: a show's match not fixed: %s", type(exc).__name__)
            why = _ADDRESS.sub("…", str(exc))
            message = t("Couldn't fetch TVMaze show {id}: {error}", id=new_id, error=why)
            return error_reply(502, "failed", message)
        if old is not None:
            await self._library.untrack(old.id, profile_id=person)
        log.info("Phone find: a show's match fixed")
        new_tmdb_id = await self._discovery.show_tmdb_id(show)
        if new_tmdb_id is not None:
            self._handed.keep(new_tmdb_id, show.id)
        return _now_tracking(show, new_tmdb_id)

    async def _follow_handed(self, show_id: int, person: int, switch: bool | None) -> Reply:
        """Follow a series the tracking pages handed out this run, by its TVMaze id (the same
        answers as a found one's)."""
        cached = (await self._library.cached_shows([show_id])).get(show_id)
        name = cached.name if cached is not None else ""
        if show_id in await self._library.tracked_ids(profile_id=person):
            log.info("Phone find: a series followed already")
            message = t("You already follow {title}.", title=name)
            return Reply(200, {"outcome": "already", "message": message})
        try:
            show = await self._library.track(show_id, profile_id=person, auto_download=switch)
        except TVMazeError as exc:
            log.info("Phone find: a series not followed: %s", type(exc).__name__)
            return no_lookup(name)
        log.info("Phone find: a series followed again from the tracking pages")
        return Reply(
            200, {"outcome": "following", "message": t("You follow {title} now.", title=show.name)}
        )


def _not_searched(*results: object) -> Reply:
    """Find's answer when TMDB couldn't be asked: no key, a refused key (an empty list that
    says so), or out of reach."""
    failures = [result for result in results if isinstance(result, BaseException)]
    trouble = tmdb_trouble(failures, route="Phone find")
    if trouble == "no_key":
        return _no_key()
    if trouble == "key_refused":
        return _key_refused()
    return couldnt_search()
