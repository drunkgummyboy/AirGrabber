"""An upgraded film or episode takes the place of its old copy, also when that one is in another
folder (owner 2026-12-25, "Replace if I chose it").

A watched download whose film or episode is in the library already (under another name, or in
another folder than the one it goes to) is held as "You already have this film" (`auto.py`). When
the person picked that download themselves and its picture is better, the old copy moves to the
Duplicates folder by itself, in one journaled run (Undo puts both back; nothing is deleted); in
every other case MediaForge asks, as for a taken name.

What knows where the old copies are is AirGrabber's (the Server's `app/services`, `ElsewhereLike`,
handed to the renamer by `AutoRenamer.use_elsewhere`): this module only defines the seam and
decides, by names and the disk, never by anything it is not told. It logs nothing itself.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol

from app.forge.core import fsops
from app.forge.core.duplicates import DELETED, QUARANTINE, _EPISODE, _NOT_A_COPY
from app.forge.core.library import inside
from app.forge.core.parser import VIDEO_EXTENSIONS
from app.forge.models.media import MediaKind

LOOKUP_TIMEOUT_S = 8.0  # the lookup may take this long; past it nothing is known
PICTURE_TIMEOUT_S = 20.0  # reading a file's own picture (ffprobe) may take this long; past it: unknown


class OldCopy(NamedTuple):
    path: Path  # the old video, as this PC reaches it
    library: Path  # the library folder it is in (an ancestor of `path`)
    quality: str | None = None  # what Plex / the folder library says ("1080", "4k", "sd", "720p")


class OldCopies(NamedTuple):
    files: tuple[OldCopy, ...] = ()
    by_hand: bool = False  # the person picked this new download themselves


class PictureLike(Protocol):
    """Reads a video file's own picture height (the video tools' ffprobe; `FileCheck`)."""

    async def picture_height(self, video: Path) -> int | None: ...


class ElsewhereLike(Protocol):
    """AirGrabber's lookup of where else a title is in the library (app/services, the Server's)."""

    async def copies(
        self,
        download: Path,
        kind: MediaKind,
        tmdb_id: int,
        season: int | None,
        episodes: tuple[int, ...],
    ) -> OldCopies | None: ...


def _key(path: Path) -> str:
    return os.path.normcase(str(path))


# --- what a name says --------------------------------------------------------------------------

_SIZE = re.compile(r"(?<![a-z0-9])(\d{3,4})[pi](?![a-z0-9])", re.IGNORECASE)
_UHD = re.compile(r"(?<![a-z0-9])(4k|uhd)(?![a-z0-9])", re.IGNORECASE)
_SD = re.compile(r"(?<![a-z])(dvd(?:rip|scr|r)?|sdtv|vhsrip|xvid|divx|sd)(?![a-z])", re.IGNORECASE)
_BARE = re.compile(r"\s*(480|576|720|1080|1440|2160|4320)\s*", re.IGNORECASE)  # a quality's own word
_EDITIONS = (
    ("directors cut", re.compile(r"(?<![a-z])director'?s?[ ._-]*cut(?![a-z])", re.IGNORECASE)),
    ("extended", re.compile(r"(?<![a-z])extended(?![a-z])", re.IGNORECASE)),
    ("unrated", re.compile(r"(?<![a-z])unrated(?![a-z])", re.IGNORECASE)),
    ("theatrical", re.compile(r"(?<![a-z])theatrical(?![a-z])", re.IGNORECASE)),
    ("final cut", re.compile(r"(?<![a-z])final[ ._-]*cut(?![a-z])", re.IGNORECASE)),
    ("special edition", re.compile(r"(?<![a-z])special[ ._-]*edition(?![a-z])", re.IGNORECASE)),
    ("ultimate", re.compile(r"(?<![a-z])ultimate(?![a-z])", re.IGNORECASE)),
    ("imax", re.compile(r"(?<![a-z])imax(?![a-z])", re.IGNORECASE)),
    ("3d", re.compile(r"(?<![a-z0-9])3d(?![a-z0-9])", re.IGNORECASE)),
)


def height_of(text: str | None) -> int | None:
    """The picture's height a name or quality says: 2160 for "2160p" / "4K" / "UHD", 480 for a
    DVD rip; None when it says none (a BluRay without a size, a codec, nothing)."""
    if not text:
        return None
    bare = _BARE.fullmatch(text)
    if bare is not None:
        return int(bare.group(1))
    sized = _SIZE.search(text)
    if sized is not None:
        return int(sized.group(1))
    if _UHD.search(text):
        return 2160
    if _SD.search(text):
        return 480
    return None


def edition_of(text: str | None) -> frozenset[str]:
    """The editions a name carries ("directors cut", "extended", "3d" …); none for a plain one."""
    if not text:
        return frozenset()
    return frozenset(name for name, pattern in _EDITIONS if pattern.search(text))


def episode_count(name: str) -> int | None:
    """How many episodes a file name holds ("S01E02" 1, "S01E02-E03" 2); None when it names none."""
    match = _EPISODE.search(name)
    if match is None:
        return None
    first = int(match.group(2))
    last = int(match.group(3)) if match.group(3) else first
    return max(1, last - first + 1)


# --- which old copies count --------------------------------------------------------------------


def usable(
    copies: Iterable[OldCopy],
    *,
    download: Path,
    watched: Sequence[Path],
    exists: Callable[[Path], bool],
) -> tuple[OldCopy, ...]:
    """The old copies that can be replaced: never the download itself, a file in a watched
    folder or one already in a Duplicates or Deleted folder; each once; only what is still there."""
    found: dict[str, OldCopy] = {}
    for copy in copies:
        key = _key(copy.path)
        if key in found or key == _key(download):
            continue
        if any(inside(copy.path, folder) for folder in watched):
            continue
        if any(part.casefold() in (QUARANTINE.casefold(), DELETED.casefold()) for part in copy.path.parts):
            continue
        if not exists(copy.path):
            continue
        found[key] = copy
    return tuple(found.values())


# --- replace by itself, or ask -----------------------------------------------------------------


def ask_reason(
    *,
    new_name: str,
    new_quality: str | None,
    new_episodes: int | None,
    old: Sequence[OldCopy],
    by_hand: bool,
    busy: Callable[[Path], bool],
    new_height: int | None = None,
    old_height: int | None = None,
) -> str | None:
    """None when the download may take its old copy's place by itself; else why MediaForge asks
    (a kind word, for the log): not_by_hand, no_copy, several, edition, episodes, quality, in_use.
    `new_name`: the download's file name with its folder's; `new_quality`: what its name said
    when parsed; `new_episodes`: how many episodes it holds (None for a film). A picture's height
    is what the lookup said (`OldCopy.quality`), else the name's; `new_height` / `old_height`, the
    file's own picture as read, stand in only when both of those say nothing."""
    if not by_hand:
        return "not_by_hand"
    if not old:
        return "no_copy"
    if len(old) > 1:
        return "several"
    copy = old[0]
    old_text = f"{copy.path.parent.name} {copy.path.name}"
    if edition_of(old_text) != edition_of(new_name):
        return "edition"
    if new_episodes is not None:
        held = episode_count(copy.path.name)
        if held is None or held > new_episodes:
            return "episodes"
    now, then = new_height_of(new_quality, new_name, new_height), old_height_of(copy, old_height)
    if now is None or then is None or now <= then:
        return "quality"
    if busy(copy.path):
        return "in_use"
    return None


