"""The background work every AirGrabber start runs, with its window or without one
(`main.py --server`; docs/docker/2026-11-22-server-design.md, 1).

The main window's start (`MainWindow._start`) and the server mode (`app/server_mode.py`) both
call `start_background`, so they run the same loops: the calendar's sync, the download queue's
restore, the automatic downloads, Plex's and the folders' checks, the phone connection, the
downloads' status, the magnet guard, the posters' pruning, the video tools' fetch, its own Prowlarr and the health numbers.
On a laptop's battery the heavy ones wait and the checks slow down (app/power.py). What only a window has (the
tray's lines, the welcome, the version notice, Explorer's "Open with", the drops) stays there.

`spawn` is `app.ui.tasks.spawn` (logs and reports a failure); services never import app.ui.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any

from app.health import RECORD

if TYPE_CHECKING:
    from app.models import SyncProgress
    from app.services import Services

Spawn = Callable[..., "asyncio.Task[Any]"]

# Names of the tasks, in the order they start (tests check the window and the server agree).
TASK_NAMES = (
    "library-sync",
    "download-queue-restore",
    "auto-download",
    "plex",
    "folder-library",
    "phone",
    "away",
    "download-status",
    "program-guard",
    "poster-prune",
    "media-tools",
    "prowlarr",
    "desktop-app",
    "phone-app",
    "report-drop",
    "health",
)


def background_work(
    services: Services,
    *,
    sync_progress: Callable[[SyncProgress], None] | None = None,
) -> list[tuple[str, Coroutine[Any, Any, Any]]]:
    """The coroutines to run, with their task names (TASK_NAMES' order)."""
    return [
        ("library-sync", services.library.run_periodic_sync(progress=sync_progress)),
        # The downloads that waited at the last quit (an update's restart too) queue again.
        ("download-queue-restore", _timed("download-queue-restore", services.download_queue.restore)),
        # Its events reach the subscribers (the window, services.notices).
        ("auto-download", services.auto_download.run_periodic()),
        # What is in Plex: checked now, then every 30 minutes (a change reloads the pages).
        ("plex", services.plex.run_periodic()),
        # The folder library (once switched on): read now, then every 6 hours; nothing while off.
        ("folder-library", services.folder_library.run()),
        ("phone", services.phone.run()),  # does nothing while off
        # "Use it away from home": its Tailscale helper, started and watched while it is on.
        ("away", services.away.run()),
        # The Downloads page's progress, the header badge, the phone's `progress`.
        ("download-status", services.download_status.run_periodic()),
        # Magnets sent to the torrent program, watched until their files are known (those of
        # the last 24 hours picked up again first).
        ("program-guard", services.program_guard.run()),
        # Posters not used for six months go; at the start, then once a day.
        ("poster-prune", services.images.run_pruning()),
        # The video tools (ffmpeg, yt-dlp) when this copy lacks them: fetched in the background,
        # tried again later on a failure; nothing when they are there.
        ("media-tools", services.media_tools.run()),
        # AirGrabber's own Prowlarr (more torrent sites): fetched, started and watched while this
        # PC has none of its own; nothing while switched off, for a client or with another one.
        ("prowlarr", services.builtin_prowlarr.run()),
        # The desktop app (stage 5): the version this release names, fetched and put in place
        # while it is closed; its Restart; nothing until a release names one, nothing off Windows.
        ("desktop-app", services.desktop_app.run()),
        # The phone app this release names, fetched so the phones can get it from this PC;
        # nothing until a release names one, nothing in the test copy.
        ("phone-app", services.phone_app.run()),
        # Reports sent to the developer, picked up on the developer's PC only (its private key
        # in the data folder); nothing anywhere else.
        ("report-drop", services.report_drop.run()),
        # AirGrabber's own numbers (memory), for a report sent to the developer (app/health.py).
        ("health", RECORD.run()),
    ]


async def _timed(name: str, work: Callable[[], Coroutine[Any, Any, Any]]) -> None:
    """A one-off job of the start, timed like a loop's run."""
    with RECORD.loop_run(name):
        await work()


def start_background(
    services: Services,
    spawn: Spawn,
    *,
    sync_progress: Callable[[SyncProgress], None] | None = None,
) -> None:
    """Start the background work (once per start, on the running loop)."""
    RECORD.started()  # how long the start took
    for name, work in background_work(services, sync_progress=sync_progress):
        spawn(work, name=name)
