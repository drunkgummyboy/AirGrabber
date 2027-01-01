"""`main.py --fetch-update`: the update fetched for a PC whose AirGrabber runs elsewhere (docs/companion/
2026-12-31-one-windows-app-contract.md §3). There the server that normally fetches updates doesn't run, so the
Windows app starts this about once a day.

Same check, checksums, size caps and staging as the server's (`UpdateService.check` / `stage`: `<install>/.update/new`
with `ready` written last, the desktop app's zip first through `before_staging`). Nothing is applied: the next plain start
(main.py's `_apply_waiting_update`) swaps the files in with the way back kept, and the app's new version goes in place
while it is closed. One at a time, never beside a running server or window: the data folder's instance lock is held for
the whole run (`FETCH_TIMEOUT_S` at most). No window, no database, nothing started.

One line of result on stdout and in `<data>/update-fetch.txt`, and the exit code (the contract's table). Logs give the
words only, never an address, path or exception text.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from app.config import AppPaths
from app.models import UpdateInfo
from app.single_instance import InstanceLock
from app.update_guard import STAGING_DIR

if TYPE_CHECKING:
    from app.services.updates import UpdateService

log = logging.getLogger(__name__)

FETCH_TIMEOUT_S = 600.0
RESULT_FILE = "update-fetch.txt"  # in the data folder: the same line (a pythonw start has no stdout)
READY_FILE = "ready"  # in the staging folder: written last, holds the staged version
EXIT_BUSY = 2
EXIT_NOT_HERE = 3


@dataclass(frozen=True, slots=True)
class Outcome:
    word: str  # ready / current / skipped / busy / not_here / failed
    version: str | None  # ready, skipped: the version; failed: the kind (network, download, desktop, unpack, other)
    code: int

    @property
    def line(self) -> str:
        return f"fetch-update: {self.word}" + (f" {self.version}" if self.version else "")


class Updates(Protocol):
    @property
    def installable(self) -> bool: ...

    async def check(self) -> UpdateInfo: ...

    async def stage(self) -> str: ...


def _kind(exc: BaseException) -> str:
    kind = getattr(exc, "kind", "other")
    return kind if kind in ("network", "download", "desktop", "unpack", "other") else "other"


def _waiting(install_dir: Path) -> str | None:
    try:
        return (install_dir / STAGING_DIR / READY_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


async def fetch(updates: Updates, install_dir: Path) -> Outcome:
    """Check and stage. Never raises."""
    from app.services.updates import UpdateError

    if not updates.installable:
        return Outcome("not_here", None, EXIT_NOT_HERE)
    try:
        info = await updates.check()
        if not info.available:
            if info.skipped:
                return Outcome("skipped", info.latest, 0)
            return Outcome("current", None, 0)
        if _waiting(install_dir) == info.latest:  # fetched earlier, not applied yet
            return Outcome("ready", info.latest, 0)
        version = await updates.stage()
    except UpdateError as exc:
        return Outcome("failed", _kind(exc), 1)
    except Exception as exc:  # the type only: a message could hold an address or a path
        log.warning("Fetching the update failed (%s)", type(exc).__name__)
        return Outcome("failed", "other", 1)
    return Outcome("ready", version, 0)


def _real_updates(paths: AppPaths, install_dir: Path) -> tuple[UpdateService, httpx.AsyncClient]:
    """The server's own update service over its own HTTP client, with the desktop app fetched before an update is staged."""
    from app import APP_NAME, __version__
    from app.services.desktop_app import DesktopAppService
    from app.services.phone.server_control import start_command
    from app.services.updates import UpdateService

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(30.0),
        follow_redirects=True,
        headers={"User-Agent": f"{APP_NAME}/{__version__}"},
    )
    service = UpdateService(client, install_dir, databases=paths.databases, data_dir=paths.root)
    desktop = DesktopAppService(client, install_dir, paths.root, server_start=lambda: start_command(install_dir))
    service.before_staging = desktop.fetch_for_update
    return service, client


async def _fetch_closing(paths: AppPaths, install_dir: Path, timeout_s: float) -> Outcome:
    updates, client = _real_updates(paths, install_dir)
    try:
        return await asyncio.wait_for(fetch(updates, install_dir), timeout_s)
    except TimeoutError:
        log.warning("Fetching the update took too long")
        return Outcome("failed", "other", 1)
    finally:
        await client.aclose()


def run(
    paths: AppPaths,
    install_dir: Path,
    *,
    lock_factory: Callable[..., Any] = InstanceLock,
    timeout_s: float = FETCH_TIMEOUT_S,
) -> int:
    """The whole command: take the instance lock (busy when it is held), fetch, say one line. Returns the exit code."""
    lock = lock_factory(data_dir=paths.root)
    if not lock.acquire():
        outcome = Outcome("busy", None, EXIT_BUSY)
    else:
        try:
            outcome = asyncio.run(_fetch_closing(paths, install_dir, timeout_s))
        except Exception as exc:
            log.warning("Fetching the update failed (%s)", type(exc).__name__)
            outcome = Outcome("failed", "other", 1)
        finally:
            lock.release()
    log.info("Update fetch: %s", outcome.line.removeprefix("fetch-update: "))
    _say(outcome, paths)
    return outcome.code


def _say(outcome: Outcome, paths: AppPaths) -> None:
    text = outcome.line + "\n"
    try:
        (paths.root / RESULT_FILE).write_text(text, encoding="utf-8")
    except OSError as exc:
        log.warning("The update fetch's result couldn't be written (%s)", type(exc).__name__)
    if sys.stdout is not None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