def new_height_of(quality: str | None, name: str, read: int | None = None) -> int | None:
    """The download's picture height: its parsed quality, then its name, then the file as read."""
    return height_of(quality) or height_of(name) or read


def old_height_of(copy: OldCopy, read: int | None = None) -> int | None:
    """The old copy's picture height: what the lookup said, then its name, then the file as read."""
    return height_of(copy.quality) or height_of(copy.path.name) or read


def file_in_use(path: Path) -> bool:
    """Whether another program has the file open (Windows: it can't be opened exclusively).
    Elsewhere nothing can be told, and a move that can't go says so by itself."""
    if sys.platform != "win32":
        return False
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    invalid = ctypes.c_void_p(-1).value
    handle = kernel.CreateFileW(fsops.long_path(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == invalid or handle is None:
        return ctypes.get_last_error() in (5, 32, 33)  # denied, sharing / lock violation
    kernel.CloseHandle(handle)
    return False


# --- what goes along with the old video --------------------------------------------------------

_SUBTITLES = frozenset({".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup", ".smi"})
_PICTURES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tbn"})
_ARTWORK = frozenset(
    {"poster", "folder", "cover", "fanart", "backdrop", "banner", "clearlogo", "landscape", "thumb", "logo"}
)
_STEM_ENDS = " .-_[("


def _is_video(name: str) -> bool:
    return Path(name).suffix.lower() in VIDEO_EXTENSIONS


def companions(old: Path, names: Collection[str]) -> list[str]:
    """The files beside `old` that clearly belong to it, by name (`names`: the folder's files): the
    ones named from its own name (its NFO, its trailer, its pictures) and, when the folder holds no
    other video, the folder's pictures, NFO files and trailer. Never another copy of the video, and
    never its subtitles (the move aside takes those)."""
    stem = old.stem.casefold()
    alone = not any(
        _is_video(name) and name != old.name and not _NOT_A_COPY.search(Path(name).stem)
        for name in names
    )
    found: list[str] = []
    for name in names:
        suffix = Path(name).suffix.lower()
        if name == old.name or suffix in _SUBTITLES:
            continue
        own = name.casefold().startswith(stem) and name[len(stem) : len(stem) + 1] in _STEM_ENDS
        video = _is_video(name)
        if own:
            if not video or _NOT_A_COPY.search(Path(name).stem):
                found.append(name)
        elif alone and (
            (suffix in _PICTURES and Path(name).stem.casefold() in _ARTWORK)
            or suffix == ".nfo"
            or (video and _NOT_A_COPY.search(Path(name).stem))
        ):
            found.append(name)
    return found


def tidy_dirs(old: Path, library: Path) -> list[Path]:
    """The folders below `library` that held `old`, deepest first: they are removed once empty
    (never the library folder itself)."""
    if not inside(old, library) or _key(old) == _key(library):
        return []
    folders: list[Path] = []
    folder = old.parent
    while _key(folder) != _key(library) and inside(folder, library):
        folders.append(folder)
        folder = folder.parent
    return folders


def _library_name(library: Path) -> str:
    if library.name:
        return library.name
    share = library.drive.replace("\\", "/").rstrip("/:")
    return share.rsplit("/", 1)[-1] or str(library)


def where_text(copy: OldCopy) -> str:
    """Where an old copy is, by shown names only: the library folder and the folder it is in
    below it, the film's or show's own folder left out ("Movies › Low quality")."""
    try:
        folders = copy.path.parent.relative_to(copy.library).parts
    except ValueError:
        folders = ()
    return " › ".join((_library_name(copy.library), *folders[:-1]))
