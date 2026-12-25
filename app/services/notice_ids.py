"""Which title a notice is about, for the Windows app's pop-up cards (hello's `notice_ids`;
docs/companion/2026-12-23-popup-cards-design.md): the notices of the automatic downloads
(`auto_downloaded`, `auto_gave_up`, `auto_movie_downloaded`, `auto_movie_gave_up`) and of the stuck
downloads (`stuck_swapped`, `stuck_given_up`) carry, beside their words:

- `media`: "tv" or "movie";
- `tmdb_id`: a film's TMDB id, a show's TMDB id (None where TMDB can't say, as `/v1/shows` leaves such
  a show out);
- `show_id`: a show's TVMaze id (None for a film);
- `season`, `episode`: None for a film, `episode` None for a season pack;
- `poster`: the poster `/v1/shows`, the journey and `/v1/downloads` give a show (TVMaze's), the poster
  `/v1/find` gives a film (TMDB's w342, from the watchlist's film); None when AirGrabber has none, or
  when the address could hold a key (`safe_poster`).

Every key is always there; what isn't known is None. A TMDB lookup that fails or takes over
TMDB_WAIT_S is None: a notice is never held back for a poster. The kept notices (the bell) hold the
same values. Logs give the error's type only: never a title, an id or an address.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

from app.models import DownloadEntry, MediaType, Show, WatchlistEntry
from app.services.film_posters import FilmPosters
from app.services.phone.coming_up import safe_poster

if TYPE_CHECKING:
    from app.services.notices import Notices

log = logging.getLogger(__name__)

TMDB_WAIT_S = 3.0  # the longest a notice waits for a show's TMDB id (a cached one is at once)

TmdbIdOf = Callable[[Show], Awaitable[int | None]]
Films = Callable[[], Awaitable[Sequence[WatchlistEntry]]]
IdValues = dict[str, str | int | None]


def title_values(
    media: str,
    *,
    tmdb_id: int | None = None,
    show_id: int | None = None,
    season: int | None = None,
    episode: int | None = None,
    poster: str | None = None,
) -> IdValues:
    """The notice values that say which title it is (all keys, None for what isn't known)."""
    return {
        "media": media,
        "tmdb_id": tmdb_id,
        "show_id": show_id,
        "season": season,
        "episode": episode,
        "poster": safe_poster(poster),
    }


async def show_tmdb_id(show: Show | None, lookup: TmdbIdOf | None) -> int | None:
    """A show's TMDB id through `lookup` (DiscoveryService.show_tmdb_id), None when there is none, it
    fails or it takes over TMDB_WAIT_S."""
    if show is None or lookup is None:
        return None
    try:
        async with asyncio.timeout(TMDB_WAIT_S):
            return await lookup(show)
    except Exception as exc:  # TimeoutError too: the notice goes out without it
        log.info("A notice's show has no TMDB id (%s)", type(exc).__name__)
        return None


class NoticeIds:
    """Posts the stuck downloads' notices with the ids of their title (and says what a download
    entry is about). `tmdb_id_of`: DiscoveryService.show_tmdb_id; `films`: the watchlist's films, where
    a film's poster is."""

    def __init__(
        self,
        notices: Notices,
        tmdb_id_of: TmdbIdOf | None,
        films: Films | None,
        posters: FilmPosters | None = None,
    ) -> None:
        """`posters`: a film the watchlist doesn't have gets what this PC can find (waiting at most
        TMDB_WAIT_S)."""
        self._posters = posters
        self._notices = notices
        self._tmdb_id_of = tmdb_id_of
        self._films = films

    async def for_entry(self, entry: DownloadEntry) -> IdValues:
        """What a grab on the Downloads page is about. Never raises."""
        record = entry.record
        if record.media_type is MediaType.MOVIE:
            return title_values(
                "movie", tmdb_id=record.media_id, poster=await self._film_poster(record.media_id)
            )
        show = entry.show
        return title_values(
            "tv",
            tmdb_id=await show_tmdb_id(show, self._tmdb_id_of),
            show_id=record.media_id,
            season=record.season,
            episode=record.episode,
            poster=show.poster_url if show is not None else None,
        )

    async def _film_poster(self, movie_id: int) -> str | None:
        if self._films is None:
            return None
        try:
            for one in await self._films():
                if one.movie_id == movie_id and (url := one.movie.poster_url()) is not None:
                    return url
        except Exception as exc:
            log.info("A notice's film has no poster (%s)", type(exc).__name__)
        if self._posters is not None:
            return await self._posters.wait_for(movie_id, TMDB_WAIT_S)
        return None

    async def post_entry(self, kind: str, entry: DownloadEntry) -> None:
        """`kind` (`stuck_swapped`, `stuck_given_up`) for `entry`: its title and the ids."""
        values = await self.for_entry(entry)
        self._notices.post_values(kind, {"title": entry.title, **values})
