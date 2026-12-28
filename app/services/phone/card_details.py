"""What look A shows on a card of the TV app: its scene picture, story, genres, rating and length (docs/companion/
2026-12-27-tv-people-and-cards-contract.md, S3; hello's `card_details`).

`details=1` on `GET /v1/library-page`, `…/continue`, `GET /v1/shortlist` and `GET /v1/for-you` adds to each item
`backdrop_url` (TMDB's w1280 backdrop), `overview` (the story, at most 600 characters, one line), `genres` (English
names, as `/v1/suggestions` has them), `rating` (TMDB's, one decimal; a hidden gem's own stays) and `length_min` (a
film's minutes: Plex's, else TMDB's); each null or empty when not known. Without `details=1` nothing changes.

Read from what the PC already has, never in the request path: `library_facts.py`'s book (kept on disk, filled by the
Library page's own background lookups, which also keep the story and the scene picture now) and `genre_book.py`'s. A
title they don't have yet starts its lookup in the background (at most the answer's own titles, once per title, never
waited for) and is there at the next answer; no TMDB key, no lookup. Nothing here logs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.models.domain import TMDB_IMAGE_BASE
from app.models.plex import LibraryKind
from app.services.phone.genre_book import GenreBook
from app.services.phone.library_facts import FactBook

SIZE = "w1280"  # a 1080p screen's scene picture
_KINDS: Mapping[str, LibraryKind] = {
    "movie": "movie",
    "show": "show",
    "series": "show",
    "episode": "show",
}


def _whole(value: object) -> int | None:
    """A TMDB id: a positive whole number (not a bool, a float or text)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _identity(item: Mapping[str, Any], default_kind: str | None) -> tuple[LibraryKind, int, str | None] | None:
    """(kind, TMDB id, Plex key) of the title a card is about; None when it can't be told. A shortlist's series
    row has its TMDB id as `suggestion_id`, a hidden gem (a find item) as `id`."""
    raw = item.get("kind", default_kind)
    kind = _KINDS.get(raw) if isinstance(raw, str) else None
    if kind is None and default_kind is not None:
        kind = _KINDS.get(default_kind)
    if kind is None:
        return None
    tmdb_id = _whole(item.get("tmdb_id")) or _whole(item.get("suggestion_id"))
    if tmdb_id is None and "tmdb_id" not in item:
        tmdb_id = _whole(item.get("id"))
    if tmdb_id is None:
        return None
    plex_key = item.get("plex_key") or (item.get("key") if item.get("shelf") == "plex" else None)
    return kind, tmdb_id, plex_key if isinstance(plex_key, str) and plex_key else None


class CardDetails:
    def __init__(self, facts: FactBook | None, genres: GenreBook | None) -> None:
        self._facts = facts
        self._genres = genres

    def add(self, items: Iterable[dict[str, Any]], *, default_kind: str | None = None) -> None:
        """Give every item its details (in place). A key the item already carries with a value stays."""
        found = [(item, _identity(item, default_kind)) for item in items]
        titles = [one for _, one in found if one is not None]
        if self._facts is not None:
            self._facts.ask((kind, tmdb_id) for kind, tmdb_id, _ in titles)
        if self._genres is not None:
            self._genres.ask(titles)
        for item, identity in found:
            self._fill(item, identity)

    def _fill(self, item: dict[str, Any], identity: tuple[LibraryKind, int, str | None] | None) -> None:
        facts = None
        genres: tuple[str, ...] = ()
        if identity is not None:
            kind, tmdb_id, plex_key = identity
            if self._facts is not None:
                facts = self._facts.card_facts(kind, tmdb_id, plex_key)
            if self._genres is not None:
                genres = self._genres.known(kind, tmdb_id, plex_key)
        picture = f"{TMDB_IMAGE_BASE}{SIZE}{facts.backdrop_path}" if facts and facts.backdrop_path else None
        for name, value in (
            ("backdrop_url", picture),
            ("overview", facts.overview if facts else None),
            ("genres", list(genres)),
            ("rating", facts.rating if facts else None),
            ("length_min", facts.length if facts else None),
        ):
            if item.get(name) in (None, []):
                item[name] = value
