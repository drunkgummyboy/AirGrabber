"""The Docker image's first step: makes sure the data folder can be written, gives up root, then
starts the server (docker/Dockerfile's ENTRYPOINT; the image's CMD follows as arguments).

A container starts as root, because only root can put a folder's owner right: Docker makes a missing
`./airgrabber-data` as root, and a NAS's folders belong to the NAS's own users. This is the only
thing done as root; the server itself never runs as root. Who it runs as:

1. `PUID` / `PGID`, when compose.yaml sets them (what other NAS images call it too);
2. else the user the data folder belongs to: on a NAS the person who made it, whose rights on the
   film and series folders the server then has as well, and who can open pairing-code.txt;
3. else (the folder is root's: Docker made it) user 1000, who then gets the folder.

What AirGrabber keeps there and another user owns (left by a start as someone else, or by a
`docker exec`) is given to that user as well. Only in a folder that holds AirGrabber's database (or
the `import` folder a move to a server is put in): never what else lies in a folder chosen wrongly.
The graphics card's group (`devices: /dev/dri`) is added, so no `group_add` is needed.

With `user:` in compose.yaml the container never is root: then nothing is changed, only checked. A
folder that still can't be written gives one plain line that says what to do, and exit code 1.
The films folder (`/media`) is only looked at: when that user may not write there, one warning line
says MediaForge can't sort in it, and the server starts all the same (a read-only mount can be on purpose).

tini becomes process 1: it passes `docker stop` on at any moment of the start and clears away what
ended children leave behind. Stdlib only; nothing here says more than the folder's name in the
container and the user's numbers.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import NoReturn, Protocol

DEFAULT_ID = 1000  # the image's own user, `airgrabber`
DATABASE = "airgrabber.db"
IMPORT_DIR = "import"  # app/server_import.py
GRAPHICS = Path("/dev/dri")
MEDIA = Path("/media")  # compose.yaml's films folder
INIT = "/usr/bin/tini"


class CannotStart(Exception):
    """Why the server can't start; `str()` is the line for the log."""


class System(Protocol):
    """The calls Windows has none of (tests: a fake)."""

    def user(self) -> int: ...

    def groups(self) -> list[int]: ...

    def owner(self, path: Path) -> tuple[int, int]: ...

    def give(self, path: Path, uid: int, gid: int) -> None: ...

    def become(self, uid: int, gid: int, groups: Sequence[int]) -> None: ...

    def writable(self, folder: Path) -> bool: ...

    def may_write(self, folder: Path) -> bool: ...


class Linux:
    def user(self) -> int:
        if sys.platform == "win32":  # tests import this there, nothing runs it
            return 0
        return os.geteuid()

    def groups(self) -> list[int]:
        if sys.platform == "win32":
            return []
        return os.getgroups()

    def owner(self, path: Path) -> tuple[int, int]:
        found = path.lstat()
        return found.st_uid, found.st_gid

    def give(self, path: Path, uid: int, gid: int) -> None:
        if sys.platform != "win32":
            os.lchown(path, uid, gid)  # a link itself, never what it points at

    def become(self, uid: int, gid: int, groups: Sequence[int]) -> None:
        if sys.platform != "win32":
            os.setgroups(groups)
            os.setgid(gid)
            os.setuid(uid)

    def writable(self, folder: Path) -> bool:
        """Tried for real: a NAS's access lists and a read-only mount don't show in the mode."""
        probe = folder / f".airgrabber-write-{os.getpid()}"
        try:
            probe.touch()
            probe.unlink()
        except OSError:
            return False
        database = folder / DATABASE
        return not database.exists() or os.access(database, os.W_OK)

    def may_write(self, folder: Path) -> bool:
        """Asked of the system, nothing written in the person's films: the rights, a read-only mount
        and a NAS's access list all show in `access`."""
        return os.access(folder, os.W_OK | os.X_OK)


def _number(environ: Mapping[str, str], name: str) -> int | None:
    text = environ.get(name, "").strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit()) or int(text) >= 2**32 - 1:
        raise CannotStart(f"{name} has to be a number, such as 1026 (`id` on the NAS says yours).")
    if int(text) == 0:
        raise CannotStart(f"{name} is 0, which is root: AirGrabber never runs as root. Use your own user's number.")
    return int(text)


