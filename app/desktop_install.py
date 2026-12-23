"""The desktop app's folder in an install (docs/docker/2026-11-30-one-pc-install-design.md, stage 5).

```
<install>\\desktop\\              AirGrabber.exe, its app\\ and runtime\\, version.txt (written by AirGrabber)
<install>\\.update-desktop\\new\\  a fetched version waiting; `ready` (its version) written last
<install>\\.previous-desktop\\desktop\\   the version before, one back
<install>\\.skipped-desktop       a version that never got going (never swapped in again)
<data>\\desktop-restart           the app's Restart for an update: {"window": true|false}
<data>\\desktop-starts            the app's own start count: {"version", "count"}
<install>\\.use-window            there: the old window was chosen (the way back,
                                 docs/companion/2026-12-11-way-back-contract.md)
```

The desktop app holds the mutex `Local\\AirGrabberDesktop-<id>` while it runs, `<id>` as the standalone
player's (app/player_host/running.py): the first 16 hex digits of the SHA-256 of the install folder
(`ntpath.normcase(ntpath.abspath(…))`, UTF-8). Its files are only ever swapped while that mutex is free.
A development copy (a folder with tests/) is never touched.

The app is opened only where it can work, and never leaves a PC with nothing:

- not on the Microsoft Store's Python (`present` is False there: no this-pc.json, so it couldn't connect);
- after a go-back to a version that names no app, `set_aside` renames its exe, which is all that version
  looks for; the next update puts a new app in place as usual;
- an app that can't be started, ends with an error before reaching AirGrabber, or failed two starts with no
  earlier app to put back: `fall_back_to_window` writes `.use-window` with "failed <version>"; the next
  app put in place takes that note away (the user's own choice, an empty file, stays).

Standard library only: main.py swaps a waiting version in before the package check, so the very
first start after an update already opens the new app. Nothing here raises (OSError is logged as
its type) and logs give versions only, never a path.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import ntpath
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from app import identity
from app.config import store_python
from app.update_guard import is_development_copy, remove_tree, rename

log = logging.getLogger(__name__)

DESKTOP_DIR = "desktop"
EXE_NAME = "AirGrabber.exe"
VERSION_FILE = "version.txt"
STAGING_DIR = ".update-desktop"
PREVIOUS_DIR = ".previous-desktop"
SKIPPED_FILE = ".skipped-desktop"
READY_FILE = "ready"
NEW_DIR = "new"
RESTART_FILE = "desktop-restart"  # in the data folder
STARTS_FILE = "desktop-starts"  # in the data folder
WINDOW_FILE = ".use-window"  # in the install folder
REGISTRY_KEY = rf"Software\{identity.NAMES.folder}"  # under HKEY_CURRENT_USER
DESKTOP_APP_VALUE = "DesktopApp"
MUTEX_PREFIX = "Local\\AirGrabberDesktop-"
MAX_FAILED_STARTS = 2  # the app's starts that never reached the server's hello
_SYNCHRONIZE = 0x00100000
_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED: int = getattr(subprocess, "DETACHED_PROCESS", 0)
_DUTCH = 0x13  # LANG_DUTCH, the primary language of a Windows LANGID
_LEFT = "left"  # in STAGING_DIR while two folders change places
ASIDE_NAME = "AirGrabber.exe.set-aside"  # the exe after a go-back to a version without the app
RELEASE_FILE = Path("app") / "desktop_release.json"  # there: this version names a desktop app
START_WATCH_S = 30.0  # a start that ends with an error within this, without reaching AirGrabber, failed
_FAILED = "failed"  # `.use-window` written because the app didn't work, not chosen by the user


def folder_id(install_dir: Path) -> str:
    """The install folder's id in the mutexes' names (the player's own rule)."""
    folder = ntpath.normcase(ntpath.abspath(str(install_dir)))
    return hashlib.sha256(folder.encode("utf-8")).hexdigest()[:16]


def mutex_name(install_dir: Path) -> str:
    return MUTEX_PREFIX + folder_id(install_dir)


def is_running(install_dir: Path) -> bool:
    """Whether the desktop app from `install_dir` runs now (this user's sessions). False off Windows."""
    if sys.platform != "win32":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel32.OpenMutexW(_SYNCHRONIZE, False, mutex_name(install_dir))
    if not handle:
        return False
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return True


def exe(install_dir: Path) -> Path:
    return install_dir / DESKTOP_DIR / EXE_NAME


def present(install_dir: Path) -> bool:
    """The desktop app is in this install and can work here (main.py then opens it instead of the
    window)."""
    return not is_development_copy(install_dir) and not store_python() and exe(install_dir).is_file()


def installed_version(install_dir: Path) -> str | None:
    return _version_of(install_dir / DESKTOP_DIR) if present(install_dir) else None


def previous_version(install_dir: Path) -> str | None:
    return _version_of(install_dir / PREVIOUS_DIR / DESKTOP_DIR)


def staged_version(install_dir: Path) -> str | None:
    """The version waiting in `.update-desktop` (complete: its marker and its files agree)."""
    staging = install_dir / STAGING_DIR
    marker = _read(staging / READY_FILE)
    if marker is None:
        return None
    return marker if _version_of(staging / NEW_DIR) == marker else None


def skipped_version(install_dir: Path) -> str | None:
    return _read(install_dir / SKIPPED_FILE)


def _version_of(folder: Path) -> str | None:
    if not (folder / EXE_NAME).is_file():
        return None
    return _read(folder / VERSION_FILE)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# -- the old window or the app (the way back) ---------------------------------------------------


def window_chosen(install_dir: Path) -> bool:
    return (install_dir / WINDOW_FILE).is_file()


def opens_app(install_dir: Path) -> bool:
    """The desktop app is here and the old window wasn't chosen."""
    return present(install_dir) and not window_chosen(install_dir)


def choose_window(install_dir: Path, window: bool) -> bool:
    """The old window (`window`) or the app from the next start on. Updates and reinstalls keep
    it. False when it couldn't be saved (nothing changed then)."""
    try:
        if window:
            (install_dir / WINDOW_FILE).write_text("", encoding="utf-8")
        else:
            (install_dir / WINDOW_FILE).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("The choice of the window or the app wasn't saved (%s)", type(exc).__name__)
        return False
    log.info("Chosen from now on: %s", "the old window" if window else "the app")
    return True


def forget_app_mark(
    install_dir: Path,
    *,
    read: Callable[[str], str | None] | None = None,
    delete: Callable[[str], None] | None = None,
) -> bool:
    """Remove the registry's `DesktopApp` when it names this install's app (another install's
    stays). True when removed. Never raises."""
    try:
        value = (read or _read_value)(DESKTOP_APP_VALUE)
        mine = ntpath.normcase(ntpath.normpath(str(exe(install_dir))))
        if not value or ntpath.normcase(ntpath.normpath(value)) != mine:
            return False
        (delete or _delete_value)(DESKTOP_APP_VALUE)
    except OSError as exc:
        log.warning("The registry's %s couldn't be removed (%s)", DESKTOP_APP_VALUE, type(exc).__name__)
        return False
    log.info("The registry's %s was removed for the old window", DESKTOP_APP_VALUE)
    return True


# -- an app that doesn't work here, or that the version gone back to doesn't know -------------------


def set_aside(install_dir: Path, *, forget: Callable[[Path], object] | None = None) -> bool:
    """After a go-back: when the version now in place names no desktop app, it must open its window
    again, but it opens the app whenever the exe is there. So the exe is renamed (Windows allows that
    while it runs) and no new one is left waiting. True when that was done. Never raises."""
    try:
        if is_development_copy(install_dir) or (install_dir / RELEASE_FILE).is_file():
            return False
        remove_tree(install_dir / STAGING_DIR)  # that version's start would put it in place
        target = exe(install_dir)
        if not target.is_file():
            return False
        aside = target.with_name(ASIDE_NAME)
        with contextlib.suppress(OSError):
            aside.unlink(missing_ok=True)
        rename(target, aside)
        (forget or forget_app_mark)(install_dir)
    except OSError as exc:
        log.warning("The desktop app couldn't be set aside (%s)", type(exc).__name__)
        return False
    log.info("The desktop app is set aside: this version has its own window")
    return True


def failed_before(install_dir: Path, data_dir: Path, *, running: bool | None = None) -> str | None:
    """The app's version when its last two starts never got going and there is no earlier app to
    put back (the server does that where there is one). None otherwise."""
    version = installed_version(install_dir)
    if version is None or previous_version(install_dir) is not None:
        return None
    if failed_starts(data_dir, version) < MAX_FAILED_STARTS:
        return None
    if is_running(install_dir) if running is None else running:
        return None
    return version


def fall_back_to_window(install_dir: Path, data_dir: Path, version: str | None) -> bool:
    """The app doesn't work here: the old window until a newer app is put in place, or until the
    user asks for the app again. False when that couldn't be saved."""
    try:
        (install_dir / WINDOW_FILE).write_text(f"{_FAILED} {version or ''}", encoding="utf-8")
    except OSError as exc:
        log.warning("The old window couldn't be chosen (%s)", type(exc).__name__)
        return False
    forget_starts(data_dir)  # asking for the app again is a fresh try
    forget_app_mark(install_dir)
    log.info("The old window from now on: the desktop app didn't get going")
    return True


def gives_up(
    process: object,
    install_dir: Path,
    data_dir: Path,
    version: str | None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    running: Callable[[Path], bool] | None = None,
) -> bool:
    """Watch the app just started (what `start_detached` returned), START_WATCH_S at most: True when
    it ended with an error without having reached AirGrabber, and no other copy of it runs."""
    poll = getattr(process, "poll", None)
    if poll is None:
        return False
    since = time.time()
    deadline = clock() + START_WATCH_S
    while (code := poll()) is None:
        if clock() >= deadline:
            return False
        sleep(0.5)
    if not isinstance(code, int) or code == 0:
        return False
    if (running or is_running)(install_dir):
        return False
    return not _reached_since(data_dir, version, since)


def _reached_since(data_dir: Path, version: str | None, since: float) -> bool:
    """The app wrote that a start of `version` reached AirGrabber, after `since`."""
    try:
        if (data_dir / STARTS_FILE).stat().st_mtime < since - 2:  # the file system's own clock
            return False
        data = json.loads((data_dir / STARTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("version") == version and data.get("count") == 0


def _read_value(name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY) as handle:
            value, _kind = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None
    return value if isinstance(value, str) else None


def read_value(name: str) -> str | None:
    """HKCU\\Software\\AirGrabber's string value `name`, or None (not Windows, or not there)."""
    return _read_value(name)


def _delete_value(name: str) -> None:
    if sys.platform != "win32":
        return
    import winreg

    key = winreg.HKEY_CURRENT_USER
    with winreg.OpenKey(key, REGISTRY_KEY, 0, winreg.KEY_SET_VALUE) as handle:
        winreg.DeleteValue(handle, name)


# -- changing places (only while the app is closed) ---------------------------------------------


def swap_in(install_dir: Path, *, running: bool | None = None) -> str | None:
    """Put the waiting version in place, the one there now kept as the version before. Returns
    the version now in place, or None when nothing changed (nothing waiting, the app open, a
    development copy, or the swap failed and was rolled back). Never raises."""
    try:
        staged = staged_version(install_dir)
        if staged is None or is_development_copy(install_dir):
            return None
        if is_running(install_dir) if running is None else running:
            return None
        staging = install_dir / STAGING_DIR
        if not _change(install_dir, staging / NEW_DIR, keep_previous=True):
            return None
        remove_tree(staging)
        if (_read(install_dir / WINDOW_FILE) or "").startswith(_FAILED):
            (install_dir / WINDOW_FILE).unlink(missing_ok=True)  # the new app gets its turn
        log.info("The desktop app %s is in place", staged)
        return staged
    except Exception:
        log.exception("Putting the desktop app in place failed")
        return None


def change_back(install_dir: Path, *, running: bool | None = None) -> str | None:
    """The version before back in place and the one there now kept as the version before
    (they change places: going back and forth needs no download). Returns the version now in
    place, or None when nothing changed. Never raises."""
    try:
        before = previous_version(install_dir)
        if before is None or is_development_copy(install_dir):
            return None
        if is_running(install_dir) if running is None else running:
            return None
        previous = install_dir / PREVIOUS_DIR
        staging = install_dir / STAGING_DIR
        remove_tree(staging)
        staging.mkdir(parents=True, exist_ok=True)
        rename(previous / DESKTOP_DIR, staging / NEW_DIR)
        if not _change(install_dir, staging / NEW_DIR, keep_previous=True):
            if (staging / NEW_DIR).exists():  # rolled back: the version before goes back too
                rename(staging / NEW_DIR, previous / DESKTOP_DIR)
            return None
        remove_tree(staging)
        log.info("The desktop app %s is back in place", before)
        return before
    except Exception:
        log.exception("Putting the desktop app's version before back failed")
        return None


def _change(install_dir: Path, new: Path, *, keep_previous: bool) -> bool:
    """`new` becomes `desktop\\`; the old one goes to `.previous-desktop\\desktop` (replacing what
    was there). False (and rolled back) when a rename failed."""
    target = install_dir / DESKTOP_DIR
    previous = install_dir / PREVIOUS_DIR
    left = install_dir / STAGING_DIR / _LEFT
    try:
        if target.exists():
            rename(target, left)
        rename(new, target)
    except OSError as exc:
        log.warning("The desktop app couldn't change places (%s): nothing changed", type(exc).__name__)
        with contextlib.suppress(OSError):
            if not new.exists() and target.exists():
                rename(target, new)
            if left.exists() and not target.exists():
                rename(left, target)
        return False
    if left.exists() and keep_previous:
        remove_tree(previous)
        try:
            previous.mkdir(parents=True, exist_ok=True)
            rename(left, previous / DESKTOP_DIR)
        except OSError as exc:  # it's in place: only the way back is lost
            log.warning("The desktop app's version before wasn't kept (%s)", type(exc).__name__)
    return True


def skip(install_dir: Path, version: str) -> None:
    with contextlib.suppress(OSError):
        (install_dir / SKIPPED_FILE).write_text(version, encoding="utf-8")


# -- starting things ------------------------------------------------------------------------------


def start_detached(command: Sequence[str], folder: Path) -> object:
    """Start `command` on its own (no console, nothing inherited), in `folder`. Returns the process
    (for `gives_up`). Raises OSError."""
    return subprocess.Popen(  # our own programs, fixed arguments
        list(command),
        cwd=folder,
        creationflags=_DETACHED | _NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def windows_language() -> str:
    """"nl" when Windows' own language is Dutch, else "en" (for the player host's few words, said
    before AirGrabber's settings are read)."""
    if sys.platform != "win32":
        return "en"
    try:
        import ctypes

        langid = int(ctypes.WinDLL("kernel32").GetUserDefaultUILanguage())
    except (OSError, AttributeError, ValueError):
        return "en"
    return "nl" if langid & 0x3FF == _DUTCH else "en"


# -- the app's own files in the data folder ------------------------------------------------------


def restart_asked(data_dir: Path) -> bool | None:
    """The app's Restart: None when it didn't ask; else whether its window was open (only that
    one true / false is read from the file)."""
    try:
        text = (data_dir / RESTART_FILE).read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("window") is True


def restart_done(data_dir: Path) -> None:
    with contextlib.suppress(OSError):
        (data_dir / RESTART_FILE).unlink(missing_ok=True)


def failed_starts(data_dir: Path, version: str) -> int:
    """How many of the app's starts of `version` never reached the server's hello (the app's
    own count: +1 at each launch, 0 once a hello answered)."""
    try:
        data = json.loads((data_dir / STARTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict) or data.get("version") != version:
        return 0
    count = data.get("count")
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def forget_starts(data_dir: Path) -> None:
    with contextlib.suppress(OSError):
        (data_dir / STARTS_FILE).unlink(missing_ok=True)
