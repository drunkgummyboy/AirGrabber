"""Tonight's shortlist: what someone set aside with a star, shared by every phone at home.

`GET /v1/shortlist`, `PUT /v1/shortlist/{key}`, `DELETE /v1/shortlist/{key}`, `DELETE /v1/shortlist`:
each answers with the list as it now stands and its `version`, which moves only when something
changed. A phone that retries does no harm: adding what's there (the first one stays) and taking
off what isn't change nothing.

Adding takes the `tonight_add` right; a row remembers the person who added it (`added_by_id`; rows from
before are nobody's), and taking off goes by `tonight_remove` (anything, only one's own, nothing): 403
`not_allowed`, and each row says `can_remove`.

It lives in `Settings.phone_shortlist` (this PC's own, never in a backup), so it survives a restart;
one lock, because a change is worked out from the list as it stands. Open to every phone. Who added
it is for the PC to say, not the phone. A picture is kept only if it can't hold a secret: a plain
web address or a Plex path without a query, never a token. A `suggestion_id` is kept only if that
was offered (`Suggestions.offered`), else the row just can't be downloaded from: the id is what a
later tap goes by. The other fields are only for showing; nothing is ever searched for by them.

One row per film (owner's finding 2026-12-02: a film starred from Find before it reached Plex, then from the
Library, was on the list twice): a film's TMDB id is the phone's `tmdb_id`, else its `suggestion_id`, else the
one Plex's last check stored for its `plex_key` (`plex_film`). A new row for a film already there is joined to it,
at the older one's place and with who added it first; the Plex row wins (it plays), with the other's poster and
TMDB title. Rows stored twice before are joined at the next read. Each item says every key it answers to
(`keys`), so a ★ shows on the Find card and the Library card alike, and taking off by any of them takes it off.

Nothing here logs.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import TypeGuard
from urllib.parse import urlsplit

from app.i18n import t
from app.models import ShortItem
from app.services.phone.card_details import CardDetails
from app.services.phone.coming_up import person_gone, safe_poster
from app.models.rights import Removal
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    not_allowed,
)
from app.services.phone.suggestions import Suggestions
from app.services.profiles import ProfileService
from app.services.settings import SettingsService

MAX_ITEMS = 50  # "3 or 4" in practice; this only keeps the settings a sensible size
MAX_TEXT = 500  # characters of a key, a title, a picture's address or a Plex key
_YEARS = range(1800, 2201)
_PLEX_KEY = re.compile(r"(?:/library/metadata/)?(\d{1,12})")


def _same_film(one: ShortItem, other: ShortItem) -> bool:
    return one.kind == other.kind == "movie" and one.tmdb_id is not None and one.tmdb_id == other.tmdb_id


def _keys(item: ShortItem) -> tuple[str, ...]:
    return (item.key, *item.other_keys)


def _joined(older: ShortItem, newer: ShortItem) -> ShortItem:
    """Two rows of one film as one: the Plex row's (it plays; else the older), at the older's
    place, with who added it first, every key, and what either knows."""
    kept, other = (newer, older) if newer.plex_key and not older.plex_key else (older, newer)
    keys = [key for key in dict.fromkeys((*_keys(kept), *_keys(other))) if key != kept.key]
    tmdb = other if kept.plex_key and not other.plex_key else kept  # TMDB's title, not a file's
    return kept.model_copy(
        update={
            "other_keys": tuple(keys),
            "title": tmdb.title,
            "year": tmdb.year if tmdb.year is not None else kept.year,
            "poster_url": kept.poster_url or other.poster_url,
            "suggestion_id": (
                kept.suggestion_id if kept.suggestion_id is not None else other.suggestion_id
            ),
            "added_by": older.added_by,
            "added_by_id": older.added_by_id,
            "added_at": older.added_at,
        }
    )


def merged(items: Sequence[ShortItem]) -> tuple[ShortItem, ...]:
    """The rows with each film once, in their order (see the module docstring)."""
    rows: list[ShortItem] = []
    for item in items:
        same = next((index for index, row in enumerate(rows) if _same_film(row, item)), None)
        if same is None:
            rows.append(item)
        else:
            rows[same] = _joined(rows[same], item)
    return tuple(rows)


def _whole_number(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= MAX_TEXT


def _safe_picture(url: str) -> str | None:
    """A plain web address or a path on the Plex server, or nothing."""
    if len(url) > MAX_TEXT:
        return None
    try:
        if safe_poster(url):
            return url
        parts = urlsplit(url)
    except ValueError:
        return None
    a_path = url.startswith("/") and not (parts.netloc or parts.query or parts.fragment)
    return url if a_path else None


class Shortlist:
    def __init__(
        self,
        settings: SettingsService,
        profiles: ProfileService,
        suggestions: Suggestions,
        *,
        plex_film: Callable[[str], Awaitable[int | None]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`plex_film`: a Plex film's TMDB id by its ratingKey, as Plex's last check stored it
        (None: not known; without it, Plex rows are joined only by what the phone sent). `now`: for
        tests."""
        self._settings = settings
        self._profiles = profiles
        self._suggestions = suggestions
        self._plex_film = plex_film
        self._now = now
        self._lock = asyncio.Lock()
        self._details: CardDetails | None = None

    def use_details(self, details: CardDetails) -> None:
        """What `details=1` adds to the rows (card_details.py); set once the books are made."""
        self._details = details

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/shortlist"): self._read,
            ("PUT", "/v1/shortlist/{key}"): self._add,
            ("DELETE", "/v1/shortlist/{key}"): self._take_off,
            ("DELETE", "/v1/shortlist"): self._clear,
        }

    def _answer(self, request: Request) -> Reply:
        current = self._settings.current
        items = [
            _shown(item) | {"can_remove": _may_remove(request, item)}
            for item in current.phone_shortlist
        ]
        if self._details is not None and request.query.get("details") == "1":
            self._details.add(items)
        return Reply(200, {"version": current.phone_shortlist_version, "items": items})

    async def _film_of(self, item: ShortItem) -> int | None:
        """The row's film's TMDB id (see the module docstring); None for a series."""
        if item.kind != "movie":
            return None
        if item.tmdb_id is not None:
            return item.tmdb_id
        if item.suggestion_id is not None:
            return item.suggestion_id
        found = _PLEX_KEY.fullmatch(item.plex_key or "")
        if found is None or self._plex_film is None:
            return None
        return await self._plex_film(found.group(1))

    async def _with_film(self, item: ShortItem) -> ShortItem:
        film = await self._film_of(item)
        return item if film == item.tmdb_id else item.model_copy(update={"tmdb_id": film})

    async def _healed(self) -> None:
        """Call with the lock held: rows stored twice for one film (before 2026-12-02) joined."""
        items = self._settings.current.phone_shortlist
        if not any(item.kind == "movie" and item.tmdb_id is None for item in items):
            return
        known = tuple([await self._with_film(item) for item in items])
        if known != items:
            await self._save(merged(known))

    async def _save(self, items: tuple[ShortItem, ...]) -> None:
        """Call with the lock held, and only for a real change."""
        await self._settings.update(
            phone_shortlist=items,
            phone_shortlist_version=self._settings.current.phone_shortlist_version + 1,
        )

    async def _read(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        async with self._lock:
            await self._healed()
        return self._answer(request)

    async def _add(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        if not request.allowed.tonight_add:
            return not_allowed()
        item = self._item_from(request)
        if item is None:
            return bad_request()
        assert request.phone is not None
        if item.suggestion_id is not None and not await self._suggestions.offered(
            item.kind, item.suggestion_id, request.phone.profile_id
        ):
            item = item.model_copy(update={"suggestion_id": None})
        async with self._lock:
            await self._healed()
            item = await self._with_film(item)
            items = self._settings.current.phone_shortlist
            if not any(item.key in _keys(row) for row in items):
                same = any(_same_film(row, item) for row in items)
                if len(items) >= MAX_ITEMS and not same:
                    return error_reply(
                        400, "bad_request", t("The shortlist is full, so clear it first.")
                    )
                joined = merged((*items, item))
                if joined != items:
                    await self._save(joined)
        return self._answer(request)

    async def _take_off(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        key = request.query["key"]
        async with self._lock:
            items = self._settings.current.phone_shortlist
            gone = [row for row in items if key in _keys(row)]
            if request.allowed.tonight_remove is Removal.NONE or not all(
                _may_remove(request, row) for row in gone
            ):
                return not_allowed()
            kept = tuple(row for row in items if row not in gone)
            if len(kept) != len(items):
                await self._save(kept)
        return self._answer(request)

    async def _clear(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        if request.allowed.tonight_remove is Removal.NONE:
            return not_allowed()
        async with self._lock:
            items = self._settings.current.phone_shortlist
            kept = tuple(row for row in items if not _may_remove(request, row))
            if len(kept) != len(items):
                await self._save(kept)
        return self._answer(request)

    def _item_from(self, request: Request) -> ShortItem | None:
        """The row the phone asks for, or None when it makes no sense."""
        assert request.phone is not None  # the server lets only paired phones through
        body = request.body
        key = request.query["key"]
        kind, title = body.get("kind"), body.get("title")
        year, suggestion_id = body.get("year"), body.get("suggestion_id")
        picture, plex_key = body.get("poster_url"), body.get("plex_key")
        tmdb_id = body.get("tmdb_id")
        if (
            not _text(key)
            or kind not in ("movie", "series")
            or not _text(title)
            or not (year is None or (_whole_number(year) and year in _YEARS))
            or not (suggestion_id is None or _whole_number(suggestion_id))
            or not (picture is None or isinstance(picture, str))
            or not (plex_key is None or _text(plex_key))
            or not (tmdb_id is None or (_whole_number(tmdb_id) and tmdb_id > 0))
        ):
            return None
        person = self._profiles.get(request.phone.profile_id)
        return ShortItem(
            key=key,
            kind=kind,
            title=title,
            year=year,
            poster_url=_safe_picture(picture) if picture is not None else None,
            plex_key=plex_key,
            suggestion_id=suggestion_id,
            tmdb_id=tmdb_id if kind == "movie" else None,
            added_by=(person.name if person is not None else None) or request.phone.name,
            added_by_id=request.phone.profile_id,
            added_at=self._now(),
        )


def _may_remove(request: Request, item: ShortItem) -> bool:
    assert request.phone is not None  # the server lets only paired phones through
    removal = request.allowed.tonight_remove
    if removal is Removal.OWN:
        return item.added_by_id == request.phone.profile_id
    return removal is Removal.ALL


def _shown(item: ShortItem) -> dict[str, object]:
    """A row as the phone reads it: its fields, and every key it answers to (`keys`: its own first)."""
    shown: dict[str, object] = item.model_dump(mode="json", exclude={"other_keys"})
    shown["keys"] = list(_keys(item))
    return shown
