"""AirGrabber entry point: one copy at a time, check the packages, build the services, open the root
window, run the async Tk loop.

`--tray` starts with only the tray icon showing (the Start-with-Windows shortcut passes it).
`--setup-qbittorrent` only sets qBittorrent up for AirGrabber (no "Add new torrent" pop-up for
each download, AirGrabber's look; app/services/qbittorrent_setup.py) and exits: install.ps1 runs it right after it
installed qBittorrent. On a new AirGrabber install it also turns qBittorrent's Web UI on (this PC only)
and points AirGrabber at it (app/services/qbittorrent_local.py). First it makes Windows open magnet
links and .torrent files with qBittorrent when no other torrent program is set (its installer
doesn't; app/services/torrent_app.py). No window; the exit code says how it went (`EXIT_CODES`
there).
`--forge [--confirm] [--preset NAME] [PATH …]` is a request for Forge (MediaForge inside AirGrabber):
the Explorer right-click menu starts one process per selected file with it. When AirGrabber already
runs, the request is handed over (app/single_instance.py's mailbox) before logging and the package
check, so many starts stay cheap; a first start keeps it in `Options.forge_request` and starts with
the main window hidden: a plain request then shows it on MediaForge's page, a confirm request only
its confirm window (app/ui/forge_link.py: when that closes it stays in the tray or quits, D5).
`--play FILE` (Explorer's "Open with" AirGrabber player, app/services/open_with.py) is handed over
the same way: the running AirGrabber plays the file in its player; a first start starts hidden,
plays it and leaves once the player closes, unless it stays in the tray (D5's rule).
`--forge-menu on|off` only turns this copy's Explorer right-click menu on or off (D8: install.ps1
turns it on for a new install; app/forge/context_menu.py, which leaves another program's menu
alone) and exits: no window, no single-instance lock; the exit code says how it went (`EXIT_*`
there).
`--server` runs AirGrabber without a window (app/server_mode.py; docs/docker/): all the background
work, MediaForge and the phone connection, nothing on screen. A plain start of AirGrabber then
takes over as the window (the server leaves, that start runs); a hand-over (`--forge`, `--play`)
ends it too and starts the window hidden to take the request. Another `--server` start exits.
`--start-with-windows tray|server|off` only sets this copy's Start-with-Windows shortcut (in the tray,
as the server: stage 5's one-PC install has install.ps1 run it with `server`; app/services/startup.py)
and exits: no window, no lock; exit code 0 when done, 1 when not.
Stage 5 (docs/docker/2026-11-30-one-pc-install-design.md): once the desktop app is in this install
(`desktop\\AirGrabber.exe`, app/desktop_install.py) the window no longer opens: the same commands are
routed (`_with_desktop_app`). A plain start starts the server when none runs, then the desktop app;
`--tray` (Start with Windows) is the server; `--forge` alone opens the desktop app on MediaForge's
page; `--forge … FILES` goes to the desktop app through the player host's hand-over
(app/player_host/handover.py), before logging and the package check; `--play FILE` to the player
host's file mode. Shortcuts and registrations keep their commands, so going back to the version
before needs nothing undone.
The way back (docs/companion/2026-12-11-way-back-contract.md): `<install>\\.use-window` keeps the old
window although the desktop app is there. `--switch-to window|app` writes or removes it and starts the
other one (to the app: once the window has closed, SWITCH_WAIT_S at most); exit code 0 when done, 1 when
not (no desktop app here, an unknown word, not saved).
Runs elsewhere (docs/companion/2026-12-31-one-windows-app-contract.md; app/runs_on.py): with the registry's `RunsOn` =
"elsewhere" AirGrabber's work is done on a NAS or another computer and this PC only shows it, so no server and no window
starts here (`_elsewhere`): a plain start or `--tray` opens the desktop app (after swapping in a waiting update),
`--server` ends, `--forge` says in one box that the files are sorted elsewhere, `--play` is the player host as ever,
`--switch-to window` is refused. `--forge-menu away|back` takes Explorer's MediaForge menu out and puts it back (`on` while
away only writes the note). `--fetch-update` fetches (stages) the update the way the server would, for such a PC, and
prints one line (app/services/update_fetch.py); the next start applies it.
`--update-channel beta|release` only stores which versions this copy gets (the file `<data>\\update-channel`, app/update_channel.py;
docs/companion/2026-12-31-release-and-beta-contract.md) and prints one line: install.ps1 -Beta and the Windows app run it; no
window, no lock, standard library only.
`--fetch-desktop` only fetches the desktop app this release names (app/services/desktop_app.py) and
puts it in place, and exits: install.ps1 runs it. Exit code 0 when it is there now (or this release
names none), 1 when not (the server tries again after its start).
`--builtin-prowlarr on|off` only stores whether this PC brings AirGrabber's own Prowlarr
(app/services/builtin_prowlarr.py) and exits: install.ps1 -NoProwlarr runs it with `off`; no window,
no lock; exit code 0 when stored, 1 when not.
`--fetch-tools` only fetches the video tools (ffmpeg, ffprobe, yt-dlp; app/services/media_tools.py)
unless they are there, and exits: install.ps1 runs it once the packages are in. No window, no lock;
exit code 0 when they are there now, 1 when not (the app tries again after its start).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Stdlib-only imports up here: the third-party packages may not be installed until ensure_requirements().
from app import __version__, db_guard, desktop_install, runs_on, store_move, update_guard
from app.bootstrap import ensure_requirements
from app.config import AppPaths, configure_logging, in_image, store_python
from app.i18n import set_language, t
from app.identity import set_process_app_id
from app.single_instance import ForgeRequest, InstanceLock, hand_over, show_running
from app.update_guard import (
    CONFIRM_AFTER_S,
    about_to_go_back,
    before_start,
    confirm_started,
    is_development_copy,
)

if TYPE_CHECKING:
    from app.services import Services
    from app.ui.main_window import MainWindow

log = logging.getLogger("airgrabber")
SWITCH_WAIT_S = 90.0  # `--switch-to app`: the window's time to close (its watchdog ends it at 60)
_background_tasks: set[asyncio.Task[Any]] = set()  # strong references until they finish


@dataclass(frozen=True, slots=True)
class Options:
    tray: bool = False  # start hidden: only the tray icon shows
    setup_qbittorrent: bool = False  # only set qBittorrent up for AirGrabber, then exit
    forge: bool = False  # a request for Forge: MediaForge's page, or with `confirm` the confirm window
    confirm: bool = False  # "Rename N files?" for `paths` (the right-click menu)
    preset: str | None = None  # the naming preset to use (the right-click menu's entry)
    paths: tuple[str, ...] = ()  # files and folders, as given
    forge_menu: str | None = None  # "on" / "off": only change the right-click menu, then exit
    play: str | None = None  # a video to play in AirGrabber's player (Explorer's "Open with")
    fetch_tools: bool = False  # only fetch the video tools (install.ps1), then exit
    builtin_prowlarr: str | None = None  # "on" / "off": only store the choice (install.ps1), then exit
    fetch_desktop: bool = False  # only fetch the desktop app (install.ps1), then exit
    start_with_windows: str | None = None  # "tray" / "server" / "off": only the shortcut, then exit
    server: bool = False  # no window: the background work and the phone connection only
    switch_to: str | None = None  # "window" / "app": the way back, then exit
    moved_from_store: str | None = None  # the move off the Store's Python: its private library's folder
    fetch_update: bool = False  # only fetch (stage) the update, for a PC whose AirGrabber runs elsewhere, then exit
    update_channel: str | None = None  # "beta" / "release": only store which versions this copy gets (install.ps1 -Beta), then exit

    @property
    def forge_request(self) -> ForgeRequest | None:
        """The Forge request this start carries (only with `--forge`), paths made absolute: the
        running copy that may take it has another working folder."""
        if not self.forge:
            return None
        return ForgeRequest(
            paths=tuple(os.path.abspath(path) for path in self.paths),
            preset=self.preset,
            confirm=self.confirm,
        )

    @property
    def request(self) -> ForgeRequest | None:
        """What this start hands to AirGrabber: its Forge request, else the file it plays
        (`--play`, made absolute too), else None."""
        forge = self.forge_request
        if forge is not None or self.play is None:
            return forge
        return ForgeRequest(paths=(os.path.abspath(self.play),), forge=False, play=True)


def parse_options(argv: Sequence[str]) -> Options:
    """The command line; anything unknown is ignored (pythonw.exe has no console to complain on)."""
    parser = argparse.ArgumentParser(prog="AirGrabber", add_help=False)
    parser.add_argument("--tray", action="store_true")
    parser.add_argument("--setup-qbittorrent", action="store_true")
    parser.add_argument("--forge", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--preset")
    parser.add_argument("--forge-menu", nargs="?", const="")  # alone: "" (not on / off)
    parser.add_argument("--play", nargs="?", const="")  # alone: nothing to play
    parser.add_argument("--fetch-tools", action="store_true")
    parser.add_argument("--builtin-prowlarr", nargs="?", const="")  # alone: "" (not on / off)
    parser.add_argument("--fetch-desktop", action="store_true")
    parser.add_argument("--start-with-windows", nargs="?", const="")  # alone: "" (nothing)
    parser.add_argument("--server", action="store_true")
    parser.add_argument("--switch-to", nargs="?", const="")  # alone: "" (nothing)
    parser.add_argument("--moved-from-store", nargs="?", const="")  # alone: "" (no library of the Store's)
    parser.add_argument("--fetch-update", action="store_true")
    parser.add_argument("--update-channel", nargs="?", const="")  # alone: "" (not beta / release)
    parser.add_argument("paths", nargs="*")
    namespace, _unknown = parser.parse_known_intermixed_args(_joined_preset(argv))
    preset = namespace.preset
    return Options(
        tray=bool(namespace.tray),
        setup_qbittorrent=bool(namespace.setup_qbittorrent),
        forge=bool(namespace.forge),
        confirm=bool(namespace.confirm),
        preset=preset if preset else None,
        paths=tuple(str(path) for path in namespace.paths),
        forge_menu=namespace.forge_menu,
        play=namespace.play or None,
        fetch_tools=bool(namespace.fetch_tools),
        builtin_prowlarr=namespace.builtin_prowlarr,
        fetch_desktop=bool(namespace.fetch_desktop),
        start_with_windows=namespace.start_with_windows,
        server=bool(namespace.server),
        switch_to=namespace.switch_to,
        moved_from_store=namespace.moved_from_store,
        fetch_update=bool(namespace.fetch_update),
        update_channel=namespace.update_channel,
    )


def _joined_preset(argv: Sequence[str]) -> list[str]:
    """`--preset NAME` as `--preset=NAME`, so a name that starts with "-" is still a name; a
    `--preset` with nothing after it is dropped (argparse would exit on either)."""
    args: list[str] = []
    rest = iter(argv)
    for arg in rest:
        if arg == "--preset":
            name = next(rest, None)
            if name is not None:
                args.append(f"--preset={name}")
        else:
            args.append(arg)
    return args


def main() -> int:
    options = parse_options(sys.argv[1:])
    paths = AppPaths.default()
    instance: InstanceLock | None = None
    only_setup = (
        options.setup_qbittorrent
        or options.forge_menu is not None
        or options.fetch_tools
        or options.builtin_prowlarr is not None
        or options.fetch_desktop
        or options.start_with_windows is not None
        or options.moved_from_store is not None
        or options.fetch_update
        or options.update_channel is not None
    )
    install = _install_dir()
    if not only_setup and store_move.forwarded(
        paths, install, sys.argv[1:], __version__, development=is_development_copy(install)
    ):
        return 0  # an old shortcut's start, on to the normal Python the move chose
    # AirGrabber runs on a NAS or another computer (app/runs_on.py): this PC only shows it.
    elsewhere = runs_on.elsewhere(install)
    if options.switch_to is not None:
        if elsewhere and options.switch_to == "window":  # the old window would run a second server
            log.warning("Switch: the old window can't be chosen while AirGrabber runs elsewhere")
            return 1
        return _switch_to(options.switch_to, paths, install)
    if elsewhere and not only_setup:
        return _elsewhere(options, paths, install)
    if not only_setup and not options.forge and options.play is None:
        desktop_install.swap_in(install)  # a version waiting since an update: in place first
    if (
        not only_setup
        and not options.server
        and desktop_install.opens_app(install)
        and not about_to_go_back(install)  # that start goes through the check below
    ):
        if options.tray:  # Start with Windows: the server, nothing on screen
            options = replace(options, tray=False, server=True)
        else:
            return _with_desktop_app(options, paths, install)
    request = None if only_setup or options.server else options.request
    if request is not None:
        # Before logging and the package check: Explorer starts one process per selected file.
        try:
            instance = hand_over(paths.root, request)
        except OSError:
            instance = None  # couldn't write it: carry on as a plain start (shows the window)
        else:
            if instance is None:
                return 0  # the running AirGrabber took it, or will (it waits in the folder)
    paths.ensure()
    configure_logging(paths)
    if options.setup_qbittorrent:
        # Not the app: no single-instance lock (AirGrabber may be running) and no window.
        return _setup_qbittorrent(paths)
    if options.forge_menu is not None:
        # Not the app either: no lock (AirGrabber may be running) and no window.
        return _forge_menu(paths, options.forge_menu)
    if options.fetch_tools:
        # Not the app either: no lock (AirGrabber may be running) and no window.
        return _fetch_tools(paths)
    if options.builtin_prowlarr is not None:
        # Not the app either: no lock (AirGrabber may be running) and no window.
        return _builtin_prowlarr(paths, options.builtin_prowlarr)
    if options.fetch_desktop:
        # Not the app either: no lock and no window.
        return _fetch_desktop(paths)
    if options.start_with_windows is not None:
        # Not the app either: no lock (AirGrabber may be running) and no window.
        return _start_with_windows(options.start_with_windows)
    if options.moved_from_store is not None:
        # The new Python's step of the move (app/store_move.py): no lock, no window.
        return _moved_from_store(paths, options.moved_from_store)
    if options.fetch_update:
        # Not the app either: it takes the instance lock only for the fetch itself, and has no window.
        return _fetch_update(paths)
    if options.update_channel is not None:
        # Not the app either, and no packages needed: the choice's file only (app/update_channel.py).
        return _update_channel(paths, options.update_channel)
    log.info("=== AirGrabber starting (data: %s) ===", paths.root)
    if store_python():
        log.warning(
            "Running on the Microsoft Store's Python: its AppData writes are private to it. "
            "AirGrabber moves itself to the normal Python at the first start of an update (app/store_move.py); "
            "running the install command again does it too."
        )
    # Its own name and icon on notifications and its own taskbar group (app/identity.py), not
    # Python's: before any window (the package check's included) or the tray icon exists.
    set_process_app_id()
    if instance is None:
        instance = InstanceLock(data_dir=paths.root)
        if not instance.acquire():
            if options.server:
                log.info("AirGrabber is already running: no server started")
                return 0
            # A copy that is closing doesn't answer: then this start waits it out and runs.
            taken_over = show_running(instance, lambda: InstanceLock(data_dir=paths.root))
            if taken_over is None:
                log.info("AirGrabber is already running: asked it to show its window; exiting")
                return 0
            instance = taken_over
    try:
        # Before the package check: a bad update may be what broke the packages.
        if before_start(_install_dir(), paths.databases):
            instance.release()  # else the new copy would find this one still running
            arguments = sys.argv[1:]
            if desktop_install.set_aside(_install_dir()):  # back to a version with only the window
                arguments = [argument for argument in arguments if argument != "--server"]
            _relaunch(arguments)  # this process still has the left version loaded
            return 0
        # A copy on the Microsoft Store's Python moves itself to the normal one (app/store_move.py): at
        # the first start of a version, nothing open yet; never for a hand-over's start.
        if request is None and store_move.moved(
            paths,
            _install_dir(),
            sys.argv[1:],
            __version__,
            visible=not options.server and not options.tray,
            development=is_development_copy(_install_dir()),
        ):
            return 0  # the normal Python starts as this one ends (the lock goes in `finally`)
        # Before anything opens a database: one set of files each, then a check; a damaged one is
        # repaired (salvage, else its newest backup) and the user told (app/db_guard.py). Raises nothing.
        db_guard.at_start(paths.root, paths.databases)
        try:
            # The Docker image's packages come with it (docker/requirements-server.txt).
            if not in_image() and not ensure_requirements(paths):
                return 1
        except Exception:
            log.exception("Package check failed")
            _show_fatal_error(paths)
            return 1
        if options.server:
            return _run_server(paths, instance)
        return _run(paths, instance, start_hidden=options.tray, forge_request=request)
    finally:
        instance.release()


def _run(
    paths: AppPaths,
    instance: InstanceLock,
    *,
    start_hidden: bool,
    forge_request: ForgeRequest | None = None,
) -> int:
    """The app. `forge_request`: the Forge request this first start carries (it starts hidden;
    the request decides what shows); later starts' requests arrive through `instance`."""
    from app.services import Services
    from app.ui import gc_guard, quit_watchdog, tasks, theme
    from app.ui.main_window import MainWindow

    # One event loop for everything. aiosqlite/httpx awaitables and Tk callbacks all run on it,
    # so a coroutine can update widgets directly after an `await` — no thread pools, no queues.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    services: Services | None = None
    window: MainWindow | None = None
    restart = False
    try:
        services = loop.run_until_complete(Services.create(paths))
        # The interface language for this run, before the first window builds its texts
        # (switching it in Settings takes a restart).
        set_language(services.settings.current.language)
        # The accent colour's palette, likewise before the first widget takes its colours
        # (app/ui/theme.py; a change in Settings takes a restart too).
        theme.apply_accent(services.settings.current.accent)
        theme.apply_text_size(services.settings.current.text_size.value)
        window = MainWindow(
            services,
            start_hidden=start_hidden,
            show_requests=instance.show_requested,
            answer_show=instance.answer_show,
            forge_mailbox=instance,  # later starts' Forge requests
            forge_request=forge_request,
        )
        _fix_start_menu_shortcut_soon(loop)
        loop.call_later(CONFIRM_AFTER_S, confirm_started, _install_dir(), __version__)
        # The cycle collector only on the Tk thread: off it, a Tk font freed on the database
        # thread hung that thread for good (app/ui/gc_guard.py).
        gc_guard.start(window)
        window.async_mainloop(event_loop=loop)  # returns once the window is closed for good (Quit)
        confirm_started(_install_dir(), __version__)  # closed normally, however soon
        restart = window.restart_requested
        return 0
    except Exception:
        log.exception("Fatal error")
        _show_fatal_error(paths)
        return 1
    finally:
        # From here AirGrabber ends within a minute, whatever gets stuck (already armed when
        # Quit started it; a fatal error or a closed window arms it now).
        quit_watchdog.arm()
        if services is not None:
            # Forge first, before every task is cancelled: its renamer finishes the file it is
            # renaming (bounded). Quit has normally closed it already; then this does nothing.
            loop.run_until_complete(_close_forge(services))
        if window is not None:
            # The player likewise (Quit has normally closed it; then this does nothing): Plex
            # hears where it stopped, and the player saves its window's place before it ends.
            loop.run_until_complete(_close_player(window))
        loop.run_until_complete(tasks.cancel_all())
        if services is not None:
            # Must run: aiosqlite's worker thread is not a daemon and would keep the process alive.
            # Forge closes through it too (forge.db's thread is no daemon either).
            loop.run_until_complete(services.aclose())
        loop.run_until_complete(loop.shutdown_asyncgens())
        try:
            # asyncio.to_thread's workers are no daemons: one still busy would keep the process.
            if isinstance(loop, asyncio.BaseEventLoop):  # its `timeout` (3.12+)
                loop.run_until_complete(loop.shutdown_default_executor(timeout=2.0))
        except Exception:
            log.exception("Stopping the worker threads failed")
        loop.close()
        quit_watchdog.disarm()  # closed: the update install has its own safety (update_guard)
        _apply_staged_update(paths)
        if window is not None:
            _stop_tray(window)  # last: the icon stays until everything else has shut down
        log.info("=== AirGrabber stopped ===")
        if restart:
            instance.release()  # else the new copy would find this one still running
            _relaunch()


