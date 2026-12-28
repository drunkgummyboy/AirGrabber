"""Check and repair after every update (owner 2026-12-28; contract docs/companion/2026-12-28-check-after-update-contract.md).

Once per version, a minute after the first start that got going, and on "Check now" (Settings › Updates & backup of the
Windows app), AirGrabber looks at what an update doesn't always leave right and repairs what it can:

- **Quietly**: the target of the Start-menu, desktop and Startup shortcuts (only of one that is there and whose target is
  gone), the "Installed apps" entry, "Open with" and the right-click menu when they are switched on and point at a Python
  that moved. **Left alone, for good**: a shortcut that isn't there (never made, or removed on purpose: the two can't be told
  apart, and "Install AirGrabber again…" is the way to get one back), anything switched off, another copy's or program's.
- **With a message and a Repair button** (Windows may ask for permission): a 64-bit VLC that isn't there (winget, as install.ps1
  does) and qBittorrent on this PC when Settings point at it and it is gone (the existing reinstall, never its clean start).
  A "Don't ask again" is a no (`asked_no`) until the item is well again; closing the message isn't an answer: it stays in Settings
  and is told only once (`told`).

`<data>/check-after-update.json` is this PC's (never in a backup): the version last checked and per
item its state, the no and whether it was told (older files also had `links` / `removed`: ignored). Every port is a seam (tests: fakes, never winget, the registry or a shortcut).
Only on Windows, on an installed copy: never in the image, a folder with `tests/`, the owner's test copy or a `client_only` PC.
A step that fails is "unknown": logged by its kind, nothing said, tried again at the next check. Logs: item ids and states only,
never a path, program output or command line.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from app.i18n import N_, t

log = logging.getLogger(__name__)

FILE = "check-after-update.json"  # in the data folder: this PC's (never in a backup)
START_DELAY_S = 60.0  # after the start, so a check never slows it
STEP_TIMEOUT_S = 60.0  # one look or quiet repair
REPAIR_TIMEOUT_S = 25 * 60.0  # winget never ends
VLC = "vlc"
QBITTORRENT = "qbittorrent"
ITEMS = (VLC, QBITTORRENT)
PROGRAMS, DESKTOP, STARTUP = "programs", "desktop", "startup"  # where AirGrabber's shortcuts can be
PLACES = (PROGRAMS, DESKTOP, STARTUP)

FAILED_TEXT = N_("It didn't work. Try Install AirGrabber again…, which sets everything up once more.")
DECLINED_TEXT = N_("Windows didn't get permission, so nothing was installed. Try Repair again and say yes.")
NO_WINGET_TEXT = N_("Windows' app installer (winget) isn't available here, so install it yourself or use Install AirGrabber again….")


class State(StrEnum):
    OK = "ok"
    MISSING = "missing"
    REPAIRING = "repairing"
    FAILED = "failed"


class LinkLook(StrEnum):
    ABSENT = "absent"  # no such shortcut: never made, or removed on purpose; left as it is
    FINE = "fine"  # there and it starts what it should (or is another program's: not ours to judge)
    BROKEN = "broken"  # it starts this install, but its target is gone


class Outcome(StrEnum):
    DONE = "done"
    DECLINED = "declined"
    NO_WINGET = "no_winget"
    FAILED = "failed"


class Ports(Protocol):
    """What is looked at and written (the real ones: self_check_windows.py)."""

    async def vlc_present(self) -> bool: ...

    async def install_vlc(self) -> Outcome: ...

    def qbittorrent_expected(self) -> bool: ...

    async def qbittorrent_present(self) -> bool: ...

    async def reinstall_qbittorrent(self) -> Outcome: ...

    async def look_link(self, place: str) -> LinkLook: ...

    async def repoint_link(self, place: str) -> bool: ...

    async def uninstall_entry(self) -> bool: ...  # True when it was missing and is written now

    async def refresh_open_with(self) -> bool: ...  # True when it was rewritten

    async def refresh_menu(self) -> bool: ...


class NotOffered(Exception):
    """This copy doesn't do the check (not Windows, not an installed copy ...)."""


class NoSuchItem(Exception):
    """An item that isn't missing (or isn't known)."""


class Busy(Exception):
    """A check or a repair is going."""


@dataclass(slots=True)
class Item:
    state: State = State.OK
    no: bool = False  # "Don't ask again"
    told: bool = False  # the message was shown once
    problem: str | None = None  # a failed repair's one sentence


@dataclass(slots=True)
class Record:
    version: str | None = None
    checked_at: float | None = None
    repaired: int = 0  # what the last check repaired quietly
    items: dict[str, Item] | None = None

    def __post_init__(self) -> None:
        self.items = {} if self.items is None else self.items


