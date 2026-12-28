"""The other names a show or film goes by, for the namesake check (search.py's `is_same_show`).

A release whose name has words the title doesn't ("Ghosts of Beirut" for "Ghosts", "The Office
Australia" for "The Office") may be another show: it is taken by itself only when the names known
for this show say it is the same ("The Office US", a subtitle, an original name). This gathers
them: TVMaze's akas (`TVMazeClient.akas`), and TMDB's own, original and alternative titles and a
show's origin countries (`TMDBClient.known_names`; a show's TMDB id from the request's, else from
its IMDb id). An answer is kept for a week; a lookup that failed knows nothing and is tried again
after ten minutes. Nothing is asked for a request with no TVMaze or TMDB id. One search never waits
long for it (`TorrentSearchService`), and without the names the namesake is only left alone.

Logs: kinds only, never a title, name, id or address.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from app.models import SearchKind, SearchRequest
from app.services.search import KnownNames
from app.services.tmdb import TMDBClient, TMDBError
from app.services.tvmaze import TVMazeClient, TVMazeError

log = logging.getLogger(__name__)

SHOW_NAMES_TTL_S = 7 * 24 * 3600.0
SHOW_NAMES_FAILED_S = 600.0
_MAX_KEPT = 500


class ShowNames:
    def __init__(
        self,
        tvmaze: TVMazeClient,
        tmdb: TMDBClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._tvmaze = tvmaze
        self._tmdb = tmdb
        self._clock = clock
        self._kept: dict[tuple[object, ...], tuple[float, KnownNames]] = {}

    async def known(self, request: SearchRequest) -> KnownNames:
        """The names and countries known for `request`'s show or film; nothing known when the
        lookups can't say (no id, no answer)."""
        film = request.kind is SearchKind.MOVIE
        key = (film, request.tvmaze_id, request.tmdb_id, request.imdb_id)
        kept = self._kept.get(key)
        if kept is not None and self._clock() < kept[0]:
            return kept[1]
        if request.tvmaze_id is None and request.tmdb_id is None and request.imdb_id is None:
            return KnownNames()
        names: list[str] = []
        countries: list[str] = []
        failed = False
        if not film and request.tvmaze_id is not None:
            try:
                names.extend(await self._tvmaze.akas(request.tvmaze_id))
            except TVMazeError as exc:
                failed = True
                log.info("Show names: TVMaze's names not read (%s)", type(exc).__name__)
        tmdb_id = request.tmdb_id
        try:
            if tmdb_id is None and not film and request.imdb_id:
                tmdb_id = await self._tmdb.find_tv(request.imdb_id)
            if tmdb_id is not None:
                found = await self._tmdb.known_names(tv=not film, tmdb_id=tmdb_id)
                names.extend(found.names)
                countries.extend(found.countries)
        except TMDBError as exc:
            failed = True
            log.info("Show names: TMDB's names not read (%s)", type(exc).__name__)
        known = KnownNames.of(names, countries)
        if len(self._kept) >= _MAX_KEPT:
            self._kept.clear()
        life = SHOW_NAMES_FAILED_S if failed else SHOW_NAMES_TTL_S
        self._kept[key] = (self._clock() + life, known)
        return known