def _guard_image_databases(paths: AppPaths) -> None:
    """The Docker image: each database copied before this version migrates it, or put back
    from such a copy when it is newer than this version (app/image_guard.py)."""
    from app import image_guard
    from app.database import MIGRATIONS
    from app.forge.db.database import SCHEMA_VERSION as FORGE_SCHEMA

    image_guard.guard(
        paths.root, {paths.database: len(MIGRATIONS), paths.forge / "forge.db": FORGE_SCHEMA}
    )


def _run_server(paths: AppPaths, instance: InstanceLock) -> int:
    """AirGrabber without a window (`--server`, app/server_mode.py): the same services and
    background work as `_run`, the same shutdown, then what ended it decides what starts next."""
    from app.server_import import import_bundle
    from app.server_mode import End, ServerMode, stop_on_signals
    from app.services import Services
    from app.ui import gc_guard, quit_watchdog, tasks

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    services: Services | None = None
    end = End.QUIT
    try:
        # The move to a server (app/server_import.py): a bundle put in <data>/import is taken in
        # once, before anything opens the databases (the image guard included). Raises nothing.
        import_bundle(paths.root)
        if in_image():  # no self-update there, so no update_guard: its own way back
            _guard_image_databases(paths)
        services = loop.run_until_complete(Services.create(paths))
        set_language(services.settings.current.language)  # the notices' and replies' texts
        loop.call_later(CONFIRM_AFTER_S, confirm_started, _install_dir(), __version__)
        # No Tk, but the same rule: automatic collection off, the loop's thread collects.
        gc_guard.start_on_loop(loop)
        server = ServerMode(services, instance, tasks.spawn)
        put_back = stop_on_signals(loop, server)
        try:
            end = loop.run_until_complete(server.run())
        finally:
            put_back()
        confirm_started(_install_dir(), __version__)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        log.exception("Fatal error")
        return 1
    finally:
        quit_watchdog.arm()
        if services is not None:
            loop.run_until_complete(_close_forge(services))
        loop.run_until_complete(tasks.cancel_all())
        if services is not None:
            loop.run_until_complete(services.aclose())
        loop.run_until_complete(loop.shutdown_asyncgens())
        try:
            if isinstance(loop, asyncio.BaseEventLoop):
                loop.run_until_complete(loop.shutdown_default_executor(timeout=2.0))
        except Exception:
            log.exception("Stopping the worker threads failed")
        loop.close()
        quit_watchdog.disarm()
        _apply_staged_update(paths)
        log.info("=== AirGrabber stopped (server mode) ===")
        if end is End.FORGE:
            instance.release()
            _relaunch(["--tray"])  # the window, hidden: the handed-over request decides
        elif end is End.RESTART:
            instance.release()
            _relaunch(["--server"])
        # End.WINDOW: the start that asked runs once this lock is gone (main's `finally`).