def _load(path: Path) -> Record:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items: dict[str, Item] = {}
        for name, row in raw.get("items", {}).items():
            if name in ITEMS and isinstance(row, dict):
                state = State(row.get("state", "ok"))
                problem = row.get("problem")
                items[name] = Item(
                    State.MISSING if state is State.REPAIRING else state, bool(row.get("no")), bool(row.get("told")),
                    problem if isinstance(problem, str) else None,
                )
        version = raw.get("version")
        checked = raw.get("checked_at")
        return Record(
            version if isinstance(version, str) else None,
            float(checked) if isinstance(checked, int | float) else None,
            int(raw.get("repaired", 0)),
            items,
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return Record()


def _iso(unix: float | None) -> str | None:
    return None if unix is None else datetime.fromtimestamp(unix, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class SelfCheck:
    def __init__(
        self,
        path: Path,
        version: str,
        ports: Ports,
        applies: Callable[[], bool],
        *,
        quiet: Callable[[], bool] = lambda: True,
        told: Callable[[list[str]], None] | None = None,
        changed: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        """`applies`: Windows, an installed copy, not `client_only`. `quiet`: whether this copy's own shortcuts, entry and
        registry writes are its to repair (the owner's test copy shares their names with the real one: it leaves them).
        `told`: one message for every missing item not yet
        told (the kept `self_check_missing` notice). `changed`: the page event (`self_check_changed`)."""
        self._path = path
        self._version = version
        self._ports = ports
        self._applies = applies
        self._quiet_allowed = quiet
        self._told = told or (lambda items: None)
        self._changed = changed or (lambda: None)
        self._clock = clock
        self._sleep = sleep
        self._record = _load(path)
        self._running = False
        self._repairing: str | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def available(self) -> bool:
        """Hello's `self_check`."""
        return self._applies()

    # -- what a device reads ---------------------------------------------------------------------------------------

    def view(self) -> dict[str, Any] | None:
        if not self.available:
            return None
        items = self._record.items or {}
        return {
            "checked_at": _iso(self._record.checked_at),
            "version": self._record.version,
            "running": self._running,
            "items": [
                {
                    "id": name, "state": items[name].state.value, "asked_no": items[name].no,
                    **({"problem": items[name].problem} if items[name].state is State.FAILED and items[name].problem else {}),
                }
                for name in ITEMS
                if name in items
            ],
            "repaired": self._record.repaired,
        }

    # -- when -----------------------------------------------------------------------------------------------------------

    async def run(self) -> None:
        """The first check of a version, a minute after the start. Once per version; a failed one is tried at the next."""
        await self._sleep(START_DELAY_S)
        if not self.available or self._record.version == self._version:
            return
        await self.check()

    def check_now(self) -> bool:
        """"Check now": False when one is going already. Raises NotOffered."""
        if not self.available:
            raise NotOffered
        if self._running or self._repairing is not None:
            return False
        self._spawn(self.check())
        return True

    def _spawn(self, work: Awaitable[None]) -> None:
        task = asyncio.get_running_loop().create_task(self._guarded(work), name="self-check")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    async def _guarded(work: Awaitable[None]) -> None:
        try:
            await work
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # by its type only
            log.warning("Self check: a pass failed (%s)", type(exc).__name__)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    # -- the check ---------------------------------------------------------------------------------------------------

    async def check(self) -> None:
        if not self.available or self._running:
            return
        self._running = True
        self._signal()
        try:
            repaired = await self._quiet() if self._quiet_allowed() else 0
            await self._look()
            record = self._record
            record.version = self._version
            record.checked_at = self._clock()
            record.repaired = repaired
            self._save()
        finally:
            self._running = False
        self._tell()
        self._signal()
        log.info("Self check: done (%d repaired quietly, %s)", repaired, self._summary())

    def _summary(self) -> str:
        items = self._record.items or {}
        return ", ".join(f"{name} {items[name].state.value}" for name in ITEMS if name in items) or "no items"

    async def _step[T](self, name: str, work: Awaitable[T], default: T) -> T:
        """One look or repair with a time limit; anything that goes wrong is "unknown": the default, logged by kind."""
        try:
            async with asyncio.timeout(STEP_TIMEOUT_S):
                return await work
        except TimeoutError:
            log.info("Self check: %s took too long", name)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("Self check: %s didn't work (%s)", name, type(exc).__name__)
        return default

    async def _quiet(self) -> int:
        """The repairs nobody is asked about. How many were made."""
        record = self._record
        repaired = 0
        ports = self._ports
        for place in PLACES:
            look = await self._step(f"look at {place}", ports.look_link(place), None)
            # Only the target of a shortcut that is there is repaired. One that isn't there is never made: it can be one the
            # person removed on purpose (or an install without shortcuts), and that can't be told from one never made.
            if look is LinkLook.BROKEN and await self._step(f"repoint {place}", ports.repoint_link(place), False):
                repaired += 1
        for name, work in (
            ("the Installed apps entry", ports.uninstall_entry()),
            ("Open with", ports.refresh_open_with()),
            ("the right-click menu", ports.refresh_menu()),
        ):
            if await self._step(name, work, False):
                repaired += 1
        return repaired

    async def _look(self) -> None:
        items = self._record.items
        assert items is not None
        looks: dict[str, bool | None] = {}
        looks[VLC] = await self._step("look at VLC", self._ports.vlc_present(), None)
        if self._ports.qbittorrent_expected():
            looks[QBITTORRENT] = await self._step("look at qBittorrent", self._ports.qbittorrent_present(), None)
        else:
            items.pop(QBITTORRENT, None)
        for name, present in looks.items():
            if present is None:  # unknown: what we knew stays
                continue
            item = items.setdefault(name, Item())
            if present:
                items[name] = Item()  # well again: an earlier no and "told" are forgotten
            elif item.state is State.OK:
                item.state = State.MISSING  # a failed repair stays failed until it is well

    def _tell(self) -> None:
        """One message for every missing item that wasn't told and wasn't said no to."""
        items = self._record.items or {}
        fresh = [name for name in ITEMS if name in items and items[name].state in (State.MISSING, State.FAILED)
                 and not items[name].no and not items[name].told]
        if not fresh:
            return
        for name in fresh:
            items[name].told = True
        self._save()
        try:
            self._told(fresh)
        except Exception as exc:  # telling must never undo a check
            log.warning("Self check: the message wasn't sent (%s)", type(exc).__name__)

    # -- the buttons ---------------------------------------------------------------------------------------------------

    def _known(self, name: str) -> Item:
        item = (self._record.items or {}).get(name)
        if item is None or item.state is State.OK:
            raise NoSuchItem
        return item

    def dont_ask(self, name: str) -> None:
        """"Don't ask again": a no until it is well again. Raises NoSuchItem."""
        item = self._known(name)
        item.no = True
        item.told = True
        self._save()
        self._signal()
        log.info("Self check: %s: not asked again", name)

    def repair(self, name: str) -> None:
        """"Repair": starts in the background (the state goes `repairing`, then `ok` or `failed`). Raises NoSuchItem, Busy."""
        item = self._known(name)
        if self._running or self._repairing is not None or item.state is State.REPAIRING:
            raise Busy
        item.no = False  # asking for the repair takes the "no" back
        item.state = State.REPAIRING
        self._repairing = name
        self._signal()
        self._spawn(self._repair(name))

    async def _repair(self, name: str) -> None:
        item = (self._record.items or {})[name]
        ports = self._ports
        try:
            async with asyncio.timeout(REPAIR_TIMEOUT_S):
                if name == VLC:
                    outcome = await ports.install_vlc()
                    present = await ports.vlc_present()
                else:
                    outcome = await ports.reinstall_qbittorrent()
                    present = await ports.qbittorrent_present()
        except Exception as exc:  # by its type only (winget's own words are never kept)
            log.info("Self check: repairing %s didn't work (%s)", name, type(exc).__name__)
            outcome, present = Outcome.FAILED, False
        finally:
            self._repairing = None
        if present:
            (self._record.items or {})[name] = Item()
            log.info("Self check: %s repaired", name)
        else:
            item.state = State.FAILED  # it was told when it went missing: not told again
            item.problem = self.problem(outcome)
            log.info("Self check: repairing %s failed (%s)", name, outcome.value)
        self._save()
        self._signal()

    @staticmethod
    def problem(outcome: Outcome) -> str:
        return t({Outcome.DECLINED: DECLINED_TEXT, Outcome.NO_WINGET: NO_WINGET_TEXT}.get(outcome, FAILED_TEXT))

    # -- the file -------------------------------------------------------------------------------------------------------

    def _signal(self) -> None:
        try:
            self._changed()
        except Exception as exc:
            log.warning("Self check: the change wasn't told (%s)", type(exc).__name__)

    def _save(self) -> None:
        record = self._record
        body = {
            "version": record.version,
            "checked_at": record.checked_at,
            "repaired": record.repaired,
            "items": {
                name: {"state": item.state.value, "no": item.no, "told": item.told, "problem": item.problem}
                for name, item in (record.items or {}).items()
            },
        }
        part = self._path.with_name(self._path.name + ".part")
        try:
            part.write_text(json.dumps(body), encoding="utf-8")
            os.replace(part, self._path)
        except OSError as exc:
            log.warning("Self check: the record couldn't be kept (%s)", type(exc).__name__)
            with contextlib.suppress(OSError):
                part.unlink()
