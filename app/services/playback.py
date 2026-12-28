"""▶ Play: a film or an episode from Plex opened in VLC on this PC (the info windows' "▶ Play").

Plex runs on this PC or on another machine (a NAS). This PC finds the file: as Plex names it when
that is a Windows path that is there (Plex on this PC); else through the user's own folders of that
kind (Settings → Folders' lists, the folder library's `series_folders` / `film_folders`, whatever
its "Count what's in them" switch says: only whether a file is there is read); else through
MediaForge's Series and Movies folders (Forge's settings `series_folder` / `movies_folder`, read
through the Forge runtime like app/services/download_status.py does: no SQL across the databases,
Forge's types only under TYPE_CHECKING). Those folders are often network shares.

1. Plex says which file a title is (PlexService.film_video / show_videos): the server's path,
   such as /volume1/video/Movies/Dune (2021)/Dune (2021).mkv.
2. Plex's own name first when it is a Windows path that is there. Then the file through the
   path pairs learned (`path_pairs`, worked out at each lookup, nothing stored): a folder this
   PC knows (Settings → Folders' and MediaForge's, of both kinds) whose ending is a library
   folder's ending (PlexService.locations, kept from the last check) teaches the leading parts
   that differ, /volume1 ↔ \\\\nas, so a library no folder is set for is found on the same
   share (/volume1/Multimedia/Movies/… → \\\\nas\\Multimedia\\Movies\\…). Then
   `local_candidates` turns it into the paths Windows may see under each folder: the library
   folder (one of PlexService.locations) that holds the file gives the part below it, joined onto
   the folder; then the part below the folder's own ending in the file's path (`plex_folder`'s idea
   the other way round); then the file's last TAIL_PARTS names under that folder. Each folder is
   looked at in its own thread (a NAS can hang), all at once within FIND_TIMEOUT_S
   (`_first_found`): the first folder in that order holding the file wins; one that doesn't
   answer in time leaves the others theirs, and when none had it while one didn't answer, the
   outcome says the folder didn't answer (TIMED_OUT), not that the file isn't there.
3. `launch_video` starts VLC when it is installed (`find_vlc`: Program Files, Program Files
   (x86), then the PATH), else Windows' own player (`os.startfile`). The real starts are only
   `_start_process` / `_open_with_windows`, which tests/__init__.py refuses.

`play` is `locate` (steps 1-2: a `Located` file, or the PlayOutcome saying why not) and then
`launch` (step 3). ▶ Play (app/ui/play_control.py) reads a film's video with `film_video` and a
show's with `episodes`, and hands it to AirGrabber's own player (app/ui/media_player.py), which
uses `locate` alone and `launch` only when it falls back to VLC.

The folder library (docs/folder-library/; `folder_library`, app/services/folder_library/
playing.py) is the other source, beside Plex or without it: its titles, a film's video, a show's
episodes (each at the person's place: `person`, the PC's selected one) and the file come from
what its last check stored, without Plex or MediaForge. A title of one copy plays; of two, the
best one still there (`copies`, Plex's order). With neither, ▶ Play isn't there (`available`).

A show's and a film's window sit on no shelf (docs/folder-library/2026-11-16-alongside-plex-
design.md, "The show and film windows"): a show's titles in both (`ShowTitles`, joined by TVMaze,
TheTVDB or IMDb id) give one episode list (`merged_episodes`), each episode from where it is and
the folder copy where both have it; a film in both is the folders'. What plays where is decided
per video (`is_folder_video`, its key), never per title.

What goes wrong comes back as a PlayOutcome whose `text` says so in plain words for the status
bar: Plex didn't answer, MediaForge is off or its folder isn't set, the file isn't in that folder
from this PC (or in the folder library's folders), a folder didn't answer in time. Logs give ids
and counts only: never a path, file name or title.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Literal

from app.i18n import N_, t
from app.models import FIRST_PROFILE_ID, Settings, Show
from app.models.plex import LibraryKind, PlexTitle, PlexVideo
from app.services.folder_library.playing import (
    NOT_IN_FOLDERS_TEXT,
    FolderPlaying,
    film_item,
    from_folders,
    is_folder_video,
    logged_key,
    parse_item,
)
from app.services.plex import PlexError, PlexService, PlexUnreachable, episode_order
from app.vlc_lookup import VLC_PLACES as VLC_PLACES  # where VLC is installed

if TYPE_CHECKING:  # Forge's runtime: only typed here, nothing of Forge is imported
    from app.forge.runtime import ForgeRuntime

log = logging.getLogger(__name__)

TAIL_PARTS = (3, 2)  # "Show/Season 01/file.mkv", "Dune (2021)/Dune (2021).mkv"
FIND_TIMEOUT_S = 20.0  # a share that takes longer counts as not holding the file this time
EPISODES_TTL_S = 300.0  # a show's episodes read this recently show at once in the picker

Player = Literal["vlc", "default"]

FINDING_TEXT = N_("▶ Finding {name}…")
PLAYING_VLC_TEXT = N_("▶ Playing {name} in VLC.")
PLAYING_DEFAULT_TEXT = N_("▶ Playing {name} in your video player.")
NOT_CONNECTED_TEXT = N_("Connect Plex in Settings → Plex & library first.")
PLEX_AWAY_TEXT = N_("Plex didn't answer, so try ▶ Play again in a moment.")
NO_FILE_TEXT = N_("Plex doesn't say which file {name} is.")
FORGE_OFF_TEXT = N_(
    "MediaForge is off, so AirGrabber doesn't know your Series and Movies folders."
)
NO_SERIES_TEXT = N_("Choose your Series folder in Settings › Folders, so ▶ Play can find {name}.")
NO_MOVIES_TEXT = N_("Choose your Movies folder in Settings › Folders, so ▶ Play can find {name}.")
NOT_IN_SERIES_TEXT = N_(
    "{name} isn't in your Series folder from this PC: check the Series folder in Settings › Folders."
)
NOT_IN_MOVIES_TEXT = N_(
    "{name} isn't in your Movies folder from this PC: check the Movies folder in Settings › Folders."
)
NO_PLAYER_TEXT = N_("AirGrabber couldn't start a video player for {name}.")
TIMED_OUT_TEXT = N_("The folder didn't answer in time. Try again.")


class PlayProblem(StrEnum):
    NOT_CONNECTED = "not_connected"
    PLEX_AWAY = "plex_away"  # Plex didn't answer (or said no)
    NO_FILE = "no_file"  # Plex names no file
    FORGE_OFF = "forge_off"  # MediaForge isn't running: its folders can't be read
    NO_FOLDER = "no_folder"  # its Series / Movies folder isn't set
    NOT_FOUND = "not_found"  # not in that folder from this PC
    NO_PLAYER = "no_player"  # starting the player failed
    TIMED_OUT = "timed_out"  # a folder (a share asleep) didn't answer in time, none had it


@dataclass(frozen=True, slots=True)
class PlayOutcome:
    """What ▶ Play did: played in `player`, or the `problem`; `name` is what the status bar
    names ("Dune", "The Ark S02E03"), `kind` which library folder counted, `folders` that the
    title is the folder library's (its own words for a file not found)."""

    name: str
    kind: LibraryKind
    player: Player | None = None
    problem: PlayProblem | None = None
    folders: bool = False

    @property
    def played(self) -> bool:
        return self.problem is None

    @property
    def text(self) -> str:
        """The status bar's line (translated)."""
        shows = self.kind == "show"
        match self.problem:
            case None:
                text = PLAYING_VLC_TEXT if self.player == "vlc" else PLAYING_DEFAULT_TEXT
            case PlayProblem.NOT_CONNECTED:
                return t(NOT_CONNECTED_TEXT)
            case PlayProblem.PLEX_AWAY:
                return t(PLEX_AWAY_TEXT)
            case PlayProblem.NO_FILE:
                text = NO_FILE_TEXT
            case PlayProblem.FORGE_OFF:
                return t(FORGE_OFF_TEXT)
            case PlayProblem.NO_FOLDER:
                text = NO_SERIES_TEXT if shows else NO_MOVIES_TEXT
            case PlayProblem.NOT_FOUND if self.folders:
                text = NOT_IN_FOLDERS_TEXT
            case PlayProblem.NOT_FOUND:
                text = NOT_IN_SERIES_TEXT if shows else NOT_IN_MOVIES_TEXT
            case PlayProblem.NO_PLAYER:
                text = NO_PLAYER_TEXT
            case PlayProblem.TIMED_OUT:
                return t(TIMED_OUT_TEXT)
        return t(text, name=self.name)