async def _close_player(window: MainWindow) -> None:
    """Close AirGrabber's player within PLAYER_CLOSE_S (its last report to Plex, then its
    window). Never raises."""
    from app.ui.forge_link import PLAYER_CLOSE_S

    try:
        async with asyncio.timeout(PLAYER_CLOSE_S):
            await window.player.aclose()
    except TimeoutError:
        log.warning("AirGrabber's player didn't close within %.0f s: quitting anyway", PLAYER_CLOSE_S)
    except Exception:
        log.exception("Closing AirGrabber's player failed")


async def _close_forge(services: Services) -> None:
    """Close Forge within CLOSE_S (a slow TMDB look by its renamer can't hold quitting up).
    Never raises. The server's shutdown too: nothing of the window may be imported here."""
    from app.forge.runtime import CLOSE_S

    try:
        async with asyncio.timeout(CLOSE_S):
            await services.forge.aclose()
    except TimeoutError:
        log.warning("MediaForge didn't close within %.0f s: quitting anyway", CLOSE_S)
    except Exception:
        log.exception("Closing MediaForge failed")


def _setup_qbittorrent(paths: AppPaths) -> int:
    """`--setup-qbittorrent` (install.ps1): make Windows open magnet links and .torrent files with
    qBittorrent when no other torrent program is set (its installer doesn't), turn its "Add new
    torrent" pop-up off and give it AirGrabber's look (its theme copied into the data folder)
    unless qBittorrent runs; on a new install also its Web UI for AirGrabber. Never raises; the
    exit code says how the setup went (linking never changes it)."""
    log.info("=== AirGrabber: setting qBittorrent up ===")
    try:
        if not ensure_requirements(paths):
            return 1
        from app.services.qbittorrent_setup import run_setup
        from app.services.torrent_app import link_after_install

        link_after_install()  # never raises
        return run_setup(data_dir=paths.root)
    except Exception:
        log.exception("Setting qBittorrent up failed")
        return 1


