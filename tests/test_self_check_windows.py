"""The real ports of the check after an update (app/services/self_check_windows.py) over fakes: a PowerShell
that answers from a table, winget, the shortcut writer and temporary folders. Nothing here starts a program, writes the
registry or touches a real shortcut."""

from __future__ import annotations

import base64
import tempfile
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

from typing import Any
from unittest import mock

from app.models import QBittorrentInstallResult
from app.services import open_with, store_move_links
from app.services.install_info import UNINSTALL_KEY
from app.services.powershell import PowerShellResult
from app.services.self_check import DESKTOP, PROGRAMS, STARTUP, LinkLook, Outcome
from app.services.self_check_windows import VLC_COMMAND, WindowsPorts
from app.services.store_move_links import LinkFolders

from tests.forge.test_context_menu import DEV_COPY, INSTALLED, menu_of, old_mediaforge_menu, sources
from tests.forge.test_context_menu import FakeRegistry as MenuRegistry
from tests.test_install_info import FakeRegistry as InfoRegistry
from tests.on_windows import WINDOWS_ONLY
from tests.test_open_with import FakeRegistry as OpenWithRegistry

MAIN = INSTALLED
INSTALL = Path(r"C:\Users\Someone\AppData\Local\Programs\AirGrabber")


def answer(target: str, arguments: str) -> PowerShellResult:
    def line(tag: str, text: str) -> str:
        return tag + base64.b64encode(text.encode()).decode()

    return PowerShellResult(0, line("TARGET:", target) + "\n" + line("ARGUMENTS:", arguments) + "\n", "")


class Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.folders = LinkFolders(root / "Programs", root / "Desktop", root / "Startup")
        for one in (self.folders.programs, self.folders.desktop, self.folders.startup):
            assert one is not None
            one.mkdir()
        self.real_python = root / "pythonw.exe"
        self.real_python.write_text("x")
        self.reads: dict[str, PowerShellResult] = {}
        self.scripts: list[tuple[str, Mapping[str, str]]] = []
        self.winget_calls: list[tuple[str, Sequence[str]]] = []
        self.winget_code = 0
        self.winget_path: str | None = r"C:\Windows\winget.exe"
        self.settings: Any = SimpleNamespace(open_with_player=True)
        self.torrent_app: Any = SimpleNamespace()
        self.forge: Any = SimpleNamespace(services=None)

    async def powershell(self, script: str, env: Mapping[str, str]) -> PowerShellResult:
        self.scripts.append((script, env))
        link = env[store_move_links.LINK_ENV]
        if script == store_move_links.READ_SCRIPT:
            return self.reads.get(link, PowerShellResult(1, "", "boom"))
        return PowerShellResult(0, "", "")

    async def winget(self, exe: str, args: Sequence[str]) -> int:
        self.winget_calls.append((exe, args))
        return self.winget_code

    def ports(self) -> WindowsPorts:
        return WindowsPorts(
            lambda: self.settings, self.torrent_app, self.forge, install_dir=INSTALL, folders=self.folders,
            run=self.powershell, find_winget=lambda: self.winget_path, winget=self.winget,
        )

    def link(self, place: str) -> Path:
        folder = {PROGRAMS: self.folders.programs, DESKTOP: self.folders.desktop, STARTUP: self.folders.startup}[place]
        assert folder is not None
        return folder / "AirGrabber.lnk"

    def exists(self, place: str, *, target: str | None = None, arguments: str | None = None) -> None:
        self.link(place).write_text("lnk")
        self.reads[str(self.link(place))] = answer(
            target or str(self.real_python), arguments if arguments is not None else f'"{INSTALL / "main.py"}"'
        )


