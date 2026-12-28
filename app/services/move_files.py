"""Which files a film, show, season or episode has, for "Move to …" (owner 2026-12-28; contract
docs/companion/2026-12-28-move-to-contract.md, §3): what the folder library and Plex both know of it, as
this PC reaches it, and whether the asking person watched each one.

- **A client names a title, never a path.** Files come only from the folder library's stored rows
  (`library_files`) and Plex's listing of the title, and only those inside a library folder this PC knows
  (`PlaybackService.library_roots`: Settings › Folders', MediaForge's, Plex's through the path pairs). A file
  outside them is left out, so is a Plex file this PC can't see. A share that doesn't answer in time makes the
  whole answer None (the route says 504), never a wait.
- **Units**: a film is one unit; an episode is one unit under its first episode (a double episode "S01E03-E04",
  one file, is one unit). A unit may have several copies (the downloaded one and Plex's, two qualities); both
  sources' view of one file is one copy.
- **Watched** is what the Library page shows the asking person: their own mark in the folder library
  (`watch_places`, by TMDB id, so it counts for a Plex-only file too) or Plex's mark (the Plex account's), either
  one says so (`playback.merged_episodes`' rule).
- **`keys`** name each unit's videos as the players report them (`movie:<tmdb>`, `episode:<tmdb>:<s>:<e>`, a Plex
  ratingKey with and without `plex:`), for "is it playing now".

Nothing here touches a file on disk but through `where.reach` (Plex's paths, existence checked in a thread under
the time limit). Plex not answering is `PlexError`; the route says so. Logs: counts only, never a path, name, title
or id.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Collection, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app.models.folder_library import FileKind, LibraryFile
from app.models.plex import LibraryKind, PlexFiles, PlexTitle
from app.services.folder_library.playing import episode_item, film_item
from app.services.deleted_paths import is_aside
from app.services.move_paths import root_of, same
from app.services.playback import Located, PlayOutcome, PlayProblem, same_show
from app.services.plex import PlexError

log = logging.getLogger(__name__)

REACH_AT_ONCE = 6  # Plex's files looked for on this PC at the same time

# What the apps name: a "show" is all of a show's episodes, a "season" one season's.
WhatKind = Literal["movie", "show", "season", "episode"]
Which = Literal["watched", "all"]
UnitKind = Literal["movie", "episode"]


@dataclass(frozen=True, slots=True)
class What:
    """The title a request names (`kind` with its TMDB id, and the season / episode it asks for)."""

    kind: WhatKind
    tmdb_id: int
    season: int | None = None
    episode: int | None = None
    which: Which = "all"

    @property
    def unit_kind(self) -> UnitKind:
        return "movie" if self.kind == "movie" else "episode"


@dataclass(frozen=True, slots=True)
class Copy:
    path: str  # as this PC sees it
    quality: str | None  # "4K" / "1080p" / "720p" / "SD", None: not known
    root: str = ""  # the known library folder it lies in (as `library_roots` wrote it)
    sources: frozenset[str] = frozenset()  # "downloaded" (the folder library lists it) and / or "plex"


@dataclass(frozen=True, slots=True)
class Unit:
    kind: UnitKind
    tmdb_id: int
    season: int | None
    episode: int | None
    episode_end: int | None
    copies: tuple[Copy, ...]  # the best first
    watched: bool
    keys: frozenset[str]

    @property
    def label(self) -> str:
        """"S01E03" ("S01E03-E04" for a double episode); "" for a film."""
        if self.season is None or self.episode is None:
            return ""
        text = f"S{self.season:02d}E{self.episode:02d}"
        if self.episode_end is not None and self.episode_end > self.episode:
            text += f"-E{self.episode_end:02d}"
        return text


class Folders(Protocol):
    """FolderPlaying as this module uses it."""

    @property
    def on(self) -> bool: ...

    async def title_files(self, kind: FileKind, tmdb_id: int) -> list[LibraryFile]: ...

    async def watched_items(self, *, profile_id: int) -> set[str]: ...


class Plex(Protocol):
    @property
    def connected(self) -> bool: ...

    async def film_copies(self, key: str) -> PlexFiles | None: ...

    async def episode_copies(self, show: PlexTitle) -> list[PlexFiles]: ...


class Where(Protocol):
    """PlaybackService's side."""

    async def plex_titles(self) -> list[PlexTitle]: ...

    async def reach(self, kind: LibraryKind, server_file: str) -> Located | PlayOutcome: ...

    async def library_roots(self, kind: LibraryKind) -> list[str]: ...


