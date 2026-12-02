"""How the Library page shows a Plex film Plex got wrong (owner's findings 2026-12-02: "those weird posters", a
Narnia without one).

- Matched (a TMDB id) but its title is a release's name ("The.Social.Reckoning.2026.2160P.AMZN…": Plex kept the
  file's own title, and its poster is the release group's art): TMDB's title, year and poster for that id.
- Not matched (no TMDB or IMDb id; Plex's poster is then a frame of the video): the title read from its name by
  MediaForge's parser when it is a release's name or ends in a year, and the poster of TMDB's first search result
  for it (one of the same year first; a few last words dropped when nothing is found), that film's TMDB id kept
  as the card's best guess (`guess_tmdb_id`: the info window opens it, Fix match may start from it; never the
  title's own `tmdb_id`, which only Plex fills). Its card offers Fix match (`needs_fix`; `PlexService.fix_match`,
  only on the owner's click).

Plex's own data is never changed here: the check's rows stay as Plex has them, the page gets a copy
(`PlexTitle.poster_path`, `needs_fix`). What is worked out is kept for the run, by the film's key and Plex's title
(a new name or match in Plex is looked at again). TMDB lookups run LOOKUPS_AT_ONCE at once; a page waits for them at
most WAIT_S, the rest land for the next read, and `on_ready` is called once they all have. Without a TMDB key only
the title is read. The log gets counts only, never a title, a key or an id.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from app.models import Movie
from app.models.plex import PlexTitle
from app.services.tmdb import TMDBError, TMDBNotFound

log = logging.getLogger(__name__)

WAIT_S = 4.0
LOOKUPS_AT_ONCE = 8
SEARCH_RESULTS = 8
DROPPED_WORDS = 2  # a name with a stray word at its end ("… Dawn T Trailerreader"): searched again without

# A release's words: a resolution, a source, a codec, HDR; or three dot-joined words (two letters or more).
_RELEASE_WORDS = re.compile(
    r"(?i)(?:^|[\s._\[(-])(?:2160p|1080p|720p|576p|480p|web-?dl|web-?rip|blu-?ray|bdrip|brrip|hdtv|dvdrip|"
    r"remux|x26[45]|h\.?26[45]|hevc|hdr10\+?)(?=$|[\s._\])-])"
)
_DOTTED = re.compile(r"(?:[^\s.]{2,}\.){2}[^\s.]")  # not "R.I.P.D.", "S.W.A.T."
_YEAR_AT_END = re.compile(r"\s(?:19|20)\d\d$")


class Discovery(Protocol):
    """DiscoveryService."""

    @property
    def has_tmdb_key(self) -> bool: ...

    async def movie(self, movie_id: int) -> Movie: ...

    async def search_movies(self, query: str, *, limit: int = 12) -> list[Movie]: ...


def looks_like_release(title: str) -> bool:
    """Whether Plex's title is a release's (file's) name rather than a film's."""
    return bool(_RELEASE_WORDS.search(title) or _DOTTED.match(title))


def unmatched(title: PlexTitle) -> bool:
    """A Plex film Plex didn't match: no TMDB or IMDb id."""
    return title.tmdb_id is None and title.imdb_id is None


def needs_look(title: PlexTitle) -> bool:
    """A Plex film the page shows differently: not matched, or named like a release."""
    return title.kind == "movie" and (unmatched(title) or looks_like_release(title.title))


@dataclass(frozen=True, slots=True)
class _Look:
    title: str
    year: int | None
    poster_path: str | None
    guess: int | None = None  # TMDB's film the search found (an unmatched film's)


def _read_name(name: str) -> tuple[str, int | None]:
    """The film's title and year in a release's name: MediaForge's parser (guessit), or without
    it the words before the first year or release word."""
    from app.forge.core.parser import parse_filename, parser_ready  # Forge only when needed
    from app.forge.models.media import TypeHint

    if parser_ready():
        parsed = parse_filename(name, TypeHint.MOVIE)
        if parsed.title and parsed.title != "_":
            return parsed.title, parsed.year
    words = re.split(r"[\s._]+", name)
    kept: list[str] = []
    year: int | None = None
    for word in words:
        if re.fullmatch(r"(?:19|20)\d\d", word) and kept:
            year = int(word)
            break
        if _RELEASE_WORDS.search(f" {word}"):
            break
        kept.append(word)
    return " ".join(kept).strip() or name, year


def _best(found: Sequence[Movie], year: int | None) -> Movie | None:
    if year is not None:
        for movie in found:
            if movie.year is not None and abs(movie.year - year) <= 1 and movie.poster_path:
                return movie
    return next((movie for movie in found if movie.poster_path), None)


class FilmFixes:
    def __init__(
        self,
        discovery: Discovery,
        *,
        wait_s: float = WAIT_S,
        read_name: Callable[[str], tuple[str, int | None]] = _read_name,
    ) -> None:
        """`wait_s`, `read_name`: for tests."""
        self._discovery = discovery
        self._wait_s = wait_s
        self._read_name = read_name
        self._looks: dict[tuple[str, str], _Look] = {}
        self._running: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._gate = asyncio.Semaphore(LOOKUPS_AT_ONCE)
        self._ready: list[Callable[[], None]] = []
        self._late = False  # a page answered while lookups were still running

    def on_ready(self, listener: Callable[[], None]) -> None:
        """`listener()` once lookups a page didn't wait for have all landed."""
        self._ready.append(listener)

    async def film(self, tmdb_id: int) -> Movie:
        """TMDB's film (Fix match's target). TMDB errors propagate."""
        return await self._discovery.movie(tmdb_id)

    async def shown(self, films: Sequence[PlexTitle]) -> tuple[PlexTitle, ...]:
        """The films as the page shows them, in their order (see the module docstring)."""
        wanted = [film for film in films if needs_look(film)]
        waiting: list[asyncio.Task[None]] = []
        for film in wanted:
            key = (film.key, film.title)
            if key in self._looks:
                continue
            task = self._running.get(key)
            if task is None:
                task = asyncio.create_task(self._look_up(film))
                self._running[key] = task
                task.add_done_callback(functools.partial(self._finished, key))
            waiting.append(task)
        if waiting:
            _, pending = await asyncio.wait(waiting, timeout=self._wait_s)
            if pending:
                self._late = True
                log.info("Plex films: %d looks still on their way", len(pending))
        return tuple(self._shown(film) for film in films)

    def _shown(self, film: PlexTitle) -> PlexTitle:
        if not needs_look(film):
            return film
        look = self._looks.get((film.key, film.title))
        fix = unmatched(film)
        if look is None:
            return film.model_copy(update={"needs_fix": fix})
        return film.model_copy(
            update={
                "title": look.title,
                "year": look.year if look.year is not None else film.year,
                "poster_path": look.poster_path,
                "guess_tmdb_id": look.guess,
                "needs_fix": fix,
            }
        )

    def _finished(self, key: tuple[str, str], _: asyncio.Task[None]) -> None:
        task = self._running.pop(key, None)
        if task is not None and not task.cancelled() and task.exception() is not None:
            log.warning("Plex films: a look failed (%s)", type(task.exception()).__name__)
        if not self._running and self._late:
            self._late = False
            for listener in list(self._ready):
                listener()

    async def _look_up(self, film: PlexTitle) -> None:
        async with self._gate:
            look = await self._look(film)
        if look is not None:
            self._looks[(film.key, film.title)] = look

    async def _look(self, film: PlexTitle) -> _Look | None:
        """The film's look; None when TMDB didn't answer (tried again at the next read)."""
        discovery = self._discovery
        if film.tmdb_id is not None and discovery.has_tmdb_key:
            try:
                movie: Movie | None = await discovery.movie(film.tmdb_id)
            except TMDBNotFound:  # TMDB deleted it: read from the name, as an unmatched one
                movie = None
            except TMDBError:
                return None
            if movie is not None:
                return _Look(movie.title, movie.year, movie.poster_path)
        if looks_like_release(film.title) or _YEAR_AT_END.search(film.title):
            title, year = await asyncio.to_thread(self._read_name, film.title)
        else:
            title, year = film.title, None
        year = year if year is not None else film.year
        found: Movie | None = None
        if unmatched(film) and discovery.has_tmdb_key:
            try:
                found = await self._search(title, year)
            except TMDBError:
                return None
        if found is None:
            return _Look(title, year, None)
        return _Look(title, year, found.poster_path, found.id)

    async def _search(self, title: str, year: int | None) -> Movie | None:
        words = title.split()
        for drop in range(DROPPED_WORDS + 1):
            if len(words) - drop < 2 and drop:
                break
            query = " ".join(words[: len(words) - drop])
            found = await self._discovery.search_movies(query, limit=SEARCH_RESULTS)
            best = _best(found, year)
            if best is not None:
                return best
        return None