class LinkTests(Case):
    async def test_no_shortcut_is_absent(self) -> None:
        self.assertEqual(await self.ports().look_link(PROGRAMS), LinkLook.ABSENT)

    @WINDOWS_ONLY
    async def test_a_shortcut_that_starts_this_install_with_a_python_that_is_there_is_fine(self) -> None:
        self.exists(PROGRAMS)
        self.assertEqual(await self.ports().look_link(PROGRAMS), LinkLook.FINE)

    async def test_the_python_it_starts_is_gone_so_it_is_broken(self) -> None:
        self.exists(DESKTOP, target=r"C:\Gone\Python313\pythonw.exe")
        self.assertEqual(await self.ports().look_link(DESKTOP), LinkLook.BROKEN)

    async def test_another_installs_shortcut_is_not_ours_to_judge(self) -> None:
        self.exists(STARTUP, target=r"C:\Gone\pythonw.exe", arguments=r'"D:\Other\AirGrabber\main.py"')
        self.assertEqual(await self.ports().look_link(STARTUP), LinkLook.FINE)

    async def test_a_shortcut_to_another_program_is_not_ours_to_judge(self) -> None:
        self.exists(STARTUP, target=r"C:\Gone\something.exe")
        self.assertEqual(await self.ports().look_link(STARTUP), LinkLook.FINE)

    async def test_a_shortcut_that_cannot_be_read_is_unknown_not_broken(self) -> None:
        self.link(PROGRAMS).write_text("lnk")  # there, but PowerShell says no
        with self.assertRaises(OSError):
            await self.ports().look_link(PROGRAMS)

    @WINDOWS_ONLY
    async def test_repoint_writes_only_the_target(self) -> None:
        self.exists(DESKTOP, target=r"C:\Gone\pythonw.exe")
        self.assertTrue(await self.ports().repoint_link(DESKTOP))
        script, env = self.scripts[-1]
        self.assertEqual(script, store_move_links.WRITE_SCRIPT)
        self.assertEqual(env[store_move_links.LINK_ENV], str(self.link(DESKTOP)))
        self.assertTrue(env[store_move_links.TARGET_ENV].lower().endswith(("pythonw.exe", "python.exe")))

    async def test_a_shortcut_that_is_not_there_is_looked_at_and_nothing_is_run_or_written(self) -> None:
        for place in (PROGRAMS, DESKTOP, STARTUP):
            self.assertEqual(await self.ports().look_link(place), LinkLook.ABSENT)
        self.assertEqual(self.scripts, [])  # no PowerShell, no write
        self.assertFalse(hasattr(self.ports(), "make_start_menu_link"))
        self.assertEqual([path for path in self.folders.programs.iterdir()], [])  # type: ignore[union-attr]

    async def test_a_place_windows_does_not_name_is_absent(self) -> None:
        ports = WindowsPorts(
            lambda: self.settings, self.torrent_app, self.forge, install_dir=INSTALL,
            folders=LinkFolders(None, None, None), run=self.powershell,
        )
        self.assertEqual(await ports.look_link(PROGRAMS), LinkLook.ABSENT)
        self.assertFalse(await ports.repoint_link(PROGRAMS))


class WingetTests(Case):
    async def test_vlc_is_installed_the_way_install_ps1_does(self) -> None:
        self.assertEqual(await self.ports().install_vlc(), Outcome.DONE)
        ((exe, args),) = self.winget_calls
        self.assertEqual(exe, r"C:\Windows\winget.exe")
        self.assertEqual(list(args), list(VLC_COMMAND))
        for word in ("VideoLAN.VLC", "--architecture", "x64", "--silent", "--exact", "--accept-package-agreements"):
            self.assertIn(word, args)

    async def test_no_winget_says_so_and_runs_nothing(self) -> None:
        self.winget_path = None
        self.assertEqual(await self.ports().install_vlc(), Outcome.NO_WINGET)
        self.assertEqual(self.winget_calls, [])

    async def test_winget_that_cannot_start_is_no_winget(self) -> None:
        async def boom(exe: str, args: Sequence[str]) -> int:
            raise OSError("x")

        ports = WindowsPorts(
            lambda: self.settings, self.torrent_app, self.forge, install_dir=INSTALL, folders=self.folders,
            run=self.powershell, find_winget=lambda: "w.exe", winget=boom,
        )
        self.assertEqual(await ports.install_vlc(), Outcome.NO_WINGET)

    async def test_windows_saying_no_to_the_permission_prompt_is_declined(self) -> None:
        from app.services.torrent_app import _DECLINED_CODES

        self.winget_code = next(iter(_DECLINED_CODES))
        self.assertEqual(await self.ports().install_vlc(), Outcome.DECLINED)

    async def test_any_other_failure_is_failed(self) -> None:
        self.winget_code = 1
        self.assertEqual(await self.ports().install_vlc(), Outcome.FAILED)

    async def test_the_logs_hold_an_exit_code_never_a_path(self) -> None:
        with self.assertLogs("app.services.self_check_windows", "INFO") as logs:
            await self.ports().install_vlc()
        text = "\n".join(logs.output)
        self.assertIn("exit code", text)
        self.assertNotIn("winget.exe", text)


class QBittorrentTests(Case):
    async def test_ours_only_when_settings_say_airgrabbers_own(self) -> None:
        from app.models import RemoteKind, Settings

        mine = Settings(remote_kind=RemoteKind.QBITTORRENT, remote_url="http://127.0.0.1:8081", remote_username="airgrabber")
        self.settings = mine
        self.assertTrue(self.ports().qbittorrent_expected())
        other = Settings(remote_kind=RemoteKind.QBITTORRENT, remote_url="http://nas:8080", remote_username="someone")
        self.settings = other
        self.assertFalse(self.ports().qbittorrent_expected())

    async def test_repair_is_the_ordinary_reinstall_never_the_clean_start(self) -> None:
        asked: list[bool] = []

        async def reinstall(*, clean: bool) -> QBittorrentInstallResult:
            asked.append(clean)
            return QBittorrentInstallResult.INSTALLED

        self.torrent_app = SimpleNamespace(reinstall_qbittorrent=reinstall)
        self.assertEqual(await self.ports().reinstall_qbittorrent(), Outcome.DONE)
        self.assertEqual(asked, [False])

    async def test_each_result_has_its_outcome(self) -> None:
        results = {
            QBittorrentInstallResult.NOT_LINKED: Outcome.DONE,
            QBittorrentInstallResult.DECLINED: Outcome.DECLINED,
            QBittorrentInstallResult.NO_WINGET: Outcome.NO_WINGET,
            QBittorrentInstallResult.OFFLINE: Outcome.FAILED,
            QBittorrentInstallResult.RUNNING: Outcome.FAILED,
        }
        for result, outcome in results.items():

            async def reinstall(*, clean: bool, result: QBittorrentInstallResult = result) -> QBittorrentInstallResult:
                return result

            self.torrent_app = SimpleNamespace(reinstall_qbittorrent=reinstall)
            self.assertEqual(await self.ports().reinstall_qbittorrent(), outcome, result)