def _forge_menu(paths: AppPaths, action: str) -> int:
    """`--forge-menu on|off` (install.ps1 on a new install, D8): turn this copy's Explorer
    right-click menu on or off (app/forge/context_menu.py). Never raises; the exit code is one of
    its EXIT_ codes."""
    log.info("=== AirGrabber: right-click menu %s ===", action or "?")
    try:
        if not ensure_requirements(paths):
            return 1
        from app.forge.context_menu import menu_action

        return asyncio.run(menu_action(paths, action))
    except Exception:
        log.exception("Changing the right-click menu failed")
        return 1


def _fetch_tools(paths: AppPaths) -> int:
    """`--fetch-tools` (install.ps1): fetch the video tools unless they are there
    (app/services/media_tools.py). Never raises; 0 when they are there now, else 1."""
    log.info("=== AirGrabber: fetching the video tools ===")
    try:
        if not ensure_requirements(paths):
            return 1
        from app.services.media_tools import fetch_once

        return asyncio.run(fetch_once(paths))
    except Exception as exc:  # the type only: a message could hold a path or an address
        log.error("Fetching the video tools failed (%s)", type(exc).__name__)
        return 1


def _builtin_prowlarr(paths: AppPaths, choice: str) -> int:
    """`--builtin-prowlarr on|off` (install.ps1 -NoProwlarr): store whether this PC brings
    AirGrabber's own Prowlarr. Never raises; 0 when stored, else 1 (an unknown choice included)."""
    log.info("=== AirGrabber: its own Prowlarr %s ===", choice or "?")
    if choice not in ("on", "off"):
        log.warning("Its own Prowlarr: unknown choice")
        return 1
    try:
        if not ensure_requirements(paths):
            return 1
        from app.services.builtin_prowlarr import store_choice

        return asyncio.run(store_choice(paths, choice == "on"))
    except Exception as exc:  # the type only: a message could hold a path
        log.error("Storing the Prowlarr choice failed (%s)", type(exc).__name__)
        return 1


