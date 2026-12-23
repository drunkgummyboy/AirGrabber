"""What Windows knows about the user that AirGrabber's defaults follow (stdlib only): their
Downloads folder (`downloads_folder`: where Windows has it, which may be moved to another drive
or a OneDrive folder, not always %USERPROFILE%\\Downloads) and its Pictures folder (`pictures_folder`: Beam's
screenshots). TMDB's region stays "US" for
everyone (the owner, 2026-11-21).

It asks Windows through ctypes in a small function of its own (`_known_downloads`), which tests
replace (tests/__init__.py); off Windows, or when Windows won't say, it falls back. Nothing here
is logged (a path is the user's)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

# FOLDERID_Downloads: {374DE290-123F-4565-9164-39C4925E467B}
_DOWNLOADS_ID = (0x374DE290, 0x123F, 0x4565, (0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
# FOLDERID_Pictures: {33E28130-4E1E-4676-835A-98395C3BC3BB}
_PICTURES_ID = (0x33E28130, 0x4E1E, 0x4676, (0x83, 0x5A, 0x98, 0x39, 0x5C, 0x3B, 0xC3, 0xBB))


# FOLDERID_Desktop: {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
_DESKTOP_ID = (0xB4BFCC3A, 0xDB2C, 0x424C, (0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41))


def downloads_folder(known: Callable[[], str | None] | None = None) -> Path:
    """The user's Downloads folder as Windows has it (SHGetKnownFolderPath, `known` in tests);
    %USERPROFILE%\\Downloads when Windows won't say or off Windows."""
    try:
        found = (known or _known_downloads)()
    except OSError:
        found = None
    return Path(found) if found else Path.home() / "Downloads"


def pictures_folder(known: Callable[[], str | None] | None = None) -> Path:
    """The user's Pictures folder as Windows has it (`known` in tests); %USERPROFILE%\\Pictures when
    Windows won't say or off Windows."""
    try:
        found = (known or _known_pictures)()
    except OSError:
        found = None
    return Path(found) if found else Path.home() / "Pictures"


def desktop_folder(known: Callable[[], str | None] | None = None) -> Path:
    """The user's Desktop folder as Windows has it (it may sit in OneDrive; `known` in tests);
    %USERPROFILE%\\Desktop when Windows won't say or off Windows."""
    try:
        found = (known or _known_desktop)()
    except OSError:
        found = None
    return Path(found) if found else Path.home() / "Desktop"


def _known_desktop() -> str | None:
    return _known_folder(_DESKTOP_ID)


def _known_downloads() -> str | None:
    return _known_folder(_DOWNLOADS_ID)


def _known_pictures() -> str | None:
    return _known_folder(_PICTURES_ID)


def _known_folder(folder_id: tuple[int, int, int, tuple[int, ...]]) -> str | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Guid(ctypes.Structure):
        _fields_ = [
            ("data1", wintypes.DWORD),
            ("data2", wintypes.WORD),
            ("data3", wintypes.WORD),
            ("data4", ctypes.c_ubyte * 8),
        ]

    first, second, third, rest = folder_id
    guid = Guid(first, second, third, (ctypes.c_ubyte * 8)(*rest))
    path = ctypes.c_void_p()
    try:
        # This call's own handles: ctypes.windll's functions are shared by the whole program, so
        # argtypes set elsewhere (or by a second lookup on another thread) broke the call.
        shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(Guid),
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetKnownFolderPath.restype = wintypes.LONG  # an HRESULT, without the raise
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        result = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path))
    except (AttributeError, OSError):
        return None
    try:
        return ctypes.wstring_at(path.value) if result == 0 and path.value else None
    finally:
        if path.value:
            ole32.CoTaskMemFree(path)