@dataclass(slots=True)
class _Entry:
    """One file as the sources said it, while they are put together."""

    path: str
    quality: str | None
    season: int | None
    episode: int | None
    episode_end: int | None
    plex_marks: list[bool]
    plex_keys: set[str]
    sources: set[str]


_QUALITY = {"4K": 4, "1080p": 3, "720p": 2, "SD": 1}


def _best_first(copies: list[Copy]) -> tuple[Copy, ...]:
    return tuple(sorted(copies, key=lambda copy: (-_QUALITY.get(copy.quality or "", 0), copy.path.casefold())))


class FilesOf:
    def __init__(self, folders: Folders | None, plex: Plex, where: Where) -> None:
        self._folders = folders
        self._plex = plex
        self._where = where

    async def units(self, what: What, *, person: int) -> list[Unit] | None:
        """The title's units (the asked-for season / episode only), in order, with their copies inside
        a known library folder; None when a share didn't answer in time. Raises PlexError."""
        found = await self.units_and_unreached(what, person=person)
        return None if found is None else found[0]

    async def units_and_unreached(self, what: What, *, person: int) -> tuple[list[Unit], int] | None:
        """`units`, with how many of Plex's files of the title this PC can't reach (no path pair: they stay where they
        are; Delete says so). A file below any library's Deleted folder is no copy of anything."""
        library_kind: LibraryKind = "movie" if what.kind == "movie" else "show"
        entries: list[_Entry] = []
        entries += await self._from_folders(what)
        reached = await self._from_plex(what, library_kind)
        if reached is None:
            return None
        plex_entries, unreached = reached
        entries += plex_entries
        # After Plex's files were looked for: a path pair resting on a name alone names a library folder only once a file
        # was found through it (`PlaybackService.library_roots`).
        roots = await self._where.library_roots(library_kind)
        merged = self._merge(entries)
        rooted = [(one, root_of(one.path, roots)) for one in merged]
        inside = [(one, root) for one, root in rooted if root is not None and not is_aside(one.path, roots)]
        marks = await self._marks(person)
        units = self._units(what, inside, marks)
        log.info(
            "Move to: %d unit(s) with %d file(s) inside the library folders (%d outside, left out)",
            len(units), len(inside), len(merged) - len(inside),
        )
        return units, unreached

    # -- the sources ---------------------------------------------------------------------------

    async def _from_folders(self, what: What) -> list[_Entry]:
        if self._folders is None or not self._folders.on:
            return []
        kind: FileKind = what.unit_kind
        found: list[_Entry] = []
        for file in await self._folders.title_files(kind, what.tmdb_id):
            if what.unit_kind == "episode":
                if file.season is None or file.episode is None:
                    continue
                if not _wanted(what, file.season, file.episode, file.episode_end):
                    continue
            found.append(
                _Entry(file.path, file.quality, file.season, file.episode, file.episode_end, [], set(), {"downloaded"})
            )
        return found

    async def _from_plex(self, what: What, kind: LibraryKind) -> tuple[list[_Entry], int] | None:
        if not self._plex.connected:
            return [], 0
        titles = [
            one for one in await self._where.plex_titles()
            if one.kind == kind and one.tmdb_id == what.tmdb_id
        ]
        if kind == "show" and titles:
            titles += [
                other for other in await self._where.plex_titles()
                if other.kind == "show" and other not in titles and any(same_show(other, one) for one in titles)
            ]
        wanted: list[tuple[PlexFiles, str]] = []  # (what Plex has, the file as the server names it)
        candidates: list[tuple[PlexFiles, str]] = []  # a show's: what the title's episodes list, before the question
        for title in titles:
            if kind == "movie":
                film = await self._plex.film_copies(title.key)
                if film is not None:
                    wanted += [(film, copy.file) for copy in film.copies]
            else:
                for episode in await self._plex.episode_copies(title):
                    if episode.season is None or episode.episode is None:
                        continue
                    candidates += [(episode, copy.file) for copy in episode.copies]
        if kind == "show":
            # Plex lists a double episode (S01E03-E04.mkv) once per episode, each entry with the same file, and asking for
            # E04 alone must still bring E03's entry along (the unit is the file, its range E03-E04): a file is wanted
            # when any of its entries is, and only such files are looked for on the share.
            hits = {
                file for plex, file in candidates
                if plex.season is not None and plex.episode is not None
                and _wanted(what, plex.season, plex.episode, None)
            }
            wanted = [(plex, file) for plex, file in candidates if file in hits]
        if not wanted:
            return [], 0
        gate = asyncio.Semaphore(REACH_AT_ONCE)

        async def reach(file: str) -> Located | PlayOutcome:
            async with gate:
                return await self._where.reach(kind, file)

        answers = await asyncio.gather(*(reach(file) for _plex, file in wanted))
        found: list[_Entry] = []
        unreached = 0
        for (plex, server_file), answer in zip(wanted, answers, strict=True):
            if isinstance(answer, PlayOutcome):
                if answer.problem is PlayProblem.TIMED_OUT:
                    log.info("Move to: a share didn't answer in time")
                    return None
                unreached += 1
                continue  # not there from this PC: nothing to move from here
            quality = next(
                (copy.quality for copy in plex.copies if copy.file == server_file), None
            )
            found.append(
                _Entry(
                    answer.path, quality, plex.season, plex.episode, None,
                    [plex.watched], {f"plex:{plex.key}", plex.key}, {"plex"},
                )
            )
        return found, unreached

    # -- putting them together -----------------------------------------------------------------

    @staticmethod
    def _merge(entries: list[_Entry]) -> list[_Entry]:
        """One entry per file: both sources' view of it, a double episode's two Plex entries as one
        (first episode to last)."""
        merged: list[_Entry] = []
        for entry in entries:
            known = next((one for one in merged if same(one.path, entry.path)), None)
            if known is None:
                merged.append(entry)
                continue
            known.quality = known.quality or entry.quality
            known.plex_marks += entry.plex_marks
            known.plex_keys |= entry.plex_keys
            known.sources |= entry.sources
            spots = [n for n in (known.episode, known.episode_end, entry.episode, entry.episode_end) if n is not None]
            if spots:
                known.episode, known.episode_end = min(spots), max(spots)
        return merged

    async def _marks(self, person: int) -> set[str]:
        if self._folders is None:
            return set()
        return await self._folders.watched_items(profile_id=person)

    @staticmethod
    def _units(what: What, files: Sequence[tuple[_Entry, str | None]], marks: set[str]) -> list[Unit]:
        grouped: dict[tuple[int | None, int | None], list[tuple[_Entry, str | None]]] = {}
        for entry, root in files:
            spot = (None, None) if what.unit_kind == "movie" else (entry.season, entry.episode)
            grouped.setdefault(spot, []).append((entry, root))
        units: list[Unit] = []
        for (season, episode), group in grouped.items():
            ends = [one.episode_end for one, _root in group if one.episode_end is not None]
            if what.unit_kind == "movie":
                item = film_item(what.tmdb_id)
            elif season is None or episode is None:
                continue
            else:
                item = episode_item(what.tmdb_id, season, episode)
            plex_marks = [mark for one, _root in group for mark in one.plex_marks]
            keys = {item}
            for one, _root in group:
                keys |= one.plex_keys
            units.append(
                Unit(
                    kind=what.unit_kind,
                    tmdb_id=what.tmdb_id,
                    season=season,
                    episode=episode,
                    episode_end=max(ends) if ends else None,
                    copies=_best_first(
                        [Copy(one.path, one.quality, root or "", frozenset(one.sources)) for one, root in group]
                    ),
                    watched=item in marks or (bool(plex_marks) and all(plex_marks)),
                    keys=frozenset(keys),
                )
            )
        units.sort(key=lambda unit: (unit.season == 0, unit.season or 0, unit.episode or 0))
        return units


def _wanted(what: What, season: int, episode: int, episode_end: int | None) -> bool:
    """A show's file (season, episode(s)) is part of what the request names."""
    if what.kind == "show":
        return True
    if season != what.season:
        return False
    if what.kind == "season":
        return True
    last = episode_end if episode_end is not None else episode
    return what.episode is not None and episode <= what.episode <= last
