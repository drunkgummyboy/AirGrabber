"""When Beam can't run, the video still opens (a friend pressed ▶ Play and "nothing opened", 2026-12-22).

The PC window already falls back to VLC / Windows' own player when its player can't start
(`PlaybackService.launch`); the standalone host had no such way and ended in a status line the desktop app shows
for a moment. `open_elsewhere` is that way for the host, stdlib only (the host imports no `app.services`):

- only a file the server named that is there from this PC: an absolute Windows path (a drive or a share) with a
  video suffix, never a link, never anything else (a server's answer must not be able to start a program);
- VLC (`vlc_lookup.VLC_PLACES`, else the PATH) when it is installed, else Windows' own player for the file type
  (`os.startfile`), the same order as the window's;
- blocking: the host runs it through `asyncio.to_thread`. Raises OSError (`errno.EINVAL` for a path it won't open).

It says which one it used ("vlc" / "windows"), never the path.
"""

from __future__ import annotations

import errno
import ntpath
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import PureWindowsPath
from typing import Literal

from app.local_files import VIDEO_SUFFIXES
from app.vlc_lookup import VLC_PLACES

Opened = Literal["vlc", "windows"]


def _start_process(args: Sequence[str]) -> None:
    """Start a program and never wait for it (it outlives the host). The one real start."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(  # noqa: S603
        list(args),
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


def openable(path: str) -> bool:
    """A path this host may open elsewhere: absolute on a drive or a share, ending in a video suffix."""
    if not path or not path.isprintable():
        return False
    windows = PureWindowsPath(path)
    return bool(windows.drive) and windows.is_absolute() and ntpath.splitext(path)[1].casefold() in VIDEO_SUFFIXES


def find_vlc(
    environ: Mapping[str, str] = os.environ,
    *,
    is_file: Callable[[str], bool] = os.path.isfile,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """VLC's vlc.exe: in Program Files, Program Files (x86), else on the PATH; None when it isn't installed."""
    for variable, below in VLC_PLACES:
        root = environ.get(variable)
        if root:
            path = str(PureWindowsPath(root, below))
            if is_file(path):
                return path
    return which("vlc")


def open_in_vlc(
    path: str,
    *,
    environ: Mapping[str, str] = os.environ,
    is_file: Callable[[str], bool] = os.path.isfile,
    which: Callable[[str], str | None] = shutil.which,
    start: Callable[[Sequence[str]], None] | None = None,
    windows: bool | None = None,
) -> None:
    """Open `path` in VLC and nowhere else (Settings' Play in = VLC). Blocking. Raises OSError: not Windows, not a video
    file of this PC, or no VLC."""
    if not (sys.platform == "win32" if windows is None else windows):
        raise OSError(errno.ENOSYS, "Only Windows opens a video this way")
    if not openable(path):
        raise OSError(errno.EINVAL, "Not a video file to open")
    vlc = find_vlc(environ, is_file=is_file, which=which)
    if vlc is None:
        raise OSError(errno.ENOENT, "No VLC")
    (start or _start_process)([vlc, path])


def open_elsewhere(
    path: str,
    *,
    environ: Mapping[str, str] = os.environ,
    is_file: Callable[[str], bool] = os.path.isfile,
    which: Callable[[str], str | None] = shutil.which,
    start: Callable[[Sequence[str]], None] | None = None,
    startfile: Callable[[str], None] | None = None,
    windows: bool | None = None,
) -> Opened:
    """Open `path` in VLC when it is installed, else in Windows' own player. Blocking. Raises OSError."""
    if not (sys.platform == "win32" if windows is None else windows):
        raise OSError(errno.ENOSYS, "Only Windows opens a video this way")
    if not openable(path):
        raise OSError(errno.EINVAL, "Not a video file to open")
    vlc = find_vlc(environ, is_file=is_file, which=which)
    if vlc is not None:
        (start or _start_process)([vlc, path])
        return "vlc"
    (startfile or _open_with_windows)(path)
    return "windows"