def _fetch_desktop(paths: AppPaths) -> int:
    """`--fetch-desktop` (install.ps1): the desktop app this release names, fetched and in place
    (app/services/desktop_app.py). Never raises; 0 when it is there now (or none is named), else 1."""
    log.info("=== AirGrabber: fetching the desktop app ===")
    try:
        if not ensure_requirements(paths):
            return 1
        from app.services.desktop_app import fetch_once

        return asyncio.run(fetch_once(paths, _install_dir()))
    except Exception as exc:  # the type only: a message could hold a path or an address
        log.error("Fetching the desktop app failed (%s)", type(exc).__name__)
        return 1


def _with_desktop_app(options: Options, paths: AppPaths, install: Path) -> int:
    """Stage 5: today's commands, once the desktop app is in this install (the window no longer
    opens). Never raises; 0 when it was handed on."""
    if options.forge and options.paths:  # Explorer's menu: one process per file, kept cheap
        from app.player_host import handover

        set_language(desktop_install.windows_language())  # its message boxes only
        return handover.run_forge(options.paths, confirm=options.confirm, preset=options.preset)
    paths.ensure()
    configure_logging(paths)
    try:
        if options.play is not None:  # Explorer's Open with: the player host's file mode
            return _open_with(options.play, paths, install)
        failed = desktop_install.failed_before(install, paths.root)
        if failed is not None:
            return _window_instead(paths, install, failed)
        version = desktop_install.installed_version(install)
        lock = InstanceLock(data_dir=paths.root)
        if lock.acquire():  # no server runs: one is started first
            lock.release()
            desktop_install.start_detached(
                [sys.executable, str(install / "main.py"), "--server"], install
            )
            log.info("Started the server for the desktop app")
        arguments = ["--forge"] if options.forge else []
        try:
            process = desktop_install.start_detached(
                [str(desktop_install.exe(install)), *arguments], install / desktop_install.DESKTOP_DIR
            )
        except OSError as exc:
            log.error("The desktop app couldn't be opened (%s)", type(exc).__name__)
            return _window_instead(paths, install, version)
        log.info("Opened the desktop app")
        if desktop_install.gives_up(process, install, paths.root, version):
            return _window_instead(paths, install, version)
        return 0
    except OSError as exc:
        log.error("AirGrabber couldn't be started (%s)", type(exc).__name__)
        return 1


