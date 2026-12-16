"""Seed the owner's test copy (app/identity.py, `nightwatch.edition`) from the real AirGrabber's
data folder: `python -m tools.nightwatch_copy [DEST] [--source FOLDER]`. DEST defaults to
`%LOCALAPPDATA%\\AirGrabber Nightwatch`, the source to `%LOCALAPPDATA%\\AirGrabber`.

The real folder is only read (databases through SQLite's backup API, so AirGrabber may be running).
Taken along: both databases (settings, sign-ins, shows, MediaForge's rules), AirGrabber's own
Prowlarr's settings and sites, and the posters. Left behind: everything else, the phone identity and
pairings first. In the copy, what would act on the same downloads and files as the real AirGrabber
is switched off: automatic downloads paused, MediaForge's automatic moves off, no Start with
Windows, no "Open with", no away-from-home. Says counts only, never a path or a name.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import sqlite3
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app import identity
from app.database import rewrite_copied_settings
from app.forge.db.settings import switch_automatic_off

_PAUSED_UNTIL = "2100-01-01T00:00:00Z"  # until "Resume" is chosen in the test copy
# Back to their defaults: who is paired with the real one, and what was on its way to them.
_FORGOTTEN = (
    "phone_devices", "phone_pc_id", "phone_fingerprint", "phone_port", "phone_orders",
    "phone_contents",
)
_SWITCHED: dict[str, object] = {
    "auto_paused_until": _PAUSED_UNTIL,
    "start_with_windows": False,
    "open_with_player": False,
    "away_on": False,
    "away_signed_in": False,
    "away_connected": False,
    "away_firewall": "",  # the real one's rule is not the copy's to take away
}
_DATABASE = Path("airgrabber.db")
_FORGE = Path("forge", "forge.db")
_SEARCH = Path("prowlarr", "data", "prowlarr.db")
_SEARCH_SETTINGS = Path("prowlarr", "data", "config.xml")


class SeedError(Exception):
    """Why nothing was copied, in a sentence without a path."""


@dataclass(frozen=True, slots=True)
class Copied:
    databases: int
    posters: int


def seed(source: Path, dest: Path) -> Copied:
    """The test copy's data folder `dest` from the real one, `source`. `airgrabber.db` is written
    last, so a copy that failed half-way can be run again. Raises SeedError."""
    real, copy = source.resolve(), dest.resolve()
    if real == copy or real in copy.parents or copy in real.parents:
        raise SeedError("The copy can't be the real data folder, hold it or be inside it.")
    if not (real / _DATABASE).is_file():
        raise SeedError("There is no AirGrabber database to copy from.")
    if (copy / _DATABASE).exists():
        raise SeedError(
            "The test copy's folder already holds a database: rename or delete that folder first."
        )
    databases = 0
    if (real / _SEARCH).is_file():
        _copy_database(real / _SEARCH, copy / _SEARCH)
        databases += 1
    if (real / _SEARCH_SETTINGS).is_file():
        _copy_file(real / _SEARCH_SETTINGS, copy / _SEARCH_SETTINGS)
    posters = 0
    for poster in sorted((real / "posters").rglob("*")):
        if poster.is_file() and not poster.is_symlink():
            _copy_file(poster, copy / poster.relative_to(real))
            posters += 1
    if (real / _FORGE).is_file():
        _copy_database(real / _FORGE, copy / _FORGE, switch_automatic_off)
        databases += 1
    _copy_database(
        real / _DATABASE,
        copy / _DATABASE,
        lambda conn: rewrite_copied_settings(conn, _SWITCHED, _FORGOTTEN),
    )
    return Copied(databases + 1, posters)


def _copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def _copy_database(
    source: Path, target: Path, change: Callable[[sqlite3.Connection], None] | None = None
) -> None:
    """`source` through SQLite's backup into `target`, `change`d before it gets its name. The
    source is opened read-only; one nobody has open (no -wal file) as immutable, so that not even
    SQLite's own side files appear beside it."""
    open_in_use = source.with_name(source.name + "-wal").exists()
    uri = f"{source.as_uri()}?{'mode=ro' if open_in_use else 'immutable=1'}"
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    for stale in (part, target.with_name(target.name + "-wal"), target.with_name(target.name + "-shm")):
        stale.unlink(missing_ok=True)
    with (
        contextlib.closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as reading,
        contextlib.closing(sqlite3.connect(part)) as writing,
    ):
        reading.backup(writing)
        if change is not None:
            with writing:  # one transaction
                change(writing)
    os.replace(part, target)


def main(argv: Sequence[str] | None = None) -> int:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    parser = argparse.ArgumentParser(prog="python -m tools.nightwatch_copy")
    parser.add_argument("dest", nargs="?", type=Path, default=local / identity.names(True).folder)
    parser.add_argument("--source", type=Path, default=local / identity.names(False).folder)
    options = parser.parse_args(argv)
    try:
        copied = seed(options.source, options.dest)
    except SeedError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as exc:  # the type only: a message could hold a path
        print(f"The copy failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    posters = f"{copied.posters} poster{'' if copied.posters == 1 else 's'}"
    print(f"Copied {copied.databases} databases and {posters}.")
    print(
        "Switched off in the copy: automatic downloads (paused), MediaForge's automatic moves, "
        "Start with Windows, Open with and away-from-home."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
