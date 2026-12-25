"""Where else a film or episode is in the library: the lookup behind "an upgrade replaces its old
copy, also in another folder" (owner 2026-12-25, "Replace if I chose it").

MediaForge (app/forge/core/upgrade.py, the `ElsewhereLike` seam handed to the renamer by
`AutoRenamer.use_elsewhere`) asks for a film's or episode's library files before it sorts a download
that is already there, and for whether the person picked that download themselves. This answers from
what this PC already knows, and never holds a sort up:

- **Plex** (by TMDB id; every version's file, each with that version's own quality): the server's
  paths are turned into this PC's through ▶ Play's own places (path pairs, the user's folders,
  MediaForge's folders: `PlaybackService.reach`, each folder in its own thread under its time
  limit). A file that isn't there from this PC is left out; a share that doesn't answer in time
  makes the whole answer None (nothing known), never a wait.
- **The folder library** (`library_files`, quality "4K" / "1080p" / "720p" / "SD" from its name):
  its paths as they are; MediaForge drops what is gone.
- A file both know is given once. Each file's `library` is the longest library folder of this PC it
  is in (Settings → Folders', MediaForge's, Plex's through the path pairs), else its own folder.
- `by_hand`: the person picked a download for that title lately (app/services/by_hand.py; a stuck
  download's swap keeps it); else False, and MediaForge asks.

Logs give counts and kinds only: never a path, name, title or id.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable, Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from app.models import Show
from app.models.folder_library import FileKind, LibraryFile
from app.models.plex import LibraryKind, PlexCopy, PlexTitle
from app.services.by_hand import ByHand
from app.services.playback import Located, PlayOutcome, PlayProblem
from app.services.plex import PlexError

if TYPE_CHECKING:  # Forge's types: only typed here; the real ones are imported when used
    from app.forge.core.upgrade import OldCopies
    from app.forge.models.media import MediaKind

log = logging.getLogger(__name__)

ShowLookup = Callable[[int], Awaitable[Show | None]]  # a TVMaze show by id
ShowTmdbId = Callable[[Show], Awaitable[int | None]]


class Plex(Protocol):
    @property
    def connected(self) -> bool: ...

    async def film_files(self, key: str) -> list[PlexCopy]: ...

    async def episode_files(
        self, show: PlexTitle, season: int, numbers: Collection[int]
    ) -> list[PlexCopy]: ...


class Where(Protocol):
    """PlaybackService's side: Plex's titles and where this PC reaches Plex's files."""

    async def plex_titles(self) -> list[PlexTitle]: ...

    async def reach(self, kind: LibraryKind, server_file: str) -> Located | PlayOutcome: ...

    async def library_roots(self, kind: LibraryKind) -> list[str]: ...


class Folders(Protocol):
    """FolderPlaying's side."""

    @property
    def on(self) -> bool: ...

    async def files_of(
        self, kind: FileKind, tmdb_id: int, season: int | None = None,
        episodes: Collection[int] = (),
    ) -> list[LibraryFile]: ...


def _key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def library_of(path: str, roots: Sequence[str]) -> str:
    """The longest of `roots` that `path` is below; the file's own folder when none is."""
    own = _key(path)
    best = ""
    for root in roots:
        folder = _key(root)
        if folder and own.startswith(folder.rstrip("\\/") + os.sep) and len(folder) > len(best):
            best = root
    return best or str(Path(path).parent)