def _open_with(play: str, paths: AppPaths, install: Path) -> int:
    """Explorer's Open with (`--play FILE`): the player host's file mode (here and elsewhere alike)."""
    if not ensure_requirements(paths):
        return 1
    desktop_install.start_detached(
        [
            sys.executable,
            "-m",
            "app.player_host",
            "--file",
            os.path.abspath(play),
            "--language",
            desktop_install.windows_language(),
        ],
        install,
    )
    log.info("Open with: handed to the player")
    return 0


def _elsewhere(options: Options, paths: AppPaths, install: Path) -> int:
    """AirGrabber runs on a NAS or another computer (app/runs_on.py; contract 2026-12-31 §2): the app is opened, never a
    server, never the old window; no instance lock, no database. Never raises; 0 when it was handled."""
    if options.server:  # ServerStart, a server-kind shortcut, the server's own relaunch: nothing to start here
        log.info("AirGrabber runs elsewhere: no server started here")
        return 0
    if options.forge:  # the MediaForge icon, Explorer's menu: one process per file, kept cheap
        set_language(desktop_install.windows_language())  # its message box only
        runs_on.tell(t(runs_on.SORTED_ELSEWHERE_TEXT))
        return 0
    paths.ensure()
    configure_logging(paths)
    try:
        if options.play is not None:
            return _open_with(options.play, paths, install)
        # A start counts for the update guard only where the version before knows "elsewhere": going back to one
        # that doesn't would start a server here beside the other one.
        if update_guard.previous_has(install, Path("app") / "runs_on.py") and before_start(install, paths.databases):
            _relaunch(sys.argv[1:])  # this process still has the version it left loaded
            return 0
        if _apply_waiting_update(paths, install):
            _relaunch(sys.argv[1:])  # the new files open the app
            return 0
        desktop_install.swap_in(install)  # an app version waiting since an update: in place while it is closed
        arguments = ["--background"] if options.tray else []
        try:
            process = desktop_install.start_detached(
                [str(desktop_install.exe(install)), *arguments], install / desktop_install.DESKTOP_DIR
            )
        except OSError as exc:
            log.error("The desktop app couldn't be opened (%s)", type(exc).__name__)
            _show_fatal_error(paths)
            return 1
        log.info("Opened the desktop app (AirGrabber runs elsewhere)")
        if desktop_install.gives_up(process, install, paths.root, desktop_install.installed_version(install)):
            log.error("The desktop app ended with an error")
            _show_fatal_error(paths)
            return 1
        confirm_started(install, __version__)  # no server hello ever comes here: the app opened, that is the sign
        return 0
    except OSError as exc:
        log.error("AirGrabber couldn't be started (%s)", type(exc).__name__)
        return 1