@dataclass(frozen=True, slots=True)
class Located:
    """Where `locate` found a video's file from this PC (`path`: never logged), with the status
    bar's `name` ("Dune", "The Ark S02E03") and the library `kind` that counted. `video`: the
    video found instead of the one asked for (a folder copy not there: Plex's copy of the same
    episode or film, which then plays and is reported as Plex's); None for the one asked."""

    name: str
    kind: LibraryKind
    path: str
    video: PlexVideo | None = None


@dataclass(frozen=True, slots=True)
class LibraryFolders:
    """MediaForge's Series and Movies folders as this PC sees them ("" = not set)."""

    series: str = ""
    movies: str = ""
    # The folders MediaForge's rules (not the one for AirGrabber's own downloads) send to: they teach path pairs like the
    # Series / Movies folders do (a library folder of the person's that Settings → Folders doesn't list), never more.
    destinations: tuple[str, ...] = ()

    def of(self, kind: LibraryKind) -> str:
        return self.series if kind == "show" else self.movies

    def taught(self) -> list[str]:
        """What these folders teach the path pairs: the Series and Movies folders and the rules' destinations."""
        return [folder for folder in (self.series, self.movies, *self.destinations) if folder.strip()]


FolderLookup = Callable[[], Awaitable[LibraryFolders | None]]
OwnFolders = Callable[[LibraryKind], Sequence[str]]  # Settings → Folders' list of a kind
Launcher = Callable[[str], Awaitable[Player]]


def settings_folders(current: Callable[[], Settings]) -> OwnFolders:
    """The user's own folders of a kind as Settings → Folders lists them (the folder library's
    `series_folders` / `film_folders`), read when asked, whether they are counted or not."""

    def of(kind: LibraryKind) -> Sequence[str]:
        settings = current()
        return settings.series_folders if kind == "show" else settings.film_folders

    return of


def forge_folders(runtime: ForgeRuntime, *, start: bool = True) -> FolderLookup:
    """MediaForge's library folders, read when asked (Forge started first when it hasn't yet;
    without `start`, None until it runs); None while it is off."""

    async def current() -> LibraryFolders | None:
        services = runtime.services or (await runtime.start() if start else None)
        if services is None:
            return None
        settings = services.settings.current
        destinations: dict[str, str] = {}
        for rule in services.rules.current:
            if not rule.on or rule.stays or rule.airgrabber:
                continue
            for kind in rule.kinds():
                target = rule.target(kind)
                folder = target.folder.strip()
                if target.to == "folder" and folder:
                    destinations.setdefault(folder.replace("/", "\\").rstrip("\\").casefold(), folder)
        return LibraryFolders(
            series=settings.series_folder, movies=settings.movies_folder, destinations=tuple(destinations.values())
        )

    return current


# -- the pure part ---------------------------------------------------------------------------------


WINDOWS = sys.platform == "win32"  # what a file this machine opens looks like (tests switch it)


def _posix_folder(folder: str) -> bool:
    """One of this machine's folders the POSIX way ("/media/films": the Docker image's), not a
    Windows one ("D:\\Media", "\\\\nas\\video", or "//nas/video")."""
    folder = folder.strip()
    # Only away from Windows: there "/x" stays what it was in 3.28.1 (a Windows path).
    return not WINDOWS and folder.startswith("/") and not folder.startswith("//")


def _join(folder: str, names: Sequence[str]) -> str:
    """`names` below one of this machine's folders, the way that folder is written."""
    if _posix_folder(folder):
        return str(PurePosixPath(folder.strip(), *names))
    return str(PureWindowsPath(folder, *names))


def _windows_server(path: str) -> bool:
    """The server writes `path` the Windows way ("D:\\Media\\…", "\\\\host\\share\\…")."""
    return "\\" in path or (len(path) > 1 and path[1] == ":")


def _server_names(path: str) -> list[str]:
    """A path's names as the Plex server writes it: POSIX ("/volume1/video/TV/…") or Windows
    ("D:\\Media\\TV\\…", its drive the first name)."""
    if _windows_server(path):
        windows = PureWindowsPath(path)
        rest = [name for name in windows.parts[1:] if name]
        return [windows.drive, *rest] if windows.drive else rest
    return [name for name in PurePosixPath(path).parts[1:] if name]


def _safe(names: Sequence[str]) -> bool:
    """Names that stay below the folder they are joined onto."""
    return bool(names) and all(
        name not in (".", "..") and not any(c in name for c in ':\\/') for name in names
    )


def _windows_names(folder: str) -> list[str]:
    """A Windows folder's names, a network path's share first (its server left out), as
    app/services/plex.py's `plex_folder` reads them (a POSIX folder's: all its names)."""
    if _posix_folder(folder):
        return [name for name in PurePosixPath(folder.strip()).parts[1:] if name]
    path = PureWindowsPath(folder)
    share = [path.drive.rstrip("\\").split("\\")[-1]] if path.drive.startswith("\\\\") else []
    return [name for name in [*share, *path.parts[1:]] if name]


def _below_shared_ending(names: Sequence[str], folder: str) -> list[str] | None:
    """The file's names below the longest ending of `folder` that its path holds in one piece
    (the share video's folder TV is /volume1/video/TV on the server: `plex_folder` the other
    way round); None when no ending fits."""
    mine = [name.casefold() for name in _windows_names(folder)]
    folded = [name.casefold() for name in names]
    for size in range(len(mine), 0, -1):
        ending = mine[-size:]
        for start in range(len(folded) - size - 1, -1, -1):  # the deepest, leaving a name below
            if folded[start : start + size] == ending:
                return list(names[start + size :])
    return None


def local_candidates(server_file: str, locations: Iterable[str], folder: str) -> list[str]:
    """Where the server's `server_file` may be under `folder` (as Windows sees it), most likely
    first: the part below the library folder (one of `locations`, the longest that holds it)
    joined onto `folder`; the part below the longest ending of `folder` the file's path holds;
    then the file's last TAIL_PARTS names. None without a folder."""
    names = _server_names(server_file)
    if not folder.strip() or not names:
        return []
    folded = [name.casefold() for name in names]
    below: list[str] | None = None
    held = 0
    for location in locations:
        prefix = [name.casefold() for name in _server_names(location)]
        if held < len(prefix) < len(folded) and folded[: len(prefix)] == prefix:
            below, held = names[len(prefix) :], len(prefix)
    tails = [names[-size:] for size in TAIL_PARTS if size < len(names)]
    found: list[str] = []
    for rest in [below, _below_shared_ending(names, folder), *tails]:
        if rest is None or not _safe(rest):
            continue
        path = _join(folder, rest)
        if path not in found:
            found.append(path)
    return found