class RegistryTests(Case):
    def ports_with(self, **registries: object) -> WindowsPorts:
        return WindowsPorts(
            lambda: self.settings, self.torrent_app, self.forge, install_dir=INSTALL, folders=self.folders,
            run=self.powershell, **registries,  # type: ignore[arg-type]
        )

    async def test_the_installed_apps_entry_is_written_when_it_was_missing(self) -> None:
        registry = InfoRegistry()
        ports = self.ports_with(uninstall_registry=registry)
        self.assertTrue(await ports.uninstall_entry())
        self.assertIn(UNINSTALL_KEY, registry.keys)
        self.assertFalse(await ports.uninstall_entry())  # there now: nothing to repair

    async def test_open_with_that_is_switched_off_is_left_alone(self) -> None:
        self.settings = SimpleNamespace(open_with_player=False)
        registry = OpenWithRegistry()
        self.assertFalse(await self.ports_with(open_with_registry=registry).refresh_open_with())
        self.assertEqual(registry.keys, {})

    async def test_open_with_that_is_on_and_gone_is_written_again_once(self) -> None:
        registry = OpenWithRegistry()
        ports = self.ports_with(open_with_registry=registry, main_py=MAIN)
        self.assertTrue(await ports.refresh_open_with())
        self.assertIn(open_with.COMMAND_KEY.casefold(), registry.keys)
        self.assertFalse(await ports.refresh_open_with())  # as it should be: nothing changed

    async def test_another_copys_open_with_is_left_alone(self) -> None:
        registry = OpenWithRegistry()
        registry.write(open_with.COMMAND_KEY, {"": r'"C:\Other\pythonw.exe" "D:\Other\main.py" --play "%1"'})
        before = {key: dict(values) for key, values in registry.keys.items()}
        self.assertFalse(await self.ports_with(open_with_registry=registry, main_py=MAIN).refresh_open_with())
        self.assertEqual(registry.keys, before)

    async def test_open_with_on_the_stores_python_is_left_alone(self) -> None:
        registry = OpenWithRegistry()
        with mock.patch.object(open_with, "can_write", lambda: False):
            self.assertFalse(await self.ports_with(open_with_registry=registry, main_py=MAIN).refresh_open_with())
        self.assertEqual(registry.keys, {})

    async def test_the_menu_without_mediaforge_running_is_left_alone(self) -> None:
        registry = MenuRegistry()
        registry.put(menu_of(MAIN, python=r"C:\Old\pythonw.exe"))
        self.assertFalse(await self.ports_with(menu_registry=registry, main_py=MAIN).refresh_menu())

    async def test_a_stale_menu_is_not_even_tried_while_mediaforge_is_not_running(self) -> None:
        registry = MenuRegistry()
        registry.put(menu_of(MAIN, python=r"C:\\Old\\pythonw.exe"))
        before = {key: dict(values) for key, values in registry.keys.items()}
        with self.assertNoLogs("app.forge.context_menu"):
            self.assertFalse(await self.ports_with(menu_registry=registry, main_py=MAIN).refresh_menu())
        self.assertEqual(registry.keys, before)

    async def test_a_menu_whose_python_moved_is_written_again(self) -> None:
        registry = MenuRegistry()
        registry.put(menu_of(MAIN, python=r"C:\Old\pythonw.exe"))
        self.forge = SimpleNamespace(services=sources(["Auto"], []))
        ports = self.ports_with(menu_registry=registry, main_py=MAIN)
        self.assertTrue(await ports.refresh_menu())
        self.assertFalse(await ports.refresh_menu())  # now it starts this Python: nothing to repair

    async def test_a_menu_that_is_off_is_left_alone(self) -> None:
        registry = MenuRegistry()
        self.forge = SimpleNamespace(services=sources(["Auto"], []))
        self.assertFalse(await self.ports_with(menu_registry=registry, main_py=MAIN).refresh_menu())

    async def test_another_copys_menu_is_left_alone(self) -> None:
        registry = MenuRegistry()
        registry.put(menu_of(DEV_COPY))
        self.forge = SimpleNamespace(services=sources(["Auto"], []))
        self.assertFalse(await self.ports_with(menu_registry=registry, main_py=MAIN).refresh_menu())

    async def test_the_old_mediaforges_menu_is_left_alone(self) -> None:
        registry = MenuRegistry()
        registry.put(old_mediaforge_menu())
        self.forge = SimpleNamespace(services=sources(["Auto"], []))
        self.assertFalse(await self.ports_with(menu_registry=registry, main_py=MAIN).refresh_menu())


if __name__ == "__main__":
    unittest.main()