def _apply_waiting_update(paths: AppPaths, install: Path) -> bool:
    """An update `--fetch-update` staged is swapped in now (nothing runs from this install: the instance lock is free and
    no player is open); True when it was. Never raises."""
    try:
        if not (install / update_guard.STAGING_DIR / "ready").is_file():
            return False
        lock = InstanceLock(data_dir=paths.root)
        if not lock.acquire():
            return False  # a copy runs: it applies the update when it closes
        try:
            if not ensure_requirements(paths):
                return False
            from app.services.install_info import ensure_uninstall_entry
            from app.services.updates import apply_staged

            version = apply_staged(install, databases=paths.databases)
            if version is not None:
                ensure_uninstall_entry(install, version)
            return version is not None
        finally:
            lock.release()
    except Exception as exc:
        log.error("Installing the fetched update failed (%s)", type(exc).__name__)
        return False


def _update_channel(paths: AppPaths, word: str) -> int:
    """`--update-channel beta|release` (install.ps1 -Beta, the Windows app): store which versions this copy gets (standard
    library only: app/update_channel.py). One result line and the exit code. Never raises."""
    log.info("=== AirGrabber: the choice of versions ===")
    try:
        from app import update_channel

        return update_channel.run(paths.root, _install_dir(), word)
    except Exception as exc:  # the type only
        log.error("Storing the choice of versions failed (%s)", type(exc).__name__)
        return 1


def _fetch_update(paths: AppPaths) -> int:
    """`--fetch-update` (the app on a PC whose AirGrabber runs elsewhere, once a day): check, stage, never apply
    (app/services/update_fetch.py). One result line and the exit code. Never raises."""
    log.info("=== AirGrabber: fetching the update ===")
    try:
        if not ensure_requirements(paths):
            return 1
        from app.services.update_fetch import run

        return run(paths, _install_dir())
    except Exception as exc:  # the type only: a message could hold a path or an address
        log.error("Fetching the update failed (%s)", type(exc).__name__)
        return 1


def _window_instead(paths: AppPaths, install: Path, version: str | None) -> int:
    """The desktop app doesn't work here: the old window, so a click never ends in nothing."""
    log.warning("The desktop app %s didn't get going: the old window instead", version or "?")
    if desktop_install.fall_back_to_window(install, paths.root, version):
        try:  # it takes over from the server, as any start that asks for the window
            desktop_install.start_detached([sys.executable, str(install / "main.py")], install)
            return 0
        except OSError as exc:
            log.error("The old window couldn't be started (%s)", type(exc).__name__)
    _show_fatal_error(paths)
    return 1


def _switch_to(choice: str, paths: AppPaths, install: Path) -> int:
    """`--switch-to window|app`: save the choice, then a plain start, which is the one chosen (the
    window takes over from a running server). Never raises."""
    paths.ensure()
    configure_logging(paths)
    if choice not in ("window", "app") or not desktop_install.present(install):
        log.warning("Switch: nothing to switch to")
        return 1
    window = choice == "window"
    if not desktop_install.choose_window(install, window):
        return 1
    if window:
        desktop_install.forget_app_mark(install)
        try:
            from app.services.phone import way_back

            asyncio.run(way_back.keep_tray())
        except Exception as exc:
            log.warning("Start with Windows couldn't be set to the tray (%s)", type(exc).__name__)
    else:
        _wait_until_closed(paths)
        desktop_install.swap_in(install)
    try:
        desktop_install.start_detached([sys.executable, str(install / "main.py")], install)
    except OSError as exc:
        log.error("AirGrabber couldn't be started (%s)", type(exc).__name__)
        return 1
    return 0


def _wait_until_closed(paths: AppPaths) -> None:
    """Until no AirGrabber holds the data folder (the window closing), SWITCH_WAIT_S at most."""
    deadline = time.monotonic() + SWITCH_WAIT_S
    while True:
        lock = InstanceLock(data_dir=paths.root)
        if lock.acquire():
            lock.release()
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(0.5)


