"""The places "Move to …" sends to (owner 2026-12-28; contract docs/companion/2026-12-28-move-to-contract.md, §2).

A place has a name, a folder for shows and a folder for films (`Settings.move_places`: this PC's own, never in a
backup). Up to MAX_PLACES; the apps name one by its `id`, which stays with it.

- **The first place, "Library"**, is filled in once for a person who has none (`Settings.move_places_filled` says
  it was): from the folders MediaForge's rules send shows / films to (the rules' own folders and the library
  folders they move to), never from the folder library's own lists (the carry put the destinations there too, beside
  the folders downloads land in), and never the folders the rule for AirGrabber's own downloads puts them in (`landing`:
  what is moved comes from there); a kind with exactly one such folder gets it. Where the rules say nothing clear,
  Plex's library folders as this PC reaches them (`PlaybackService.plex_places`), again only when there is exactly
  one of a kind. With neither it stays unfilled and is looked at again next time (MediaForge may not be up yet:
  until it is, nothing is guessed). Once filled, or once a list was saved (an emptied one too), it is never filled
  again.
- **A change** (`replace`) is all or nothing and refused with one sentence (`PlacesRefused`) for a missing name, a
  name used twice, no folder, a folder that isn't there, or a folder a rule watches (or one inside it: what is put
  there would be found again). Whether a folder is there is asked in a thread under `timeout_s`: a share that is
  asleep is a `TimeoutError` (the route answers 504 `folder_timeout`), never a request that waits. Without
  MediaForge's rules to read, the watched folders can't be checked: `ForgeNotReady`.

Logs give counts only, never a name or a folder.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.i18n import N_, t
from app.models import MovePlace
from app.services.move_paths import inside, same
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

MAX_PLACES = 8
NAME_LONGEST = 60
FOLDER_LONGEST = 1024
CHECK_TIMEOUT_S = 10.0  # the longest a folder's "is it there?" may take (a share asleep)

FIRST_PLACE = N_("Library")
NO_NAME_TEXT = N_("Give the place a name.")
NAME_TWICE_TEXT = N_("Two places have the same name, so give one of them another name.")
NO_FOLDER_TEXT = N_("Choose a folder for shows or for films.")
NOT_THERE_TEXT = N_("AirGrabber can't find that folder, so choose another one.")
WATCHED_TEXT = N_(
    "MediaForge watches that folder, so what is moved there would be found again. Choose another one."
)
TOO_MANY_TEXT = N_("That's too many places, so remove one first.")
UNREADABLE_TEXT = N_("AirGrabber can't read those places, so update the app and try again.")


class PlacesRefused(Exception):
    """A change that can't be stored; `str()` is the sentence to show (translated)."""


class ForgeNotReady(Exception):
    """MediaForge's rules can't be read yet (it is starting, or isn't running)."""


@dataclass(frozen=True, slots=True)
class RuleFolders:
    """What MediaForge's rules say, as folders (text, as set): `watched` (never a place), and where
    `shows` / `films` are sent by the rules that run (their own folder or the library folder); `landing`:
    where the rule for AirGrabber's own downloads puts them (what a person moves on from, so never the first
    place, though they may choose it themselves)."""

    watched: tuple[str, ...]
    shows: tuple[str, ...]
    films: tuple[str, ...]
    landing: tuple[str, ...] = ()


class Rules(Protocol):
    async def folders(self) -> RuleFolders | None:
        """The rules' folders, or None while MediaForge isn't there to say."""
        ...


class PlexPlaces(Protocol):
    async def plex_places(self, kind: Literal["show", "movie"]) -> list[str]:
        """Plex's library folders of a kind ("show" / "movie") as this PC reaches them."""
        ...


def _is_folder(folder: str) -> bool:
    return os.path.isdir(folder)


def _distinct(folders: Sequence[str]) -> list[str]:
    found: list[str] = []
    for folder in folders:
        if folder.strip() and not any(same(folder, one) for one in found):
            found.append(folder.strip())
    return found


