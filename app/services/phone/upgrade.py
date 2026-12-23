"""Library's ⬆ Upgrade for the desktop app (contract docs/companion/2026-11-30-upgrade-contract.md; hello's
`"upgrade": true`): `POST /v1/releases {"kind": "upgrade", "id": <TMDB id>}` (downloads.py) lists a better
release of a film the library has only below 1080p, as the window's pill opens its releases on the "1080P+"
chip (app/ui/main_window.py's `_upgrade_plex_film`): 1080p and 4K only, chosen by hand, then `/v1/grab`.

Which films: what the window offers the pill for (`plex_library.can_upgrade`): a Plex film of the last check,
720p or SD, with a TMDB id. The film is looked for there, never taken from what a device sent: anything else
is no longer there (410). The search is made from Plex's title and year and its IMDb id (no TMDB request).

Since 2026-12-18 a film only the user's own folders have counts the same way (`folders`: the folder library's
last check, `library_files`' resolution per film, the same `can_upgrade` rule), but only when Plex has no film
of that TMDB id at all: a film in both places is Plex's (the One list's card is Plex's, its quality the better
of the two). Where the grab goes stays as any film download.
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
    folders: Callable[[], Awaitable[list[PlexTitle]]] | None = None,
) -> Callable[[int], Awaitable[UpgradableFilm | None]]:
    """The film with this TMDB id when the library has it only below 1080p (`titles`: Plex's last
    check, `PlexService.titles`; `folders`: the folder library's last check, empty while it is
    off); None otherwise."""

    async def film(tmdb_id: int) -> UpgradableFilm | None:
        in_plex = [one for one in await titles() if one.kind == "movie" and one.tmdb_id == tmdb_id]
        found = next((one for one in in_plex if can_upgrade(one)), None)
        if found is None and not in_plex and folders is not None:
            found = next(
                (
                    one
                    for one in await folders()
                    if one.tmdb_id == tmdb_id and can_upgrade(one)
                ),
                None,
            )
        if found is None:
            return None
        released = date(found.year, 1, 1) if found.year else None
        movie = Movie(id=tmdb_id, title=found.title, release_date=released)
        return UpgradableFilm(movie, found.imdb_id)

    return film
