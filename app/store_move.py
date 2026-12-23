"""AirGrabber moves itself off the Microsoft Store's Python (owner 2026-12-22: "Yes, move it itself").

That Python (app/config.py's `store_python`) keeps AppData and HKCU in a private copy only it
sees (app/services/store_python.py), so qBittorrent, Explorer and Windows never see what AirGrabber
writes, and the desktop app can't be installed. install.ps1 already skips it and brings the library
over (`Copy-StoreData`); a copy that only ever updates itself never got there. This does the same
from inside an update, at the start that follows it (the first start of a version that hasn't tried):

1. a normal 64-bit Python 3.13 (3.13+ with tkinter): an installed one, else winget's
   `Python.Python.3.13`, user scope, silent (`find_python`);
2. the requirements into it (pip, one go for the required ones, the optional ones apart);
3. the new Python runs `main.py --moved-from-store <the Store's folder>` (`adopt`): the packages are
   there, the library is copied from the Store's private folder into the real %LOCALAPPDATA%
   (`bring_data_over`: a copy, never a move, never over what is there; databases through SQLite's
   backup API and checked), the shortcuts that start this install are pointed at the new pythonw
   (app/services/store_move_links.py: Start menu, desktop, Startup). Open with, the right-click menu and
   the desktop app's `ServerStart` catch up by themselves at the new Python's first start (each
   rewrites its entry with the Python running it);
4. one start on the new pythonw with this start's arguments, then this process ends.

Nothing the Store's Python owns is ever deleted, uninstalled or changed: its private folder stays as
the fallback. Any failing step leaves things exactly as they were, remembers why (`State`), and the
words and a retry button tell the person (`report`, Settings › Updates & backup, the phones'
`store_python` box): one try per version, so no loop; the button asks for another try at the next
start (`ask_to_retry`) and restarts. Once moved, a start that still comes in through the Store's
Python (a shortcut that couldn't be pointed) is forwarded to the new one (`forward`), so the two
libraries never drift apart.

Runs before the package check: standard library only (the links, which need the packages, live in
app/services/store_move_links.py and are called from main.py's `--moved-from-store`). Logs give steps
and states only, never a path, a command or an exception's text.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from enum import Enum, StrEnum
from pathlib import Path

from app import bootstrap, db_guard, identity
from app.config import AppPaths
from app.i18n import N_, t

log = logging.getLogger(__name__)

STATE_FILE = "store-move.json"  # in the data folder (the Store's view of it): what was tried
RETRY_FILE = "store-move.retry"  # the button's note: try again at the next start
MARKER_FILE = "moved-from-store.json"  # in the real data folder: what a try brought over
LOG_FILE = "store-move.log"  # in the logs folder: pip's and winget's own output; gone after a success

EXIT_OK = 0
EXIT_PACKAGES = 3  # `main.py --moved-from-store`: a required package is missing on that Python
EXIT_DATA = 4  # the library couldn't be copied
EXIT_DATA_EXISTS = 5  # the real folder holds another library

STEP_TIMEOUT_S = 20 * 60.0  # winget or pip never ends: cancelled after this long
WINGET_ARGS = (
    "install", "--id", "Python.Python.3.13", "--exact", "--source", "winget", "--scope", "user",
    "--silent", "--accept-package-agreements", "--accept-source-agreements",
)  # fmt: skip  # install.ps1's Install-Python
PIP_ARGS = ("-P", "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--quiet", "--no-warn-script-location")

# What a try brings over; never: a running copy's lock, a database's journal (the copy is one file),
# the logs (the new Python writes its own), this run's handover file.
_JOURNALS = ("-wal", "-shm", "-journal")
_SKIP_NAMES = frozenset({"airgrabber.lock", "this-pc.json", "logs", MARKER_FILE})
_SKIP_SUFFIXES = (".db-wal", ".db-shm", ".db-journal", ".part", ".lock")
_STAGING = ".moving-from-store"
_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PROBE = (
    "import sys, tkinter\n"
    "ok = {check} and 'windowsapps' not in sys.prefix.lower() and sys.maxsize > 2**32\n"
    "sys.exit(1) if not ok else sys.stdout.buffer.write(sys.executable.encode('utf-8'))\n"
)


class Action(Enum):
    NONE = "none"
    MOVE = "move"
    FORWARD = "forward"  # already moved: carry this start on to the new Python


class Failure(StrEnum):
    PYTHON = "python"  # no normal Python, and winget couldn't bring one
    PACKAGES = "packages"  # the packages wouldn't install on it
    DATA = "data"  # the library couldn't be copied
    DATA_EXISTS = "data_exists"  # another library is already in the real folder
    START = "start"  # everything is in place, but AirGrabber couldn't start on it
    OTHER = "other"


class Data(Enum):
    BROUGHT = "brought"
    NOTHING = "nothing"  # nothing of the Store's to bring
    EXISTS = "exists"  # another library is in the real folder
    BAD_SOURCE = "bad_source"  # not the Store's folder
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class State:
    """What the last try came to. `result`: "running" (a try that never ended counts as the
    version's try), "failed" (`failure` says why) or "moved" (`moved_to`: the new python.exe)."""

    tried: str | None = None  # the AirGrabber version that tried
    result: str | None = None
    failure: str | None = None
    moved_to: str | None = None
    told: bool = False  # the window said the failure once


@dataclass(frozen=True, slots=True)
class Ports:
    """Everything a try does to the PC, so tests run none of it."""

    find_python: Callable[[], str | None]  # a normal Python 3.13 (its real python.exe), else None
    winget: Callable[[], str | None]  # winget.exe, else None
    # (commands, optional commands, what the window says) -> exit code (None: cancelled / timed out)
    run: Callable[[Sequence[Sequence[str]], Sequence[Sequence[str]], str], int | None]
    start: Callable[[Sequence[str], Path], None]  # a detached start; OSError when it can't
    private_data: Callable[[Path], Path | None]  # the Store's own folder of the data folder `root`


# -- what was tried ------------------------------------------------------------------------------


def read_state(root: Path) -> State:
    try:
        data = json.loads((root / STATE_FILE).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return State()
        return State(
            tried=_text(data.get("tried")),
            result=_text(data.get("result")),
            failure=_text(data.get("failure")),
            moved_to=_text(data.get("moved_to")),
            told=data.get("told") is True,
        )
    except (OSError, ValueError):
        return State()


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def write_state(root: Path, state: State) -> None:
    """Never raises: a state that can't be kept only means one more try."""
    try:
        text = json.dumps(
            {
                "tried": state.tried,
                "result": state.result,
                "failure": state.failure,
                "moved_to": state.moved_to,
                "told": state.told,
            }
        )
        root.mkdir(parents=True, exist_ok=True)
        (root / STATE_FILE).write_text(text, encoding="utf-8")
    except OSError as exc:
        log.warning("The move off the Store's Python couldn't be noted (%s)", type(exc).__name__)


def retry_asked(root: Path) -> bool:
    return (root / RETRY_FILE).is_file()


def ask_to_retry(root: Path) -> bool:
    """The button: try again at the next start. False when there is nothing to retry (no failed
    try)."""
    if read_state(root).result != "failed":
        return False
    try:
        (root / RETRY_FILE).write_text("yes", encoding="utf-8")
    except OSError:
        return False
    return True


def _clear_retry(root: Path) -> None:
    try:
        (root / RETRY_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def decide(
    root: Path,
    version: str,
    *,
    store: bool,
    windows: bool,
    in_image: bool,
    development: bool,
    test_copy: bool,
) -> Action:
    """What this start does about the Store's Python: nothing (a normal Python, not Windows, the image,
    a folder with tests/, the test copy, or this version has tried), the move, or a forward to the
    Python an earlier move chose."""
    if not store or not windows or in_image or development or test_copy:
        return Action.NONE
    state = read_state(root)
    if state.result == "moved" and state.moved_to and Path(state.moved_to).is_file():
        return Action.FORWARD
    if state.tried == version and not retry_asked(root):
        return Action.NONE
    return Action.MOVE


# -- the move ------------------------------------------------------------------------------------


def runner_for(python: str) -> str:
    """The pythonw.exe beside `python` (no console flashes); the python itself when there is none."""
    windowless = Path(python).with_name("pythonw.exe")
    return str(windowless) if windowless.is_file() else python


def attempt(
    root: Path,
    install: Path,
    argv: Sequence[str],
    version: str,
    ports: Ports,
    *,
    requirements: Path,
) -> State:
    """The whole move, one try. Returns the state it left (also written to `root`). Never raises."""
    _clear_retry(root)
    write_state(root, State(tried=version, result="running"))
    log.info("Moving off the Microsoft Store's Python")
    try:
        state = _attempt(root, install, argv, version, ports, requirements)
    except Exception as exc:
        log.error("The move off the Store's Python broke off (%s)", type(exc).__name__)
        state = State(tried=version, result="failed", failure=Failure.OTHER)
    write_state(root, state)
    return state


def _failed(version: str, failure: Failure, python: str | None = None) -> State:
    log.warning("The move off the Store's Python stopped: %s", failure.value)
    return State(tried=version, result="failed", failure=failure.value, moved_to=python)


def _attempt(
    root: Path, install: Path, argv: Sequence[str], version: str, ports: Ports, requirements: Path
) -> State:
    python = ports.find_python()
    if python is None:
        log.info("Move: getting Python from winget")
        winget = ports.winget()
        if winget is None:
            return _failed(version, Failure.PYTHON)
        if ports.run([[winget, *WINGET_ARGS]], [], "Getting Python") != 0:
            return _failed(version, Failure.PYTHON)
        python = ports.find_python()
        if python is None:
            return _failed(version, Failure.PYTHON)
    log.info("Move: installing the packages")
    required, optional = _requirement_specs(requirements)
    pip = [python, *PIP_ARGS]
    if ports.run([[*pip, *required]], [[*pip, spec] for spec in optional], "Installing the parts AirGrabber needs") != 0:
        return _failed(version, Failure.PACKAGES)
    log.info("Move: bringing the library over")
    source = ports.private_data(root)
    adopt_command = [python, str(install / "main.py"), ADOPT_FLAG, str(source) if source is not None else ""]
    code = ports.run([adopt_command], [], "Bringing your library over")
    if code != EXIT_OK:
        failure = {EXIT_PACKAGES: Failure.PACKAGES, EXIT_DATA: Failure.DATA, EXIT_DATA_EXISTS: Failure.DATA_EXISTS}
        return _failed(version, failure.get(code if code is not None else -1, Failure.OTHER))
    log.info("Move: starting on the new Python")
    try:
        ports.start([runner_for(python), str(install / "main.py"), *argv], install)
    except OSError:
        return _failed(version, Failure.START, python)
    log.info("Moved to the normal Python")
    return State(tried=version, result="moved", moved_to=python)


ADOPT_FLAG = "--moved-from-store"


def _requirement_specs(requirements: Path) -> tuple[list[str], list[str]]:
    """requirements.txt's specs as pip takes them: the required ones, then the optional ones."""
    parsed = bootstrap.parse_requirements(requirements.read_text(encoding="utf-8"))
    return [r.spec for r in parsed if not r.optional], [r.spec for r in parsed if r.optional]


def forward(root: Path, install: Path, argv: Sequence[str], start: Callable[[Sequence[str], Path], None]) -> bool:
    """A start that came in through the Store's Python after the move (an old shortcut): the same
    start on the new Python. False when there is none to go to (or it can't start): run here."""
    state = read_state(root)
    if state.result != "moved" or not state.moved_to or not Path(state.moved_to).is_file():
        return False
    try:
        start([runner_for(state.moved_to), str(install / "main.py"), *argv], install)
    except OSError:
        return False
    log.info("Forwarded this start to the normal Python")
    return True


# -- the words -----------------------------------------------------------------------------------

MOVE_FAILED_TITLE = N_("AirGrabber couldn't move to the normal Python")
MOVE_AGAIN = N_("Try moving again")
MOVE_AGAIN_TEXT = N_("AirGrabber restarts and tries to move to the normal Python again.")
_WORDS = {
    Failure.PYTHON: N_(
        "AirGrabber couldn't get the normal Python (it needs Windows' app installer for that), so it "
        "stays on the Microsoft Store's Python. Your library is untouched."
    ),
    Failure.PACKAGES: N_(
        "The parts AirGrabber needs couldn't be installed on the normal Python (is the internet "
        "connection working?), so it stays on the Microsoft Store's Python. Your library is untouched."
    ),
    Failure.DATA: N_(
        "Your library couldn't be copied to the normal Python, so AirGrabber stays on the Microsoft "
        "Store's Python. Nothing was lost."
    ),
    Failure.DATA_EXISTS: N_(
        "This PC already has another AirGrabber library besides the one the Microsoft Store's Python "
        "uses, so nothing was moved. Install AirGrabber again with its installer to choose."
    ),
    Failure.START: N_(
        "The normal Python is ready, but AirGrabber couldn't start on it, so it stays on the Microsoft "
        "Store's Python."
    ),
    Failure.OTHER: N_(
        "AirGrabber couldn't move to the normal Python, so it stays on the Microsoft Store's Python. "
        "Your library is untouched."
    ),
}


@dataclass(frozen=True, slots=True)
class Report:
    failure: Failure
    title: str
    text: str
    told: bool  # the window has said it for this try


def failure_words(failure: Failure) -> str:
    return t(_WORDS[failure])


def report(root: Path) -> Report | None:
    """What went wrong with the last try, in words; None when it didn't fail (or none was made)."""
    state = read_state(root)
    if state.result != "failed" or state.failure is None:
        return None
    try:
        failure = Failure(state.failure)
    except ValueError:
        failure = Failure.OTHER
    return Report(failure, t(MOVE_FAILED_TITLE), failure_words(failure), state.told)


def mark_told(root: Path) -> None:
    state = read_state(root)
    if state.result == "failed" and not state.told:
        write_state(root, replace(state, told=True))


# -- the library ---------------------------------------------------------------------------------


def is_store_data_dir(path: Path, folder: str) -> bool:
    """`<…>\\Packages\\PythonSoftwareFoundation.Python.*\\LocalCache\\Local\\<folder>`: the one place the
    Store's Python keeps AirGrabber's data (only this shape is ever read)."""
    parts = [part.casefold() for part in path.parts]
    if len(parts) < 6 or parts[-1] != folder.casefold():
        return False
    return (
        parts[-2] == "local"
        and parts[-3] == "localcache"
        and parts[-4].startswith("pythonsoftwarefoundation.python")
        and parts[-5] == "packages"
    )


def private_data_dir(root: Path) -> Path | None:
    """The Store's own folder of AirGrabber's data folder `root`: what `realpath` says, else the
    newest such folder holding a library (as install.ps1's Copy-StoreData). None: none."""
    folder = identity.NAMES.folder
    real = Path(os.path.realpath(root))
    if is_store_data_dir(real, folder) and (real / "airgrabber.db").is_file():
        return real
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    found = [
        candidate
        for candidate in Path(local, "Packages").glob(f"PythonSoftwareFoundation.Python.*/LocalCache/Local/{folder}")
        if (candidate / "airgrabber.db").is_file()
    ]
    try:
        return max(found, key=lambda candidate: (candidate / "airgrabber.db").stat().st_mtime, default=None)
    except OSError:
        return None


def bring_data_over(source: Path | None, target: Path, *, stamp: str) -> Data:
    """Copy the Store's library from `source` into the real data folder `target`: a copy (`source` is
    never changed), through a staging folder, every file only where `target` has none (databases
    last, through SQLite's backup API and checked, so a stop half-way never leaves a library that
    looks whole). `target` already holding a library that isn't an earlier try's is left alone
    (EXISTS); an earlier try's items are set aside as `<name>.replaced-<stamp>`, never deleted."""
    if source is None:
        return Data.NOTHING
    if not is_store_data_dir(source, identity.NAMES.folder):
        return Data.BAD_SOURCE
    if not (source / "airgrabber.db").is_file():
        return Data.NOTHING
    earlier = _earlier_items(target)
    if (target / "airgrabber.db").exists() and earlier is None:
        return Data.EXISTS
    staging = target / _STAGING
    try:
        target.mkdir(parents=True, exist_ok=True)
        _remove(staging)
        staging.mkdir()
        names = _stage(source, staging)
        for name in earlier or ():
            _set_aside(target / name, stamp)
        (target / MARKER_FILE).write_text(json.dumps({"items": names}), encoding="utf-8")
        _place(staging, target)
    except (OSError, sqlite3.Error) as exc:
        log.warning("The library couldn't be copied (%s)", type(exc).__name__)
        _remove(staging)
        return Data.FAILED
    _remove(staging)
    log.info("Brought the library over from the Store's Python")
    return Data.BROUGHT


def _earlier_items(target: Path) -> list[str] | None:
    """What an earlier try brought into `target` (None: none did)."""
    try:
        data = json.loads((target / MARKER_FILE).read_text(encoding="utf-8"))
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list):
            return [item for item in items if isinstance(item, str) and "/" not in item and "\\" not in item]
    except (OSError, ValueError):
        pass
    return None


def _set_aside(path: Path, stamp: str) -> None:
    """Rename `path` (and a database's journal files, which belong to it) to `<name>.replaced-<stamp>`."""
    for sibling in (path, *(path.with_name(path.name + suffix) for suffix in _JOURNALS)):
        if not sibling.exists():
            continue
        aside = sibling.with_name(f"{sibling.name}.replaced-{stamp}")
        counter = 1
        while aside.exists():
            counter += 1
            aside = sibling.with_name(f"{sibling.name}.replaced-{stamp}-{counter}")
        os.replace(sibling, aside)


def finish(target: Path) -> None:
    """The normal Python has started on the library in `target`: the marker of the try that brought it
    goes, so a later try can never take that library (now with newer data in it) for its own."""
    try:
        (target / MARKER_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def _skipped(name: str) -> bool:
    return name.casefold() in _SKIP_NAMES or name.casefold().endswith(_SKIP_SUFFIXES)


def _stage(source: Path, staging: Path) -> list[str]:
    """Copy `source`'s entries into `staging`; the top-level names, as `_place` will put them."""
    names: list[str] = []
    for entry in sorted(source.iterdir()):
        if _skipped(entry.name):
            continue
        _copy_entry(entry, staging / entry.name)
        names.append(entry.name)
    return names


def _copy_entry(source: Path, target: Path) -> None:
    if source.is_dir():
        target.mkdir()
        for child in sorted(source.iterdir()):
            if not _skipped(child.name):
                _copy_entry(child, target / child.name)
    elif source.suffix.casefold() == ".db":
        db_guard.copy_database(source, target)
        if not db_guard.is_sound(target):
            raise sqlite3.DatabaseError("the copy is damaged")
    else:
        shutil.copy2(source, target)


def _has_database(path: Path) -> bool:
    if path.is_dir():
        return any(_has_database(child) for child in path.iterdir())
    return path.suffix.casefold() == ".db"


def _place(staged: Path, real: Path) -> None:
    """Move what `staged` holds into `real`, only where `real` has nothing; databases last."""
    for entry in sorted(staged.iterdir(), key=lambda one: (_has_database(one), one.name)):
        destination = real / entry.name
        if not destination.exists():
            os.replace(entry, destination)
        elif entry.is_dir() and destination.is_dir():
            _place(entry, destination)


def _remove(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def adopt(source: str | None, target: Path, requirements: Path) -> int:
    """`main.py --moved-from-store` on the new Python: its packages are there, then the library
    comes over. The exit code (EXIT_*) says how it went; nothing changes unless every package is
    there."""
    try:
        parsed = bootstrap.parse_requirements(requirements.read_text(encoding="utf-8"))
    except OSError:
        return EXIT_PACKAGES
    if any(not problem.requirement.optional for problem in bootstrap.unmet(parsed)):
        log.warning("Move: a required package is missing on this Python")
        return EXIT_PACKAGES
    data = bring_data_over(Path(source) if source else None, target, stamp=date.today().strftime("%Y%m%d"))
    if data is Data.EXISTS:
        return EXIT_DATA_EXISTS
    if data in (Data.BAD_SOURCE, Data.FAILED):
        return EXIT_DATA
    return EXIT_OK


# -- a Python on this PC -------------------------------------------------------------------------


def parse_launcher_list(text: str) -> list[str]:
    """The python.exe paths of `py -0p`'s lines (" -V:3.13 *   C:\\…\\python.exe")."""
    return [match[1] for line in text.splitlines() if (match := re.search(r"([A-Za-z]:\\.+?python\.exe)\s*$", line))]


def find_python(candidates: Iterable[str], probe: Callable[[str, bool], str | None]) -> str | None:
    """The first candidate `probe` accepts: Python 3.13 (the tested one) first, else a newer one.
    `probe(exe, exact)` gives its real python.exe, or None (as install.ps1's Test-Python)."""
    wanted = list(candidates)
    for exact in (True, False):
        for candidate in wanted:
            found = probe(candidate, exact)
            if found:
                return found
    return None


def _which(name: str) -> str | None:
    """`shutil.which` over PATH's absolute entries only, never the current folder (Windows looks there
    first, unless told not to), and only an absolute answer."""
    search = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if p and os.path.isabs(p))
    if not search:
        return None
    before = os.environ.get("NoDefaultCurrentDirectoryInExePath")
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    try:
        found = shutil.which(name, path=search)
        return found if found and os.path.isabs(found) else None
    finally:
        if before is None:
            os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
        else:
            os.environ["NoDefaultCurrentDirectoryInExePath"] = before


def _trusted_folder() -> str:
    """A folder to run the lookups in that isn't the current one (Windows' own, else the temp one)."""
    return os.environ.get("SystemRoot") or tempfile.gettempdir()


def candidate_pythons() -> list[str]:
    """Where a normal Python may be (as install.ps1's Find-Python): the launcher's list, the per-user and
    Program Files folders, then PATH."""
    found: list[str] = []
    launcher = _which("py")
    if launcher:
        try:
            done = subprocess.run(
                [launcher, "-0p"],
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=_NO_WINDOW,
                check=False,
                cwd=_trusted_folder(),
            )
            found += parse_launcher_list(done.stdout)
        except (OSError, subprocess.SubprocessError):
            pass
    for base in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python"), os.environ.get("ProgramFiles", "")):
        if base and os.path.isdir(base):
            found += [str(folder / "python.exe") for folder in sorted(Path(base).glob("Python3*"), reverse=True)]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder and os.path.isabs(folder):  # a relative entry means the current folder: never run from it
            found.append(os.path.join(folder, "python.exe"))
    return [path for path in dict.fromkeys(found) if os.path.isfile(path)]


def probe_python(exe: str, exact: bool) -> str | None:
    """`exe`'s real path when it is a 64-bit Python 3.13 (exact) / 3.13+ with tkinter that isn't the
    Store's; else None."""
    check = "sys.version_info[:2] == (3, 13)" if exact else "sys.version_info >= (3, 13)"
    try:
        done = subprocess.run(
            [exe, "-I", "-c", _PROBE.format(check=check)],
            capture_output=True,
            timeout=60,
            creationflags=_NO_WINDOW,
            check=False,
            cwd=_trusted_folder(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = done.stdout.decode("utf-8", errors="replace").strip()
    return text if done.returncode == 0 and text else None


def real_find_python() -> str | None:
    return find_python(candidate_pythons(), probe_python)


def real_winget() -> str | None:
    found = _which("winget")
    if found:
        return found
    alias = Path(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps", "winget.exe")
    return str(alias) if alias.is_file() else None


def real_ports(paths: AppPaths, *, visible: bool) -> Ports:
    """The real thing. `visible`: a window shows the steps (a start with a window), else nothing does."""

    def run(commands: Sequence[Sequence[str]], optional: Sequence[Sequence[str]], heading: str) -> int | None:
        return bootstrap.run_commands(
            commands,
            paths.logs / LOG_FILE,
            optional=optional,
            heading=heading,
            detail="Moving AirGrabber to the normal Python: this takes a few minutes",
            visible=visible,
            timeout_s=STEP_TIMEOUT_S,
            cwd=Path(_trusted_folder()),
        )

    def start(command: Sequence[str], folder: Path) -> None:
        from app import desktop_install

        desktop_install.start_detached(command, folder)

    return Ports(
        find_python=real_find_python,
        winget=real_winget,
        run=run,
        start=start,
        private_data=private_data_dir,
    )


def _action(paths: AppPaths, version: str, *, development: bool) -> Action:
    from app.config import in_image, store_python

    return decide(
        paths.root,
        version,
        store=store_python(),
        windows=sys.platform == "win32",
        in_image=in_image(),
        development=development,
        test_copy=identity.TEST_COPY,
    )


def forwarded(paths: AppPaths, install: Path, argv: Sequence[str], version: str, *, development: bool) -> bool:
    """main.py, first thing: a start that came in through the Store's Python after the move (a shortcut
    that couldn't be pointed) goes on to the new one. True when this process is done. Never raises."""
    try:
        from app.config import store_python

        if not store_python():
            finish(paths.root)  # started on the library an earlier try brought: that try is over
            return False
        if _action(paths, version, development=development) is not Action.FORWARD:
            return False
        return forward(paths.root, install, argv, real_ports(paths, visible=False).start)
    except Exception as exc:
        log.error("Forwarding to the normal Python failed (%s)", type(exc).__name__)
        return False


def moved(
    paths: AppPaths,
    install: Path,
    argv: Sequence[str],
    version: str,
    *,
    visible: bool,
    development: bool,
) -> bool:
    """main.py, at a plain start (no hand-over), after the lock and the way back's check, before the
    databases are opened: the move when it is due. True when this process is done (the new Python is
    starting). Never raises."""
    try:
        if _action(paths, version, development=development) is not Action.MOVE:
            return False
        state = attempt(
            paths.root, install, argv, version, real_ports(paths, visible=visible),
            requirements=install / "requirements.txt",
        )  # fmt: skip
        if state.result == "moved":
            (paths.logs / LOG_FILE).unlink(missing_ok=True)
            return True
        return False
    except Exception as exc:
        log.error("The move off the Store's Python failed (%s)", type(exc).__name__)
        return False