class MovePlaces:
    def __init__(
        self,
        settings: SettingsService,
        rules: Rules,
        plex: PlexPlaces,
        *,
        is_folder: Callable[[str], bool] = _is_folder,
        timeout_s: float = CHECK_TIMEOUT_S,
    ) -> None:
        """`is_folder`: blocking, run in a thread (tests pass a fake)."""
        self._settings = settings
        self._rules = rules
        self._plex = plex
        self._is_folder = is_folder
        self._timeout_s = timeout_s
        self._lock = asyncio.Lock()  # one fill or change at a time

    @property
    def current(self) -> tuple[MovePlace, ...]:
        """The places as they are stored now (the first one not filled in here)."""
        return self._settings.current.move_places

    def get(self, place_id: int) -> MovePlace | None:
        return next((place for place in self.current if place.id == place_id), None)

    async def places(self) -> tuple[MovePlace, ...]:
        """The places, the first one filled in when it is time (`fill_once`)."""
        await self.fill_once()
        return self.current

    # -- the first place -------------------------------------------------------------------------

    async def fill_once(self) -> bool:
        """Put "Library" in the list the first time there is one clear answer (see the module
        docstring); True when it did."""
        if self._settings.current.move_places_filled:
            return False
        async with self._lock:
            if self._settings.current.move_places_filled:
                return False
            found = await self._first_place()
            if found is None:
                return False
            await self._settings.update(move_places=(found,), move_places_filled=True)
        log.info("Move to: the first place was filled in")
        return True

    async def _first_place(self) -> MovePlace | None:
        rules = await self._rules.folders()
        if rules is None:
            return None
        never = (*rules.watched, *rules.landing)
        folders = {
            "shows": await self._clear(rules.shows, never, "show"),
            "films": await self._clear(rules.films, never, "movie"),
        }
        if not any(folders.values()):
            return None
        return MovePlace(
            id=1, name=t(FIRST_PLACE), shows_folder=folders["shows"], films_folder=folders["films"]
        )

    async def _clear(self, sent_to: Sequence[str], never: Sequence[str], plex_kind: Literal["show", "movie"]) -> str:
        """The one folder of a kind, "" when there isn't exactly one: the rules' first, else Plex's."""
        ours = [folder for folder in _distinct(sent_to) if not any(same(folder, one) for one in never)]
        if len(ours) == 1:
            return ours[0]
        if ours:
            return ""  # more than one: no clear answer, and Plex doesn't overrule the rules
        theirs = [
            folder
            for folder in _distinct(await self._plex.plex_places(plex_kind))
            if not any(same(folder, one) for one in never)
        ]
        return theirs[0] if len(theirs) == 1 else ""

    # -- a change --------------------------------------------------------------------------------

    async def replace(self, wanted: Sequence[object]) -> tuple[MovePlace, ...]:
        """Store this list (each `{id?, name, shows_folder, films_folder}`) as the places: all or
        nothing. Raises PlacesRefused, ForgeNotReady, TimeoutError."""
        async with self._lock:
            places = self._read(wanted)
            rules = await self._rules.folders()
            if rules is None:
                raise ForgeNotReady
            for place in places:
                for folder in (place.shows_folder, place.films_folder):
                    if folder and any(inside(folder, one) for one in rules.watched):
                        raise PlacesRefused(t(WATCHED_TEXT))
            for folder in dict.fromkeys(
                f for place in places for f in (place.shows_folder, place.films_folder) if f
            ):
                try:
                    there = await asyncio.wait_for(
                        asyncio.to_thread(self._is_folder, folder), self._timeout_s
                    )
                except TimeoutError:
                    log.info("Move to: a place's folder didn't answer in time")
                    raise
                if not there:
                    raise PlacesRefused(t(NOT_THERE_TEXT))
            await self._settings.update(move_places=tuple(places), move_places_filled=True)
        log.info("Move to: %d place(s) saved", len(places))
        return self.current

    def _read(self, wanted: Sequence[object]) -> list[MovePlace]:
        if len(wanted) > MAX_PLACES:
            raise PlacesRefused(t(TOO_MANY_TEXT))
        known = {place.id for place in self.current}
        raw: list[Mapping[str, Any]] = []
        for one in wanted:
            if not isinstance(one, Mapping):
                raise PlacesRefused(t(UNREADABLE_TEXT))
            raw.append(one)
        taken = {one["id"] for one in raw if isinstance(one.get("id"), int)} | known
        next_id = max(taken, default=0) + 1
        places: list[MovePlace] = []
        for one in raw:
            name, shows, films, given = (
                one.get("name"), one.get("shows_folder", ""), one.get("films_folder", ""), one.get("id")
            )
            if not isinstance(name, str) or not isinstance(shows, str) or not isinstance(films, str):
                raise PlacesRefused(t(UNREADABLE_TEXT))
            if given is not None and (not isinstance(given, int) or isinstance(given, bool) or given < 1):
                raise PlacesRefused(t(UNREADABLE_TEXT))
            name, shows, films = name.strip(), shows.strip(), films.strip()
            if not name or len(name) > NAME_LONGEST:
                raise PlacesRefused(t(NO_NAME_TEXT))
            if not (shows or films):
                raise PlacesRefused(t(NO_FOLDER_TEXT))
            if len(shows) > FOLDER_LONGEST or len(films) > FOLDER_LONGEST:
                raise PlacesRefused(t(UNREADABLE_TEXT))
            if given is None or any(place.id == given for place in places):
                given, next_id = next_id, next_id + 1
            if any(place.name.casefold() == name.casefold() for place in places):
                raise PlacesRefused(t(NAME_TWICE_TEXT))
            places.append(MovePlace(id=given, name=name, shows_folder=shows, films_folder=films))
        return places