def _folded(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(name.casefold() for name in names)


@dataclass(frozen=True, slots=True)
class PathPair:
    """Where the Plex server's files are from this PC, learned from a folder this PC knows and
    the library folder (a Location) it is: a server path whose names start with `server` (a
    Windows server's when `windows`, its drive the first name) is this PC's `root` ("C:\\",
    "\\\\nas\\") + `names` + the rest. `shared`: how many names their endings had in common."""

    windows: bool
    server: tuple[str, ...]
    root: str
    names: tuple[str, ...]
    shared: int
    # Rests on a last name alone (both folders have more names that differ), or on a parent folder's guess: only a file
    # found through it proves it (`PlaybackService._proven`); Play tries it, a library folder is never taken from it.
    weak: bool = field(default=False, compare=False)

    @property
    def key(self) -> tuple[bool, tuple[str, ...], str, tuple[str, ...]]:
        """The pair as Windows compares it (case-insensitive)."""
        return self.windows, _folded(self.server), self.root.casefold(), _folded(self.names)

    @property
    def _separator(self) -> str:
        return "/" if self.root == "/" else "\\"

    @property
    def same_place(self) -> bool:
        """The PC sees the server's path as it is (Plex on this PC, or the same folders as the
        Docker image): nothing to map."""
        if self.root == "/":
            return not self.windows and self.server == self.names
        pc = self.root + "\\".join(self.names)
        return self.windows and "\\".join(self.server).casefold() == pc.rstrip("\\").casefold()

    def mapped(self, server_file: str) -> str | None:
        """`server_file` as this PC sees it through this pair; None when it isn't below the
        pair's server part (or would climb out of it)."""
        if _windows_server(server_file) != self.windows:
            return None
        names = _server_names(server_file)
        size = len(self.server)
        if len(names) <= size or _folded(names[:size]) != _folded(self.server):
            return None
        rest = names[size:]
        if not _safe(rest):
            return None
        return self.root + self._separator.join([*self.names, *rest])


def _pc_parts(folder: str) -> tuple[str, list[str]] | None:
    """A Windows folder's root ("C:\\", "\\\\nas\\": a share's name is then the first name) and
    names; None for one that isn't a full path. A POSIX folder (the Docker image's): "/" and
    its names."""
    if _posix_folder(folder):
        names = [name for name in PurePosixPath(folder.strip()).parts[1:] if name]
        return ("/", names) if names else None
    path = PureWindowsPath(folder.strip())
    if not path.drive or not path.root:
        return None
    if not path.drive.startswith("\\\\"):
        return path.drive + "\\", [name for name in path.parts[1:] if name]
    host, _, share = path.drive[2:].partition("\\")
    if not host or not share or "\\" in share or host in ("?", "."):
        return None
    return f"\\\\{host}\\", [share, *(name for name in path.parts[1:] if name)]


def _ancestors(names: Sequence[str]) -> list[Sequence[str]]:
    """A folder's names cut shorter, each with at least one name left (its parent folders)."""
    return [names[:size] for size in range(len(names) - 1, 0, -1)]


def path_pairs(folders: Iterable[str], locations: Iterable[str], *, parents: bool = False) -> list[PathPair]:
    """The server → PC prefixes the folders this PC knows teach: a folder whose ending (≥ 1
    whole name, compared as Windows does) is a library folder's ending gives the leading parts
    that differ (/volume1/Multimedia/Downloaded and To See/movies ↔ \\\\nas\\Multimedia\\
    Downloaded and To See\\movies: /volume1 ↔ \\\\nas\\). A match counts only as the longest of
    its folder's and of its library folder's (so `movies` alone doesn't pair that folder with
    another library's /volume1/Multimedia/Movies). Most specific first, each pair once; a
    library folder no known folder matches teaches nothing.

    A pair that rests on a last name alone (the folder and the library folder share exactly their last name while
    both have more names, which differ: ...\\Downloaded and To See\\series and /volume1/Multimedia/Series) is `weak`:
    it may be wrong, and only a file that is really there proves it. `parents`: also the pairs of the folders'
    parent folders against the libraries' (\\\\nas\\Multimedia against /volume1/Multimedia), all weak, after the
    others: what teaches the right pair when the folders this PC knows are not the libraries."""
    known = [found for one in dict.fromkeys(f.strip() for f in folders) if (found := _pc_parts(one))]
    places = list(dict.fromkeys(place for place in locations if place.strip()))
    matches: list[tuple[int, int, PathPair]] = []
    for mine_at, (root, names) in enumerate(known):
        mine = [name.casefold() for name in names]
        for theirs_at, location in enumerate(places):
            server = _server_names(location)
            theirs = [name.casefold() for name in server]
            shared = 0
            while shared < min(len(mine), len(theirs)) and mine[-1 - shared] == theirs[-1 - shared]:
                shared += 1
            if shared:
                pair = PathPair(
                    windows=_windows_server(location),
                    server=tuple(server[: len(server) - shared]),
                    root=root,
                    names=tuple(names[: len(names) - shared]),
                    shared=shared,
                    weak=shared == 1 and len(mine) > 1 and len(theirs) > 1,
                )
                matches.append((mine_at, theirs_at, pair))
    best_mine: dict[int, int] = {}
    best_theirs: dict[int, int] = {}
    for mine_at, theirs_at, pair in matches:
        best_mine[mine_at] = max(best_mine.get(mine_at, 0), pair.shared)
        best_theirs[theirs_at] = max(best_theirs.get(theirs_at, 0), pair.shared)
    kept: dict[tuple[bool, tuple[str, ...], str, tuple[str, ...]], PathPair] = {}
    for mine_at, theirs_at, pair in matches:
        if pair.shared < best_mine[mine_at] or pair.shared < best_theirs[theirs_at]:
            continue
        if pair.same_place:
            continue
        other = kept.get(pair.key)
        if other is None or other.shared < pair.shared:
            kept[pair.key] = pair
    ordered = sorted(kept.values(), key=lambda pair: (-len(pair.server), -pair.shared))
    if parents:
        ordered += _parent_pairs(known, places, {pair.key for pair in ordered})
    return ordered


def _parent_pairs(
    known: Sequence[tuple[str, list[str]]], places: Sequence[str], taken: set[tuple[bool, tuple[str, ...], str, tuple[str, ...]]]
) -> list[PathPair]:
    """The weak pairs of the known folders' parent folders against the library folders' parents."""
    more: dict[tuple[bool, tuple[str, ...], str, tuple[str, ...]], PathPair] = {}
    for root, names in known:
        for mine in _ancestors(names):
            for location in places:
                server_names = _server_names(location)
                for theirs in _ancestors(server_names):
                    shared = 0
                    while shared < min(len(mine), len(theirs)) and mine[-1 - shared].casefold() == theirs[-1 - shared].casefold():
                        shared += 1
                    if not shared:
                        continue
                    pair = PathPair(
                        windows=_windows_server(location),
                        server=tuple(theirs[: len(theirs) - shared]),
                        root=root,
                        names=tuple(mine[: len(mine) - shared]),
                        shared=shared,
                        weak=True,
                    )
                    if pair.key not in taken and pair.key not in more and not pair.same_place:
                        more[pair.key] = pair
    return sorted(more.values(), key=lambda pair: (-len(pair.server), -pair.shared))


def next_episode(videos: Sequence[PlexVideo]) -> PlexVideo | None:
    """The episode the picker selects: the first unwatched one in order (the specials only when
    there are no others); when all are watched, the first. Each video is watched by its own
    source's state (Plex's, or the person's place in the folders), so a show watched in Plex
    goes on into the folders' first unwatched episode."""
    regular = [video for video in videos if video.season]
    pool = regular or list(videos)
    return next((video for video in pool if not video.watched), pool[0] if pool else None)


def episode_name(show: str, video: PlexVideo) -> str:
    """"The Ark S02E03" (the status bar's name of an episode)."""
    code = ""
    if video.season is not None:
        code = f"S{video.season:02d}"
        if video.episode is not None:
            code += f"E{video.episode:02d}"
    return f"{show} {code}".strip()


def find_vlc(
    environ: Mapping[str, str] = os.environ,
    *,
    is_file: Callable[[str], bool] = os.path.isfile,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """VLC's vlc.exe: in Program Files, Program Files (x86), else on the PATH; None when it
    isn't installed."""
    for variable, below in VLC_PLACES:
        root = environ.get(variable)
        if root:
            path = str(PureWindowsPath(root, below))
            if is_file(path):
                return path
    return which("vlc")


# -- starting the player ---------------------------------------------------------------------------


def _start_process(args: list[str]) -> None:
    """Start a program and never wait for it (it outlives AirGrabber). The one real start."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(  # noqa: S603
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


def _open_with_windows(path: str) -> None:
    """Windows' own player for the file (its file type's program)."""
    startfile: Callable[[str], None] = getattr(os, "startfile")
    startfile(path)


async def launch_video(path: str) -> Player:
    """Open `path` in VLC when it is installed, else in Windows' own player. Raises OSError.
    VLC is started straight from the loop (Popen returns at once; asyncio's own subprocess
    would end VLC when AirGrabber quits); Windows' file-type lookup runs in a thread."""
    vlc = await asyncio.to_thread(find_vlc)
    if vlc is not None:
        _start_process([vlc, path])
        return "vlc"
    await asyncio.to_thread(_open_with_windows, path)
    return "default"


def _first_existing(paths: Sequence[str], exists: Callable[[str], bool]) -> int | None:
    for index, path in enumerate(paths):
        try:
            if exists(path):
                return index
        except OSError:
            continue
    return None


def windows_file(path: str) -> bool:
    """A file name Windows can open as it is: on a drive (D:\\Media\\…) or a network share
    (\\\\server\\share\\…); not a POSIX path (a NAS's /volume1/…)."""
    if not path.strip():
        return False
    windows = PureWindowsPath(path)
    return bool(windows.drive) and windows.is_absolute()


def own_file(path: str) -> bool:
    """A file name this machine can open as it is: a Windows one on Windows (`windows_file`),
    a full POSIX one elsewhere (the Docker image: Plex on the same NAS may name its files the
    way the image sees them)."""
    if WINDOWS:
        return windows_file(path)
    return _posix_folder(path)


def _hit(task: asyncio.Future[int | None]) -> int | None:
    """A finished look's index of the path found; None when it found none or failed."""
    if not task.done() or task.cancelled() or task.exception() is not None:
        return None
    return task.result()


# -- the service -----------------------------------------------------------------------------------


def same_show(one: PlexTitle, other: PlexTitle) -> bool:
    """Two Plex titles of one show: the same TVMaze id, TheTVDB id or IMDb id."""
    return any(
        mine is not None and mine == theirs
        for mine, theirs in (
            (one.show_id, other.show_id),
            (one.tvdb_id, other.tvdb_id),
            (one.imdb_id, other.imdb_id),
        )
    )


@dataclass(frozen=True, slots=True)
class ShowTitles:
    """A show's window's titles: Plex's and the folder library's, joined by TVMaze, TheTVDB or
    IMDb id (one of them at least). Its episodes are both's (`PlaybackService.episodes`)."""

    plex: PlexTitle | None = None
    folders: PlexTitle | None = None
    tmdb_id: int | None = None  # TMDB's id of the show when neither title names one

    def __post_init__(self) -> None:
        if self.plex is None and self.folders is None:
            raise ValueError("A show's titles need one at least")

    @property
    def main(self) -> PlexTitle:
        """The title the picker and the player name and carry languages by: Plex's (with the
        folders' TMDB id, else `tmdb_id`, when Plex's has none), else the folders'."""
        plex, folders = self.plex, self.folders
        if plex is None:
            if folders is None:  # never: __post_init__
                raise ValueError("A show's titles need one at least")
            return folders
        tmdb_id = (folders.tmdb_id if folders is not None else None) or self.tmdb_id
        if plex.tmdb_id is None and tmdb_id is not None:
            return plex.model_copy(update={"tmdb_id": tmdb_id})
        return plex

    @property
    def key(self) -> str:
        """What a kept episode list is kept by."""
        return " ".join(one.key for one in (self.plex, self.folders) if one is not None)

    @classmethod
    def of(cls, title: PlexTitle) -> ShowTitles:
        """A lone title (a Continue watching card's): its own source only."""
        return cls(folders=title) if from_folders(title) else cls(plex=title)


@dataclass(frozen=True, slots=True)
class EpisodeCopies:
    """One episode's copies as the last `episodes` read them: Plex's own (its place is the Plex
    account's, the house's) and the folders' (the asking person's place), either None when that
    place has none, and `merged`, what the picker lists (`merged_episodes`: the folder copy where
    both have one, watched when either source says so)."""

    plex: PlexVideo | None
    folders: PlexVideo | None
    merged: PlexVideo


@dataclass(frozen=True, slots=True)
class ShowCopies:
    """A show's `EpisodeCopies` by (season, episode), the specials (season 0) too. `complete`:
    Plex's side was read (or the show has no Plex title); False when Plex didn't answer and only
    the folders' copies are here, so what Plex says of an episode is not known."""

    episodes: Mapping[tuple[int, int], EpisodeCopies]
    complete: bool


def _copies_of(
    plex: Sequence[PlexVideo], folders: Sequence[PlexVideo], merged: Sequence[PlexVideo],
    *, complete: bool,
) -> ShowCopies:
    def spots(videos: Sequence[PlexVideo]) -> dict[tuple[int, int], PlexVideo]:
        return {
            (video.season, video.episode): video
            for video in videos
            if video.season is not None and video.episode is not None
        }

    by_plex, by_folders = spots(plex), spots(folders)
    return ShowCopies(
        {
            spot: EpisodeCopies(by_plex.get(spot), by_folders.get(spot), video)
            for spot, video in spots(merged).items()
        },
        complete,
    )


def _matched_show(show: Show, shows: Sequence[PlexTitle]) -> PlexTitle | None:
    """The title of a TVMaze show among `shows`: by the TVMaze id a check matched it to, else its
    TheTVDB id, else its IMDb id (as app/services/plex.py's `match_scan` matches); of several
    (Plex may keep one show as two titles), the one with most episodes."""
    by_id = [title for title in shows if title.show_id == show.id]
    by_tvdb = [one for one in shows if show.tvdb_id is not None and one.tvdb_id == show.tvdb_id]
    by_imdb = [one for one in shows if show.imdb_id is not None and one.imdb_id == show.imdb_id]
    found = by_id or by_tvdb or by_imdb
    return max(found, key=lambda title: title.episodes or 0) if found else None


def _film(
    tmdb_id: int | None, imdb_id: str | None, titles: Sequence[PlexTitle]
) -> PlexTitle | None:
    for title in titles:
        if title.kind == "movie" and (
            (tmdb_id is not None and title.tmdb_id == tmdb_id)
            or (imdb_id is not None and title.imdb_id == imdb_id)
        ):
            return title
    return None


def _titles_of(titles: ShowTitles | PlexTitle) -> ShowTitles:
    return titles if isinstance(titles, ShowTitles) else ShowTitles.of(titles)


def merged_episodes(
    plex: Sequence[PlexVideo],
    folders: Sequence[PlexVideo],
    marked: Collection[tuple[int, int]] = (),
) -> list[PlexVideo]:
    """A show's episodes from both places, in order, one per (season, episode): the folder copy
    where both have one (it is the one just downloaded, on this PC), at its own place. Watched
    when either source says so: Plex's mark, or the person's in `watch_places` (the folder
    copy's own, or `marked`: the (season, episode)s the person watched from the folders, which
    counts for a Plex-only episode too: one moved into Plex's folder by hand, say)."""
    plex_spots = {
        (video.season, video.episode): video
        for video in plex
        if video.season is not None and video.episode is not None
    }
    found: list[PlexVideo] = []
    taken: set[tuple[int, int]] = set()
    for video in folders:
        if video.season is not None and video.episode is not None:
            taken.add((video.season, video.episode))
            other = plex_spots.get((video.season, video.episode))
            if other is not None and other.watched and not video.watched:
                video = video.model_copy(update={"watched": True})
            if other is not None and other.title and not video.title:  # Plex's episode name
                video = video.model_copy(update={"title": other.title})
        found.append(video)
    for video in plex:
        spot = (video.season, video.episode)
        if spot[0] is None or spot[1] is None:
            found.append(video)
        elif (spot[0], spot[1]) not in taken:
            if not video.watched and (spot[0], spot[1]) in marked:
                video = video.model_copy(update={"watched": True})
            found.append(video)
    found.sort(key=episode_order)
    return found


def plex_copies(plex: Sequence[PlexVideo], folders: Sequence[PlexVideo]) -> dict[str, PlexVideo]:
    """Plex's copy of each episode both places have, by the folder copy's key: what plays when
    the folder copy isn't there from this PC (moved into Plex's folder by hand, a sleeping
    NAS)."""
    by_spot: dict[tuple[int | None, int | None], PlexVideo] = {
        (video.season, video.episode): video
        for video in plex
        if video.season is not None and video.episode is not None
    }
    return {
        video.key: by_spot[video.season, video.episode]
        for video in folders
        if (video.season, video.episode) in by_spot
    }


SeasonNames = Callable[[int, int], Awaitable[Mapping[int, str]]]
"""A show's (TMDB id) season's episode names by number (`TMDBEpisodeNames`)."""

NAMES_TIMEOUT_S = 5.0  # a season's names from TMDB by then, else the episodes go without


class TMDBEpisodeNames:
    """TMDB's episode names, per show and season, kept for the run: the folder copies' names
    (a file carries none) for the player's title line and the episode list. `fetch`:
    TMDBClient.tv_season. Nothing on failure (no key, no answer): an empty season, asked again
    next time."""

    def __init__(self, fetch: Callable[[int, int], Awaitable[object]]) -> None:
        self._fetch = fetch
        self._kept: dict[tuple[int, int], Mapping[int, str]] = {}

    async def __call__(self, tv_id: int, season: int) -> Mapping[int, str]:
        kept = self._kept.get((tv_id, season))
        if kept is not None:
            return kept
        try:
            found = await asyncio.wait_for(self._fetch(tv_id, season), NAMES_TIMEOUT_S)
        except Exception as exc:  # TMDBError, a timeout: the episodes go without names
            log.info("Play: TMDB's episode names didn't come (%s)", type(exc).__name__)
            return {}
        episodes = getattr(found, "episodes", ()) or ()
        names = {
            int(episode.episode_number): str(episode.name)
            for episode in episodes
            if getattr(episode, "name", "")
        }
        self._kept[(tv_id, season)] = names
        return names


class PlaybackService:
    """`services.playback`: which library title an info window shows, and ▶ Play."""

    def __init__(
        self,
        plex: PlexService,
        folders: FolderLookup,
        *,
        folder_library: FolderPlaying | None = None,
        person: Callable[[], int] | None = None,
        show_tmdb_id: Callable[[Show], Awaitable[int | None]] | None = None,
        own_folders: OwnFolders | None = None,
        episode_names: SeasonNames | None = None,
        launch: Launcher = launch_video,
        exists: Callable[[str], bool] = os.path.isfile,
        timeout_s: float = FIND_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`folders`: MediaForge's Series / Movies folders (Plex's files from this PC);
        `folder_library`: the folder library's titles and files, at the place of `person` (the
        PC's selected person; the first without it). `show_tmdb_id`: a TVMaze show's TMDB id
        (DiscoveryService.show_tmdb_id), asked when neither of its titles names one: the
        person's marks in the folders are joined by it. `own_folders`: Settings → Folders'
        folders of a kind (`settings_folders`), where a Plex file is looked for before
        MediaForge's. `episode_names`: a season's names (`TMDBEpisodeNames`) for the folder
        copies Plex doesn't name. `launch` / `exists`: the seams tests replace (never a real player);
        `clock`: how old a kept episode list is. `timeout_s`: how long all of one video's
        folders together may take to answer."""
        self._plex = plex
        self._folders = folders
        self._library = folder_library
        self._person = person or (lambda: FIRST_PROFILE_ID)
        self._show_tmdb_id = show_tmdb_id
        self._own_folders: OwnFolders = own_folders or (lambda _kind: ())
        self._episode_names = episode_names
        self._launch = launch
        self._exists = exists
        self._timeout_s = timeout_s
        self._clock = clock
        self._kept: dict[str, tuple[float, list[PlexVideo]]] = {}  # a show's key: (read, list)
        self._kept_copies: dict[str, tuple[float, ShowCopies]] = {}  # the same read's copies
        # Plex's copies of what the folders have too, by the folder copy's key (`locate`'s
        # fallback): an episode's video, a film's title.
        self._plex_episodes_of: dict[str, PlexVideo] = {}
        self._plex_films_of: dict[str, PlexTitle] = {}
        self._film_tmdb_ids: dict[str, int] = {}  # a Plex film's TMDB id by its key (`film`)
        self._pairs_logged: int | None = None  # the path pairs' count last logged
        # Weak path pairs (`PathPair.weak`) a file was really found through, for the rest of this run: only these (and the
        # strong ones) may name a library folder (`library_roots`, `plex_places`).
        self._proven: set[tuple[bool, tuple[str, ...], str, tuple[str, ...]]] = set()

    @property
    def available(self) -> bool:
        """There is a library to play from: Plex is connected, or the folder library is the
        library."""
        return self._plex.connected or self._folder_library() is not None

    def _folder_library(self) -> FolderPlaying | None:
        """The folder library while its folders count (switched on, with or without Plex)."""
        library = self._library
        return library if library is not None and library.on else None

    async def _plex_titles(self) -> list[PlexTitle]:
        """Plex's titles of its last check (none without a token)."""
        return await self._plex.titles() if self._plex.connected else []

    async def plex_titles(self) -> list[PlexTitle]:
        """Plex's titles of its last check (none without a token): the old-copy lookup's."""
        return await self._plex_titles()

    async def reach(self, kind: LibraryKind, server_file: str) -> Located | PlayOutcome:
        """A Plex file (as the server names it) as this PC reaches it, through the same places
        ▶ Play looks (`_locate_plex`): the `Located` file when it is there now, else the PlayOutcome
        saying why not (TIMED_OUT when a share didn't answer in time)."""
        return await self._locate_plex("", kind, PlexVideo(key="", file=server_file))

    async def library_roots(self, kind: LibraryKind) -> list[str]:
        """This PC's library folders of a kind: Settings → Folders' list, MediaForge's folder, and
        the Plex libraries' folders through the path pairs learned (worked out now, as `_locate_plex`
        does; Plex lists its show and film folders together, and a title only ever lies below its own
        kind's). A file's library folder is the longest of these it is in."""
        own = [folder for folder in self._own_folders(kind) if folder.strip()]
        forge = await self._folders()
        known = self._known(forge)
        roots = list(own)
        if forge is not None and forge.of(kind).strip():
            roots.append(forge.of(kind).strip())
        if known:
            locations = await self._locations()
            for pair in self._trusted(self._pairs(known, locations)):
                roots += [mapped for path in locations if (mapped := pair.mapped(path))]
        return list(dict.fromkeys(roots))

    async def plex_places(self, kind: LibraryKind) -> list[str]:
        """Plex's library folders of a kind as this PC reaches them (through the path pairs learned from the
        folders it knows: none without one), for the first place of "Move to …"; never a path of Plex's own."""
        known = self._known(await self._folders())
        if not known:
            return []
        try:
            theirs = await self._plex.library_folders(kind)
        except PlexUnreachable:
            return []
        except PlexError as exc:
            log.info("Play: a kind of library's folders didn't read (%s)", type(exc).__name__)
            return []
        mapped: list[str] = []
        for pair in self._trusted(self._pairs(known, await self._locations())):
            mapped += [here for path in theirs if (here := pair.mapped(path))]
        return list(dict.fromkeys(mapped))

    async def _folder_titles(self) -> list[PlexTitle]:
        """The folder library's titles of its last check (none while its folders are off)."""
        library = self._folder_library()
        return await library.titles() if library is not None else []

    async def film(self, tmdb_id: int | None, imdb_id: str | None = None) -> PlexTitle | None:
        """The film with this TMDB id (else IMDb id), from the last checks: the folders' copy
        when both have it (it plays from the folder), else Plex's."""
        if tmdb_id is None and imdb_id is None:
            return None
        folders = _film(tmdb_id, imdb_id, await self._folder_titles())
        plex = _film(tmdb_id, imdb_id, await self._plex_titles())
        if folders is not None and folders.tmdb_id is not None and plex is not None:
            self._plex_films_of[film_item(folders.tmdb_id)] = plex
        if plex is not None and plex.tmdb_id is None and tmdb_id is not None:
            self._film_tmdb_ids[plex.key] = tmdb_id  # matched by IMDb id: its marks by this one
        return folders or plex

    async def show(self, show: Show) -> ShowTitles | None:
        """A TVMaze show's titles in Plex and in the folders (`_matched_show` in each); None
        when neither has it."""
        plex = _matched_show(show, [one for one in await self._plex_titles() if one.kind == "show"])
        folders = _matched_show(
            show, [one for one in await self._folder_titles() if one.kind == "show"]
        )
        if plex is None and folders is None:
            return None
        tmdb_id: int | None = None
        if self._show_tmdb_id is not None and all(
            one is None or one.tmdb_id is None for one in (plex, folders)
        ):
            tmdb_id = await self._show_tmdb_id(show)
        return ShowTitles(plex=plex, folders=folders, tmdb_id=tmdb_id)

    def kept_episodes(
        self, titles: ShowTitles | PlexTitle, *, profile_id: int | None = None
    ) -> list[PlexVideo] | None:
        """The show's episodes as `episodes` last read them, if that was less than
        EPISODES_TTL_S ago (the picker shows them at once while it reads them again); else
        None. `profile_id`: whose (a device's person; without it the selected person)."""
        kept = self._kept.get(self._kept_key(_titles_of(titles), profile_id))
        if kept is None or self._clock() - kept[0] >= EPISODES_TTL_S:
            return None
        return list(kept[1])

    def kept_copies(
        self, titles: ShowTitles | PlexTitle, *, profile_id: int | None = None
    ) -> ShowCopies | None:
        """Both places' copies of each episode as `episodes` last read them for the person (the
        TV's seen marks, app/services/phone/play_keys.py), if that was less than EPISODES_TTL_S ago;
        else None. Reads nothing."""
        kept = self._kept_copies.get(self._kept_key(_titles_of(titles), profile_id))
        if kept is None or self._clock() - kept[0] >= EPISODES_TTL_S:
            return None
        return kept[1]

    async def episodes(
        self, titles: ShowTitles | PlexTitle, *, profile_id: int | None = None
    ) -> list[PlexVideo]:
        """A show's episodes with their files (the picker), in order, from Plex and the folders
        together (`merged_episodes`: one per episode, the folder copy where both have it).
        Kept for `kept_episodes`. A lone title (`ShowTitles.of`) is its own source's. Raises
        PlexError when Plex doesn't answer and the folders have none of the show; with some,
        those are given (not kept: the whole list is read again next time). The folders' places
        and marks are `profile_id`'s (a device's person; without it the selected person)."""
        person = profile_id if profile_id is not None else self._person()
        both = _titles_of(titles)
        library = self._folder_library()
        folder_videos: list[PlexVideo] = []
        if both.folders is not None and library is not None:
            folder_videos = await library.show_videos(both.folders, profile_id=person)
        plex_videos: list[PlexVideo] = []
        if both.plex is not None:
            try:
                plex_videos = await self._plex_episodes(both.plex)
            except PlexError as exc:
                if not folder_videos:
                    raise
                kept = self.kept_episodes(both, profile_id=person)
                if kept is None:
                    self._kept_copies[self._kept_key(both, person)] = (
                        self._clock(), _copies_of([], folder_videos, folder_videos, complete=False)
                    )
                log.info(
                    "Play: Plex's episodes didn't read (%s): %s", type(exc).__name__,
                    "the list read a moment ago" if kept else "the folders' only",
                )
                return kept or folder_videos
        marked = await self._marked_episodes(both.main.tmdb_id, person) if plex_videos else set()
        videos = await self._named(both, merged_episodes(plex_videos, folder_videos, marked))
        self._plex_episodes_of.update(plex_copies(plex_videos, folder_videos))
        if plex_videos and folder_videos:
            log.info(
                "Play: a show's episodes from Plex (%d) and the folders (%d)",
                len(plex_videos), len(folder_videos),
            )
        self._kept[self._kept_key(both, person)] = (self._clock(), list(videos))
        self._kept_copies[self._kept_key(both, person)] = (
            self._clock(), _copies_of(plex_videos, folder_videos, videos, complete=True)
        )
        return videos

    async def _named(self, titles: ShowTitles, videos: list[PlexVideo]) -> list[PlexVideo]:
        """The episodes without a name (folder copies Plex doesn't have) named from TMDB, one
        request per season (kept for the run); without an answer they stay as they are."""
        names_of = self._episode_names
        tv_id = (titles.folders.tmdb_id if titles.folders is not None else None) or (
            titles.main.tmdb_id
        )
        if names_of is None or tv_id is None:
            return videos
        seasons = sorted({
            video.season
            for video in videos
            if not video.title and video.season is not None and video.episode is not None
        })
        if not seasons:
            return videos
        found = await asyncio.gather(*(names_of(tv_id, season) for season in seasons))
        names = dict(zip(seasons, found, strict=True))
        named = []
        for video in videos:
            if not video.title and video.season is not None and video.episode is not None:
                name = names.get(video.season, {}).get(video.episode, "")
                if name:
                    video = video.model_copy(update={"title": name})
            named.append(video)
        return named

    def _kept_key(self, titles: ShowTitles, profile_id: int | None = None) -> str:
        """A kept list is the person's own (their places and marks are in it)."""
        person = profile_id if profile_id is not None else self._person()
        return f"{titles.key} {person}"

    async def _watched_items(self, profile_id: int | None = None) -> set[str]:
        """The item keys the person watched from the folders (whether the folders are on now or
        not: the mark is the person's own)."""
        library = self._library
        person = profile_id if profile_id is not None else self._person()
        return await library.watched_items(profile_id=person) if library else set()

    async def _marked_episodes(
        self, tmdb_id: int | None, profile_id: int | None = None
    ) -> set[tuple[int, int]]:
        """The (season, episode)s of the show with this TMDB id the person watched from the
        folders."""
        if tmdb_id is None:
            return set()
        marked: set[tuple[int, int]] = set()
        for item in await self._watched_items(profile_id):
            parsed = parse_item(item)
            if parsed is not None and parsed[0] == "episode" and parsed[1] == tmdb_id:
                season, number = parsed[2], parsed[3]
                if season is not None and number is not None:
                    marked.add((season, number))
        return marked

    async def _plex_episodes(self, title: PlexTitle) -> list[PlexVideo]:
        """A Plex show's episodes with their files, in order: those of every title Plex keeps
        the show as (`same_show`; it splits one when some files got matched apart), an episode
        in two of them once: the copy of the title with the most. Raises PlexError."""
        titles = [title] + [
            other
            for other in await self._plex.titles()
            if other.kind == "show" and other.key != title.key and same_show(other, title)
        ]
        titles.sort(key=lambda one: one.episodes or 0, reverse=True)
        videos: list[PlexVideo] = []
        seen: set[tuple[int, int]] = set()
        for one in titles:
            for video in await self._plex.show_videos(one):
                spot = (video.season, video.episode)
                if spot[0] is not None and spot[1] is not None:
                    if (spot[0], spot[1]) in seen:
                        continue
                    seen.add((spot[0], spot[1]))
                videos.append(video)
        if len(titles) > 1:
            log.info("Play: a show kept as %d titles in Plex", len(titles))
            videos.sort(key=episode_order)
        return videos

    async def film_video(self, title: PlexTitle) -> PlexVideo | PlayOutcome:
        """A film's video as Plex has it now (its file, where it was left, its length); the
        PlayOutcome saying why not when Plex can't say. A folder library film's: its best copy
        at the person's place."""
        if from_folders(title):
            library = self._folder_library()
            found = (
                await library.film_video(title, profile_id=self._person())
                if library is not None
                else None
            )
            if found is not None:
                return found
            plex = self._plex_films_of.get(film_item(title.tmdb_id or 0))
            if plex is not None and self._plex.connected:
                log.info("Play: no file for a folder film: Plex's copy")
                return await self.film_video(plex)
            log.info("Play: no file for folder film %s", logged_key(title.key))
            return PlayOutcome(title.title, "movie", problem=PlayProblem.NOT_FOUND, folders=True)
        if not self._plex.connected:
            return PlayOutcome(title.title, "movie", problem=PlayProblem.NOT_CONNECTED)
        try:
            video = await self._plex.film_video(title.key)
        except PlexError as exc:
            log.info("Play: film %s didn't read (%s)", logged_key(title.key), type(exc).__name__)
            return PlayOutcome(title.title, "movie", problem=PlayProblem.PLEX_AWAY)
        if video is None:
            log.info("Play: Plex names no file for film %s", logged_key(title.key))
            return PlayOutcome(title.title, "movie", problem=PlayProblem.NO_FILE)
        film_tmdb_id = title.tmdb_id or self._film_tmdb_ids.get(title.key)
        if not video.watched and film_tmdb_id is not None:
            if film_item(film_tmdb_id) in await self._watched_items():  # watched from the folders
                video = video.model_copy(update={"watched": True})
        return video

    async def play_film(self, title: PlexTitle) -> PlayOutcome:
        """Play a film: Plex says its file (`film_video`), then as `play`."""
        video = await self.film_video(title)
        if isinstance(video, PlayOutcome):
            return video
        return await self.play(title, video)

    async def play(self, title: PlexTitle, video: PlexVideo) -> PlayOutcome:
        """Find `video`'s file from this PC in the title's library folder and open it."""
        found = await self.locate(title, video)
        if isinstance(found, PlayOutcome):
            return found
        return await self.launch(found)

    async def locate(self, title: PlexTitle, video: PlexVideo) -> Located | PlayOutcome:
        """Where `video`'s file is from this PC, in the title's library folder; the PlayOutcome
        saying why not when it can't be found. A folder video not there from this PC (moved into
        Plex's folder by hand, a sleeping NAS) is Plex's copy when Plex has one (`Located.video`:
        it plays as Plex's), else the folders' "can't find it"."""
        kind = title.kind
        name = title.title if kind == "movie" else episode_name(title.title, video)
        if not is_folder_video(video):  # per video: a show's window plays from both places
            return await self._locate_plex(name, kind, video)
        found = await self._locate_copy(name, kind, video)
        if isinstance(found, Located) or not self._plex.connected:
            return found
        plex = await self._plex_copy(video)
        if plex is None:
            return found
        log.info("Play: a %s not in the folders: Plex's copy", kind)
        other = await self._locate_plex(name, kind, plex)
        if isinstance(other, PlayOutcome):
            return found
        return Located(other.name, other.kind, other.path, video=plex)

    async def _plex_copy(self, video: PlexVideo) -> PlexVideo | None:
        """Plex's copy of a folder video (an episode from the last `episodes`, a film from the
        last `film`), None when Plex has none or doesn't say."""
        copy = self._plex_episodes_of.get(video.key)
        if copy is not None:
            return copy
        film = self._plex_films_of.get(video.key)
        if film is None:
            return None
        try:
            return await self._plex.film_video(film.key)
        except PlexError as exc:
            log.info("Play: Plex's copy of a film didn't read (%s)", type(exc).__name__)
            return None

    async def _locate_plex(
        self, name: str, kind: LibraryKind, video: PlexVideo
    ) -> Located | PlayOutcome:
        """A Plex video's file from this PC: Plex's own file name when it is a Windows path
        (Plex on this PC), then the file through each path pair learned (`path_pairs`: the
        folders this PC knows, of both kinds, against the libraries' folders), then each of the
        user's own folders of the kind (Settings → Folders), then MediaForge's Series / Movies
        folder; all looked at together within the time limit (`_first_found`)."""
        if not self._plex.connected:
            return PlayOutcome(name, kind, problem=PlayProblem.NOT_CONNECTED)
        own = [folder for folder in self._own_folders(kind) if folder.strip()]
        forge = await self._folders()
        forge_folder = forge.of(kind).strip() if forge is not None else ""
        folders = list(own)
        if forge_folder and forge_folder.casefold() not in {one.casefold() for one in own}:
            folders.append(forge_folder)
        known = self._known(forge)
        groups: list[tuple[str, list[str]]] = []
        by_group: list[PathPair | None] = []  # the pair a group of places came from
        if own_file(video.file):
            groups.append(("Plex's own path", [video.file]))
            by_group.append(None)
        pairs: list[PathPair] = []
        if folders or known:
            locations = await self._locations()
            pairs = self._pairs(known, locations)
            mapped: dict[str, PathPair] = {}
            for pair in sorted(pairs, key=lambda one: one.weak):  # a strong pair gets the credit of a path both reach
                if (path := pair.mapped(video.file)) is not None:
                    mapped.setdefault(path, pair)
            groups += [("a path pair", [path]) for path in mapped]
            by_group += list(mapped.values())
            for folder in folders:
                groups.append(("a folder", local_candidates(video.file, locations, folder)))
                by_group.append(None)
        kept = [(where, places, pair) for (where, places), pair in zip(groups, by_group, strict=True) if places]
        groups = [(where, places) for where, places, _pair in kept]
        found, timed_out = await self._first_found([places for _where, places in groups])
        if found is not None:
            group, index = found
            proof = kept[group][2]
            if proof is not None and proof.weak and proof.key not in self._proven:
                self._proven.add(proof.key)
                log.info("Play: a path pair resting on a name alone was proved by a file that is there")
            log.info(
                "Play: %s %s found (look %d of %d: %s, place %d)",
                kind, logged_key(video.key), group + 1, len(groups), groups[group][0], index + 1,
            )
            return Located(name, kind, groups[group][1][index])
        log.info(
            "Play: %s %s not found from this PC (%d folder(s), %d of %d path pair(s) fit, "
            "%d places tried%s)",
            kind, logged_key(video.key), len(folders),
            sum(1 for where, _places in groups if where == "a path pair"), len(pairs),
            sum(len(places) for _where, places in groups),
            ", one didn't answer in time" if timed_out else "",
        )
        if timed_out:
            return PlayOutcome(name, kind, problem=PlayProblem.TIMED_OUT)
        if not own and forge is None:
            return PlayOutcome(name, kind, problem=PlayProblem.FORGE_OFF)
        if not own and not forge_folder:
            return PlayOutcome(name, kind, problem=PlayProblem.NO_FOLDER)
        return PlayOutcome(name, kind, problem=PlayProblem.NOT_FOUND)

    def _known(self, forge: LibraryFolders | None) -> list[str]:
        """The folders this PC knows that teach the path pairs: the person's own lists, MediaForge's Series / Movies
        folders and the folders its rules send to."""
        taught = forge.taught() if forge is not None else []
        return [folder for folder in (*self._own_folders("show"), *self._own_folders("movie"), *taught) if folder.strip()]

    def _trusted(self, pairs: Sequence[PathPair]) -> list[PathPair]:
        """The pairs a library folder may be named by: the strong ones, and the weak ones a file was found through."""
        return [pair for pair in pairs if not pair.weak or pair.key in self._proven]

    def _pairs(self, known: Sequence[str], locations: Sequence[str]) -> list[PathPair]:
        """`path_pairs` of these folders and library folders, the parent folders' weak pairs too (worked out at each
        lookup: cheap, and never stale after a change of folders or a Plex check); their count logged when it
        changes."""
        pairs = path_pairs(known, locations, parents=True) if known and locations else []
        if len(pairs) != self._pairs_logged:
            self._pairs_logged = len(pairs)
            log.info(
                "Play: learned %d path pair(s) from %d folder(s) and %d library folder(s)",
                len(pairs), len(known), len(locations),
            )
        return pairs

    async def _locations(self) -> list[str]:
        """The Plex libraries' folders as the server sees them; none when they don't read (the
        file's last names may still find it)."""
        try:
            return [path for _key, path in await self._plex.locations()]
        except PlexUnreachable:
            return []
        except PlexError as exc:
            log.info("Play: the libraries' folders didn't read (%s)", type(exc).__name__)
            return []

    async def _first_found(
        self, groups: Sequence[Sequence[str]]
    ) -> tuple[tuple[int, int] | None, bool]:
        """The first group (a folder's places, in order) holding a file that is there, and
        that one's index in it; and whether a group didn't answer in time. Each group is looked
        at in its own thread, all at once (a share asleep holds only its own), within
        `timeout_s` for them all: a group wins once every group before it has answered without
        one; at the time limit, the first that found one of those that answered."""
        groups = [group for group in groups if group]
        if not groups:
            return None, False
        loop = asyncio.get_running_loop()
        looks = [
            asyncio.ensure_future(asyncio.to_thread(_first_existing, list(group), self._exists))
            for group in groups
        ]
        deadline = loop.time() + self._timeout_s
        try:
            while True:
                for number, look in enumerate(looks):
                    if not look.done():
                        break  # an earlier folder may still have it
                    index = _hit(look)
                    if index is not None:
                        return (number, index), False
                else:
                    return None, False  # every folder answered: none has it
                left = deadline - loop.time()
                if left <= 0:
                    break
                pending = [look for look in looks if not look.done()]
                await asyncio.wait(pending, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            for number, look in enumerate(looks):
                index = _hit(look)
                if index is not None:
                    return (number, index), True
            return None, True
        finally:
            for look in looks:
                look.cancel()  # a thread still looking runs on; its answer is dropped

    async def _locate_copy(
        self, name: str, kind: LibraryKind, video: PlexVideo
    ) -> Located | PlayOutcome:
        """A folder library video's file: the best of its copies still there from this PC (the
        paths as they are), each looked at in its own thread within the time limit
        (`_first_found`); none there while one didn't answer is TIMED_OUT."""
        library = self._folder_library()
        paths = await library.copies(video) if library is not None else []
        found, timed_out = await self._first_found([[path] for path in paths])
        index = found[0] if found is not None else None
        if index is None:
            log.info(
                "Play: %s %s not found in the folders (%d copies tried%s)",
                kind, logged_key(video.key), len(paths),
                ", one didn't answer in time" if timed_out else "",
            )
            problem = PlayProblem.TIMED_OUT if timed_out else PlayProblem.NOT_FOUND
            return PlayOutcome(name, kind, problem=problem, folders=True)
        log.info(
            "Play: %s %s found in the folders (copy %d)", kind, logged_key(video.key), index + 1
        )
        return Located(name, kind, paths[index])

    async def launch(self, located: Located) -> PlayOutcome:
        """Open a located file in VLC or Windows' own player (3.14.1's ▶ Play)."""
        try:
            player = await self._launch(located.path)
        except OSError as exc:
            log.warning("Play: the player didn't start (%s)", type(exc).__name__)
            return PlayOutcome(located.name, located.kind, problem=PlayProblem.NO_PLAYER)
        log.info("Play: the %s opened (%s)", located.kind, player)
        return PlayOutcome(located.name, located.kind, player=player)
