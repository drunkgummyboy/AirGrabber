"""The databases' safety as the app lives it (`app/db_guard.py` does the work, before anything
opens a database): the daily backup loop, and telling the user what a start repaired or what a
running copy found damaged.

- `run()` is the `db-backup` background loop (window, server and image alike): a backup now, then
  once a day, off the loop's thread (SQLite's backup of a file is its own connection's work; nothing
  of Tk or the loop is touched). A damaged database it can't copy is marked for repair at the next
  start and said once.
- `take_repair()` is what the last start repaired, once; `post_repaired` keeps it in the bell
  (`database_repaired`) and `repaired_words` is the same in a sentence for the window and tray.
- `found(name)` is the running copy's "this file is damaged" (`db_guard.watch`): one notice
  (`database_damaged`) per run, whatever fails after it; the repair is at the next start.

Logs give counts and outcomes only; a notice carries no path.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from app import db_guard
from app.health import RECORD
from app.i18n import N_, t
from app.services.notices import Notices

log = logging.getLogger(__name__)

BACKUP_EVERY_S = 24 * 3600.0
FIRST_BACKUP_AFTER_S = 120.0  # not while the start is busy

DATABASE_TITLE = N_("AirGrabber's database")
DAMAGED_WORDS = N_("AirGrabber found damage in its database. Restart it and it is repaired.")
REPAIRED_NOTHING_LOST = N_("AirGrabber found damage in its database and repaired it. Nothing you made was lost.")
REPAIRED_SOME_LISTS = N_(
    "AirGrabber found damage in its database and repaired it. Some episode lists are being fetched again."
)
REPAIRED_FROM_BACKUP = N_(
    "AirGrabber found damage in its database and put back its newest backup. "
    "What changed since then may be missing."
)
REPAIRED_FRESH = N_(
    "AirGrabber found damage in its database that it couldn't repair, so it started a new one. "
    "The damaged file is kept beside it."
)
ACCESS_FORGOTTEN = N_(
    "Paired phones were forgotten for safety: pair them again, and check under People who may do what."
)


def repaired_words(repairs: Sequence[db_guard.Repair]) -> str:
    """One sentence for what the last start repaired (the worst of them wins), and, when a backup's
    devices and rights were left out (`Repair.forgot_access`), the one that says to pair again."""
    words = _repaired_words(repairs)
    if any(one.forgot_access for one in repairs):
        return f"{words} {t(ACCESS_FORGOTTEN)}"
    return words


def _repaired_words(repairs: Sequence[db_guard.Repair]) -> str:
    if any(one.how == "new" for one in repairs):
        return t(REPAIRED_FRESH)
    if any(one.how == "backup" for one in repairs):
        return t(REPAIRED_FROM_BACKUP)
    if db_guard.lost_nothing(repairs):
        return t(REPAIRED_NOTHING_LOST)
    return t(REPAIRED_SOME_LISTS)


class DatabaseSafety:
    def __init__(self, root: Path, databases: Sequence[Path], notices: Notices) -> None:
        self._root = root
        self._databases = tuple(databases)
        self._notices = notices
        self._told_damage: set[str] = set()

    # -- what the last start repaired ------------------------------------------------------------

    def take_repair(self) -> tuple[db_guard.Repair, ...]:
        """Once: the repairs of this start (nothing on a start that found nothing)."""
        return db_guard.take_report(self._root)

    def post_repaired(self, repairs: Sequence[db_guard.Repair]) -> None:
        """The bell's `database_repaired {nothing_lost, resync, from_backup, fresh, forge,
        access_forgotten}`, all 0 / 1 (`access_forgotten`: paired devices and rights are not put back from a
        backup: pair again)."""
        if not repairs:
            return
        self._notices.post(
            "database_repaired",
            nothing_lost=int(db_guard.lost_nothing(repairs)),
            resync=int(any(one.resync for one in repairs)),
            from_backup=int(any(one.how == "backup" for one in repairs)),
            fresh=int(any(one.how == "new" for one in repairs)),
            forge=int(any(one.name == "forge.db" for one in repairs)),
            access_forgotten=int(any(one.forgot_access for one in repairs)),
        )

    # -- damage met while running ------------------------------------------------------------------

    def found(self, name: str) -> None:
        """`db_guard.watch`'s `told`: once per database and run."""
        if name in self._told_damage:
            return
        self._told_damage.add(name)
        self._notices.post("database_damaged", forge=int(name == "forge.db"))

    # -- the daily backup --------------------------------------------------------------------------

    async def backup(self) -> db_guard.Backups:
        result = await asyncio.to_thread(db_guard.backup_now, self._root, self._databases)
        for name in result.damaged:
            self.found(name)
        return result

    async def run(
        self,
        *,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        first_after_s: float = FIRST_BACKUP_AFTER_S,
    ) -> None:
        """A backup soon after the start, then every day, until cancelled. Never raises."""
        await sleep(first_after_s)
        while True:
            try:
                with RECORD.loop_run("db-backup"):
                    await self.backup()
            except Exception as exc:  # the type only: a message may hold a path
                log.warning("The daily backup failed: %s", type(exc).__name__)
            await sleep(BACKUP_EVERY_S)
