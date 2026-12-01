"""Library's ⬆ Upgrade for the desktop app (contract docs/companion/2026-11-30-upgrade-contract.md; hello's
`"upgrade": true`): `POST /v1/releases {"kind": "upgrade", "id": <TMDB id>}` (downloads.py) lists a better
release of a film the library has only below 1080p, as the window's pill opens its releases on the "1080P+"
chip (app/ui/main_window.py's `_upgrade_plex_film`): 1080p and 4K only, chosen by hand, then `/v1/grab`.

Which films: what the window offers the pill for (`plex_library.can_upgrade`): a Plex film of the last check,
720p or SD, with a TMDB id. The film is looked for there, never taken from what a device sent: anything else
is no longer there (410). The search is made from Plex's title and year and its IMDb id (no TMDB request).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

from app.models import Movie
from app.models.plex import PlexTitle
from app.services.plex_library import can_upgrade


@dataclass(frozen=True, slots=True)
class UpgradableFilm:
    movie: Movie  # Plex's title and year, by its TMDB id
    imdb_id: str | None


def upgradable(
    titles: Callable[[], Awaitable[list[PlexTitle]]],
) -> Callable[[int], Awaitable[UpgradableFilm | None]]:
    """The film with this TMDB id when the library has it only below 1080p (`titles`: Plex's last
    check, `PlexService.titles`); None otherwise."""

    async def film(tmdb_id: int) -> UpgradableFilm | None:
        for title in await titles():
            if title.tmdb_id == tmdb_id and can_upgrade(title):
                released = date(title.year, 1, 1) if title.year else None
                movie = Movie(id=tmdb_id, title=title.title, release_date=released)
                return UpgradableFilm(movie, title.imdb_id)
        return None

    return film