def _start_with_windows(choice: str) -> int:
    """`--start-with-windows tray|server|off`: this copy's Start-with-Windows shortcut
    (app/services/startup.py). Stdlib only (no package check needed). Never raises; 0 when done,
    1 when not (an unknown choice included)."""
    log.info("=== AirGrabber: start with Windows %s ===", choice or "?")
    if choice not in ("tray", "server", "off"):
        log.warning("Start with Windows: unknown choice")
        return 1
    try:
        from app.services import startup

        asyncio.run(startup.set_enabled(choice != "off", server=choice == "server"))
    except Exception as exc:
        log.error("Start with Windows failed (%s)", type(exc).__name__)
        return 1
    return 0


def _moved_from_store(paths: AppPaths, source: str) -> int:
    """`--moved-from-store [SRC]`, started by the Store's Python (app/store_move.py) on the normal one:
    the packages are checked, the library comes over from the Store's private folder `SRC`, then this
    install's shortcuts start this Python. 0 when done, else store_move's EXIT_* code. Never raises."""
    log.info("=== AirGrabber: moved from the Microsoft Store's Python ===")
    if store_python():
        log.warning("This is the Store's Python: nothing to move to")
        return 1
    try:
        code = store_move.adopt(source or None, paths.root, _install_dir() / "requirements.txt")
        if code != store_move.EXIT_OK:
            return code
        try:
            from app.services import store_move_links

            asyncio.run(store_move_links.repoint(_install_dir(), store_move.runner_for(sys.executable)))
        except Exception as exc:  # the shortcuts are forwarded anyway: never undo the move
            log.warning("The shortcuts couldn't be pointed at the new Python (%s)", type(exc).__name__)
    except Exception as exc:
        log.error("Bringing the library over failed (%s)", type(exc).__name__)
        return 1
    return 0


def _fix_start_menu_shortcut_soon(loop: asyncio.AbstractEventLoop) -> None:
    """Once the loop runs, in the background: give this install's Start-menu shortcut AirGrabber's
    AppUserModelID if an older install left it without one (app/services/app_identity.py).

    A plain task on the loop, not app.ui.tasks.spawn: it is no UI work, so a failure must not
    reach the window; it logs its own failures and the done-callback logs anything unexpected.
    Like every task, tasks.cancel_all() stops it at exit.
    """
    from app.services.app_identity import ensure_start_menu_app_id

    def start() -> None:
        task = loop.create_task(ensure_start_menu_app_id(), name="start-menu-app-id")
        _background_tasks.add(task)
        task.add_done_callback(_background_done)

    loop.call_soon(start)  # nothing starts before the loop runs


def _background_done(task: asyncio.Task[Any]) -> None:
    _background_tasks.discard(task)
    if not task.cancelled() and (error := task.exception()) is not None:
        log.error("Background task %s failed", task.get_name(), exc_info=error)


def _install_dir() -> Path:
    return Path(__file__).resolve().parent


def _apply_staged_update(paths: AppPaths) -> None:
    """Swap in an update that was downloaded in the background, now that the app has shut down.

    Never raises: a failed update must not break closing (or restarting) AirGrabber.
    """
    try:
        # Third-party packages are importable by now (the package check passed earlier).
        from app.services.install_info import ensure_uninstall_entry
        from app.services.updates import apply_staged

        install_dir = _install_dir()
        # Logs what it did; None: nothing installed.
        version = apply_staged(install_dir, databases=paths.databases)
        if version is not None:
            ensure_uninstall_entry(install_dir, version)  # "Installed apps" shows the new version
    except Exception:
        log.exception("Installing the downloaded update failed")


def _stop_tray(window: MainWindow) -> None:
    """Remove the tray icon (also when restarting). Never raises."""
    try:
        window.tray.stop()
    except Exception:
        log.exception("Stopping the tray icon failed")


def _relaunch(args: Sequence[str] = ()) -> None:
    """Start a fresh copy (after an update), now that this one has released the database."""
    script = Path(__file__).resolve()
    log.info("Restarting")
    try:
        subprocess.Popen([sys.executable, str(script), *args], cwd=script.parent)
    except OSError:
        log.exception("Could not restart AirGrabber")


def _exit_if_stuck(
    code: int,
    *,
    threads: Callable[[], Sequence[threading.Thread]] = threading.enumerate,
    exit_now: Callable[[int], object] = os._exit,
) -> int:
    """`code`, once main() is done (the lock released, a restart started). A thread that is no
    daemon and still runs (a worker stuck on a share, say) would keep a hidden python process
    alive after Quit: then the log is closed, the output flushed, and the process ends at once
    with `code`. Called from `__main__` only, never in tests' own process (seams instead)."""
    me = threading.main_thread()
    stuck = [th for th in threads() if th is not me and not th.daemon and th.is_alive()]
    if not stuck:
        return code
    log.warning("%d thread(s) still running after shutdown; ending the process", len(stuck))
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.flush()
    exit_now(code)
    return code


def _show_fatal_error(paths: AppPaths) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "AirGrabber",
            t(
                "AirGrabber hit an unrecoverable error.\n\nDetails are in:\n{path}",
                path=paths.logs / "airgrabber.log",
            ),
        )
        root.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(_exit_if_stuck(main()))