class OldCopyLookup:
    def __init__(
        self,
        *,
        plex: Plex,
        where: Where,
        folders: Folders | None,
        by_hand: ByHand,
        show: ShowLookup,
        show_tmdb_id: ShowTmdbId,
    ) -> None:
        self._plex = plex
        self._where = where
        self._folders = folders
        self._by_hand = by_hand
        self._show = show
        self._show_tmdb_id = show_tmdb_id

    async def copies(
        self,
        download: Path,
        kind: MediaKind,
        tmdb_id: int,
        season: int | None,
        episodes: tuple[int, ...],
    ) -> OldCopies | None:
        """Every library video of the film / episodes known to Plex and the folder library, and
        whether the person picked this download. None when nothing can be said (Plex or a share
        didn't answer)."""
        library_kind: LibraryKind = "movie" if kind.value == "movie" else "show"
        if library_kind == "show" and (season is None or not episodes):
            return None
        found: dict[str, tuple[str, str | None]] = {}  # normalised path -> (path, quality)
        plex_count = 0
        try:
            from_plex = await self._from_plex(library_kind, tmdb_id, season, episodes)
        except PlexError as exc:
            log.info("Old copies: Plex didn't answer (%s)", type(exc).__name__)
            return None
        if from_plex is None:
            log.info("Old copies: a share didn't answer in time")
            return None
        for path, quality in from_plex:
            if _key(path) not in found:
                found[_key(path)] = (path, quality)
                plex_count += 1
        folder_count = 0
        if self._folders is not None and self._folders.on:
            files = await self._folders.files_of(
                "movie" if library_kind == "movie" else "episode", tmdb_id, season, episodes
            )
            for file in files:
                if _key(file.path) not in found:
                    found[_key(file.path)] = (file.path, file.quality)
                    folder_count += 1
        found.pop(_key(download), None)
        roots = await self._where.library_roots(library_kind)
        hand = await self._chosen(library_kind, tmdb_id, season, episodes)
        log.info(
            "Old copies: %d from Plex, %d from the folders, by hand %s",
            plex_count, folder_count, "yes" if hand else "no",
        )
        return _answer([(p, library_of(p, roots), q) for p, q in found.values()], hand)

    async def _from_plex(
        self, kind: LibraryKind, tmdb_id: int, season: int | None, episodes: Collection[int]
    ) -> list[tuple[str, str | None]] | None:
        """Plex's files, as this PC reaches them (those there now); None when a share didn't answer."""
        if not self._plex.connected:
            return []
        titles = [
            one for one in await self._where.plex_titles()
            if one.kind == kind and one.tmdb_id == tmdb_id
        ]
        if kind == "show":
            titles += [
                other for other in await self._where.plex_titles()
                if other.kind == "show" and other not in titles
                and any(_same_show(other, one) for one in titles)
            ]
        theirs: dict[str, PlexCopy] = {}
        for title in titles:
            if kind == "movie":
                copies = await self._plex.film_files(title.key)
            else:
                assert season is not None
                copies = await self._plex.episode_files(title, season, episodes)
            for copy in copies:
                theirs.setdefault(copy.file, copy)
        if not theirs:
            return []
        reached = [await self._where.reach(kind, file) for file in theirs]
        found: list[tuple[str, str | None]] = []
        for copy, answer in zip(theirs.values(), reached, strict=True):
            if isinstance(answer, Located):
                found.append((answer.path, copy.quality))
            elif answer.problem is PlayProblem.TIMED_OUT:
                return None
        return found

    async def _chosen(
        self, kind: LibraryKind, tmdb_id: int, season: int | None, episodes: Collection[int]
    ) -> bool:
        """The person picked a download for this film, or for all these episodes (or their season)."""
        if kind == "movie":
            return self._by_hand.chosen(f"movie:{tmdb_id}")
        marked: set[int] = set()
        pack = False
        shows = {
            int(parts[1]) for key in self._by_hand.keys()
            if (parts := key.split(":"))[0] in ("episode", "season") and parts[2] == str(season)
        }
        for show_id in shows:
            show = await self._show(show_id)
            if show is None or await self._show_tmdb_id(show) != tmdb_id:
                continue
            if self._by_hand.chosen(f"season:{show_id}:{season}"):
                pack = True
            marked |= {n for n in episodes if self._by_hand.chosen(f"episode:{show_id}:{season}:{n}")}
        return pack or (bool(episodes) and set(episodes) <= marked)


def _same_show(one: PlexTitle, other: PlexTitle) -> bool:
    return any(
        mine is not None and mine == theirs
        for mine, theirs in (
            (one.show_id, other.show_id),
            (one.tvdb_id, other.tvdb_id),
            (one.imdb_id, other.imdb_id),
        )
    )


def _answer(copies: Sequence[tuple[str, str, str | None]], by_hand: bool) -> OldCopies:
    from app.forge.core.upgrade import OldCopies, OldCopy

    with_quality = "quality" in OldCopy._fields
    files: list[Any] = []
    for path, library, quality in copies:
        extra = {"quality": quality} if with_quality else {}
        files.append(OldCopy(Path(path), Path(library), **extra))
    return OldCopies(tuple(files), by_hand)
