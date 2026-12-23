"""Which show or film AirGrabber grabbed a finished download for: MediaForge asks before it
searches TMDB by the file's name, so a download of AirGrabber's own never waits for the owner to
say what it is (a name TMDB has twice, a release with the author before the title).

The answer comes from the download history (`app.database`'s own repositories; no SQL of
MediaForge's sees it): a file named like the grabbed release, or else one carrying the name of a
grabbed show or film in the season and episode (a season pack's: the season) that were grabbed.
Anything less, or two different titles that fit, is no answer, and the file is looked up by its
name as before. Logs nothing: titles and file names stay private."""

from __future__ import annotations

import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

from app.database import HistoryRepository
from app.models import DownloadRecord, MediaType, Show
from app.pack_seasons import covers
from app.services.subtitle_files import movie_identity, normalize, release_name

if TYPE_CHECKING:  # Forge's model: only typed here, nothing of Forge is imported
    from app.forge.models.media import ParsedMedia

RECENT_GRABS = 1000  # how far back a finished download's grab is looked for

ShowLookup = Callable[[int], Awaitable[Show | None]]
ShowTmdbId = Callable[[Show], Awaitable[int | None]]


def _plain(name: str) -> str:
    """`normalize` without accents: a show "Shōgun" is the file "Shogun"."""
    decomposed = unicodedata.normalize("NFKD", name)
    return normalize("".join(c for c in decomposed if not unicodedata.combining(c)))


def _of_episode(record: DownloadRecord, season: int, episode: int) -> bool:
    """Whether this grab brought that episode: the episode itself, or a pack of its season."""
    if record.episode is None:
        return bool(covers(record.release_title, record.season, season))
    return record.season == season and record.episode == episode


class GrabbedTitles:
    def __init__(
        self, history: HistoryRepository, show: ShowLookup, show_tmdb_id: ShowTmdbId
    ) -> None:
        self._history = history
        self._show = show
        self._show_tmdb_id = show_tmdb_id

    async def tmdb_id(self, parsed: ParsedMedia) -> int | None:
        """The TMDB id of the show (for an episode) or film this file was grabbed as; None when
        it isn't one of AirGrabber's grabs, or can't be told apart."""
        records = await self._history.recent(RECENT_GRABS)
        if parsed.season is None or parsed.episode is None:
            return self._film(parsed, records) if parsed.kind == "movie" else None
        return await self._episode(parsed, records, parsed.season, parsed.episode)

    @staticmethod
    def _film(parsed: ParsedMedia, records: Sequence[DownloadRecord]) -> int | None:
        films = [r for r in records if r.media_type is MediaType.MOVIE]
        own = release_name(parsed.source_name)
        found = {r.media_id for r in films if normalize(r.release_title) == own}
        if not found and parsed.year:
            wanted = (_plain(parsed.title), str(parsed.year))
            found = {r.media_id for r in films if movie_identity(r.release_title) == wanted}
        return found.pop() if len(found) == 1 else None

    async def _episode(
        self, parsed: ParsedMedia, records: Sequence[DownloadRecord], season: int, episode: int
    ) -> int | None:
        if parsed.kind != "episode":
            return None
        shows = [r for r in records if r.media_type is MediaType.TV]
        own = release_name(parsed.source_name)
        named = {r.media_id for r in shows if normalize(r.release_title) == own}
        if len(named) != 1:
            named = await self._called(
                parsed, {r.media_id for r in shows if _of_episode(r, season, episode)}
            )
        if len(named) != 1:
            return None
        show = await self._show(named.pop())
        return None if show is None else await self._show_tmdb_id(show)

    async def _called(self, parsed: ParsedMedia, show_ids: set[int]) -> set[int]:
        """Those of `show_ids` whose name (and year, when the file says one) the file carries."""
        wanted = _plain(parsed.title)
        found: set[int] = set()
        for show_id in show_ids:
            show = await self._show(show_id)
            if show is None or _plain(show.name) != wanted:
                continue
            if parsed.year and show.premiered and show.premiered.year != parsed.year:
                continue
            found.add(show_id)
        return found