def who(environ: Mapping[str, str], folder_owner: tuple[int, int]) -> tuple[int, int]:
    """The user and group the server runs as (the module's text); never root's."""
    uid, gid = _number(environ, "PUID"), _number(environ, "PGID")
    owner, group = folder_owner
    if uid is None:
        uid = owner or DEFAULT_ID
        if gid is None and owner:
            gid = group or None
    return uid, gid if gid is not None else DEFAULT_ID


def _ours(data: Path) -> Iterator[Path]:
    """What in the data folder is certainly AirGrabber's, each folder before what is in it."""
    names = sorted(os.listdir(data))
    if DATABASE not in names:
        names = [name for name in names if name == IMPORT_DIR]
    for name in names:
        top = data / name
        yield top
        if top.is_dir() and not top.is_symlink():
            for folder, folders, files in os.walk(top):  # follows no links
                for inside in (*folders, *files):
                    yield Path(folder, inside)


def hand_over(system: System, data: Path, uid: int, gid: int) -> None:
    """The data folder, and what is AirGrabber's in it, given to `uid`. Everything is looked at
    only when the folder or something directly in it is another's. What can't be given (a network
    share, a read-only mount) stays: `writable` then says so."""
    def give(path: Path) -> None:
        with contextlib.suppress(OSError):
            if system.owner(path)[0] != uid:
                system.give(path, uid, gid)

    with contextlib.suppress(OSError):
        directly = [data, *(data / name for name in os.listdir(data))]
        if any(system.owner(path)[0] != uid for path in directly):
            give(data)
            for path in _ours(data):
                give(path)


def graphics_groups(system: System, folder: Path = GRAPHICS) -> list[int]:
    """The groups that may use the graphics card given to the container; root's never."""
    try:
        return sorted({system.owner(path)[1] for path in folder.iterdir()} - {0})
    except OSError:  # no card was given to it
        return []


def prepare(system: System, environ: Mapping[str, str], data: Path) -> None:
    """Root given up and the data folder writable, or CannotStart."""
    if system.user() == 0:
        try:
            owner = system.owner(data)
        except OSError:
            raise CannotStart(f"there is no data folder {data}: compose.yaml needs a line `- <a folder>:{data}`.") from None
        uid, gid = who(environ, owner)
        hand_over(system, data, uid, gid)
        kept = {group for group in system.groups() if group != 0} | set(graphics_groups(system))
        try:
            system.become(uid, gid, sorted(kept - {gid}))
        except OSError:
            raise CannotStart(
                "root couldn't be given up (is `cap_drop` in compose.yaml?). Take that out, or set `user:`."
            ) from None
        if system.user() == 0:
            raise CannotStart("root couldn't be given up.")
    if not system.writable(data):
        uid = system.user()
        raise CannotStart(
            f"user {uid} may not write in the data folder (the one before `:{data}` in compose.yaml). "
            f"Give that user read and write rights on the folder, or set PUID and PGID in compose.yaml "
            f"to the user it belongs to."
        )


def films_warning(system: System, media: Path = MEDIA) -> str | None:
    """One line for the log when the films folder is there and the server's user may not write in it;
    never a reason to stop, and it names no folder but the one's place in compose.yaml."""
    if not media.is_dir() or system.may_write(media):
        return None
    return (
        f"user {system.user()} may not write in the films folder (the one before `:{media}` in compose.yaml): "
        f"MediaForge can't sort films there. Give that user read and write rights on it, or set PUID and PGID "
        f"in compose.yaml. (Fine if the folder is read-only on purpose.)"
    )


def main(argv: Sequence[str]) -> NoReturn:
    data = Path(os.environ.get("AIRGRABBER_DATA_DIR") or "/data")
    try:
        system = Linux()
        prepare(system, os.environ, data)
    except CannotStart as why:
        print(f"AirGrabber can't start: {why}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    if warning := films_warning(system):
        print(f"AirGrabber warning: {warning}", file=sys.stderr, flush=True)
    os.execv(INIT, [INIT, "--", *argv])


if __name__ == "__main__":
    main(sys.argv[1:])
