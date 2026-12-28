"""The real ports of the check after an update (app/services/self_check.py): what is looked at and written on a Windows PC.

Every look and every write already has a home: VLC is `vlc_lookup`'s 64-bit folder (not the python-vlc binding: that is not
winget's to bring), the install command is install.ps1's (`winget install --id VideoLAN.VLC --exact --source winget
--architecture x64 --silent …`), qBittorrent is `QBittorrentLinker`'s and `TorrentAppService.reinstall_qbittorrent(clean=False)`,
the shortcuts are `store_move_links`' PowerShell read / write of the target (only the target, as that move does) and
"Installed apps" is `install_info`, "Open with" and
the right-click menu are their own `refresh`. winget is found over PATH's absolute entries only and run from the system
folder (`store_move.real_winget`). Logs: states and exit codes only, never a path, a command line or winget's own words.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from app import identity, store_move, vlc_lookup
from app.models import QBittorrentInstallResult, Settings
from app.services import install_info, open_with, startup, store_move_links
from app.services.app_identity import starts_this_install
from app.services.powershell import PowerShellRunner, helper_env, run_powershell
from app.services.qbittorrent_local import set_up_by_airgrabber
from app.services.self_check import DESKTOP, PROGRAMS, STARTUP, LinkLook, Outcome
from app.services.torrent_app import QBittorrentLinker, install_problem

if TYPE_CHECKING:
    from app.forge.context_menu import MenuRegistry
    from app.forge.runtime import ForgeRuntime
    from app.services.torrent_app import TorrentAppService

log = logging.getLogger(__name__)

VLC_COMMAND = (
    "install", "--id", "VideoLAN.VLC", "--exact", "--source", "winget", "--architecture", "x64", "--silent",
    "--accept-package-agreements", "--accept-source-agreements",
)
LINK_NAME = "AirGrabber.lnk"
PYTHONS = frozenset({"python.exe", "pythonw.exe"})  # what a shortcut of this install starts


async def run_winget(winget: str, arguments: Sequence[str]) -> int:
    """winget's exit code (-1: it never gave one); its output is thrown away, never read or logged."""
    process = await asyncio.create_subprocess_exec(
        winget, *arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        cwd=os.environ.get("SystemRoot") or None, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        await process.wait()
    except asyncio.CancelledError:
        process.kill()
        raise
    return process.returncode if process.returncode is not None else -1


def _pythonw() -> str:
    """The pythonw.exe beside this Python (as install.ps1's shortcuts), else this Python."""
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    return str(windowless if windowless.is_file() else python)


class WindowsPorts:
    def __init__(
        self,
        settings: Callable[[], Settings],
        torrent_app: TorrentAppService,
        forge: ForgeRuntime,
        *,
        install_dir: Path = startup.INSTALL_DIR,
        folders: store_move_links.LinkFolders | None = None,
        run: PowerShellRunner | None = None,
        find_winget: Callable[[], str | None] = store_move.real_winget,
        winget: Callable[[str, Sequence[str]], Awaitable[int]] = run_winget,
        uninstall_registry: install_info.Registry | None = None,
        open_with_registry: open_with.Registry | None = None,
        menu_registry: MenuRegistry | None = None,
        main_py: Path | None = None,
    ) -> None:
        self._settings = settings
        self._torrent_app = torrent_app
        self._forge = forge
        self._dir = install_dir
        self._folders = folders
        self._run = run or run_powershell
        self._find_winget = find_winget
        self._winget = winget
        self._uninstall_registry = uninstall_registry
        self._open_with_registry = open_with_registry
        self._menu_registry = menu_registry
        self._main_py = main_py

    # -- VLC --------------------------------------------------------------------------------------------------------

    async def vlc_present(self) -> bool:
        return await asyncio.to_thread(lambda: vlc_lookup.engine_problem(has_binding=lambda: True) is None)

    async def install_vlc(self) -> Outcome:
        winget = await asyncio.to_thread(self._find_winget)
        if winget is None:
            return Outcome.NO_WINGET
        try:
            code = await self._winget(winget, VLC_COMMAND)
        except OSError as exc:
            log.info("Self check: winget couldn't start (%s)", type(exc).__name__)
            return Outcome.NO_WINGET
        log.info("Self check: winget exit code %s (VLC)", code)
        problem = install_problem(code)
        if problem is None:
            return Outcome.DONE
        return Outcome.DECLINED if problem is QBittorrentInstallResult.DECLINED else Outcome.FAILED

    # -- qBittorrent ---------------------------------------------------------------------------------------------

    def qbittorrent_expected(self) -> bool:
        """Settings point at AirGrabber's own qBittorrent on this PC: a NAS, another PC or a program of the person's own
        is never this check's."""
        return set_up_by_airgrabber(self._settings())

    async def qbittorrent_present(self) -> bool:
        return await asyncio.to_thread(lambda: QBittorrentLinker().installed_executable() is not None)

    async def reinstall_qbittorrent(self) -> Outcome:
        result = await self._torrent_app.reinstall_qbittorrent(clean=False)  # never its clean start
        log.info("Self check: qBittorrent reinstall: %s", result.value)
        if result in (QBittorrentInstallResult.INSTALLED, QBittorrentInstallResult.NOT_LINKED):
            return Outcome.DONE
        if result is QBittorrentInstallResult.DECLINED:
            return Outcome.DECLINED
        if result is QBittorrentInstallResult.NO_WINGET:
            return Outcome.NO_WINGET
        return Outcome.FAILED

    # -- shortcuts -------------------------------------------------------------------------------------------------

    def _link(self, place: str) -> Path | None:
        folders = self._folders if self._folders is not None else store_move_links.default_folders()
        folder = {PROGRAMS: folders.programs, DESKTOP: folders.desktop, STARTUP: folders.startup}[place]
        return folder / LINK_NAME if folder is not None else None

    async def look_link(self, place: str) -> LinkLook:
        link = self._link(place)
        if link is None or not await asyncio.to_thread(link.is_file):
            return LinkLook.ABSENT
        env: Mapping[str, str] = {**helper_env(), store_move_links.LINK_ENV: str(link)}
        result = await self._run(store_move_links.READ_SCRIPT, env)
        read = store_move_links.parse_read_output(result.stdout) if result.returncode == 0 else None
        if read is None:
            raise OSError("unreadable")  # unknown: left as it was
        target, arguments = read
        if not starts_this_install(arguments, self._dir) or PureWindowsPath(target).name.casefold() not in PYTHONS:
            return LinkLook.FINE  # another copy's or program's: not ours to judge
        exists = await asyncio.to_thread(os.path.isfile, target) if PureWindowsPath(target).is_absolute() else False
        return LinkLook.FINE if exists else LinkLook.BROKEN

    async def repoint_link(self, place: str) -> bool:
        link = self._link(place)
        if link is None:
            return False
        env = {**helper_env(), store_move_links.LINK_ENV: str(link), store_move_links.TARGET_ENV: _pythonw()}
        written = await self._run(store_move_links.WRITE_SCRIPT, env)
        return written.returncode == 0

    # -- the registry ------------------------------------------------------------------------------------------------

    async def uninstall_entry(self) -> bool:
        from app import __version__

        registry = self._uninstall_registry or install_info.WindowsRegistry()

        def ensure() -> bool:
            before = registry.read(install_info.UNINSTALL_KEY)
            install_info.ensure_uninstall_entry(self._dir, __version__, registry=registry)
            return before is None and registry.read(install_info.UNINSTALL_KEY) is not None

        return await asyncio.to_thread(ensure)

    async def refresh_open_with(self) -> bool:
        """Switched on in Settings: `open_with.refresh` writes this copy's registration where it differs (another copy's is
        left alone by it; switched off, nothing is written)."""
        if not self._settings().open_with_player or not open_with.can_write():
            return False
        registry = self._open_with_registry
        main_py = self._main_py

        def refresh() -> bool:
            if main_py is None:
                return open_with.refresh(True, registry, name=identity.PLAYER_FULL_NAME)
            return open_with.refresh(True, registry, name=identity.PLAYER_FULL_NAME, main_py=main_py)

        return await asyncio.to_thread(refresh)

    async def refresh_menu(self) -> bool:
        """The right-click menu is this copy's and its Python moved: written again (off, another copy's or the old
        MediaForge's: left alone). Only while MediaForge runs (its presets are what the menu lists)."""
        from app.forge import context_menu

        services = self._forge.services
        if services is None:
            return False
        main_py = self._main_py or context_menu.MAIN_PY
        look = await asyncio.to_thread(context_menu.menu_state, self._menu_registry, main_py=main_py)
        if look is not context_menu.MenuState.STALE:
            return False
        return await context_menu.refresh_from(services, self._menu_registry, main_py=main_py)
