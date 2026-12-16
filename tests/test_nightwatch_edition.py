"""The owner's test copy (`nightwatch.edition` beside main.py): its own names, and none of the real
install's shared Windows entries written. The registry is a mock throughout, so a missing guard
fails a test instead of touching this PC."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app import identity
from app.forge import context_menu
from app.forge import shortcut as forge_shortcut
from app.models import QBittorrentInstallResult, QBittorrentSetupResult
from app.services import (
    app_identity,
    desktop_app,
    install_info,
    open_with,
    qbittorrent_setup,
    startup,
    torrent_app,
)
from app.services.qbittorrent import QBittorrentClient
from app.services.remote import RemoteError
from app.services.updates import UpdateError, UpdateService
from app.services.phone.service import FINDER_PORTS

REPO = Path(__file__).resolve().parents[1]

_NAMES_SCRIPT = """
import json, os
from app import config, desktop_install, identity, single_instance
from app.player_host import file_subtitles, handover
from app.player_host.__main__ import data_folder
from app.services import desktop_app
from app.services.away import tailscale_app
from app.services.phone import play_links, server, this_pc
print(json.dumps({
    "data": str(config.AppPaths.default().root),
    "registry": [desktop_install.REGISTRY_KEY, desktop_app.REGISTRY_KEY,
                 handover.REGISTRY_KEY, this_pc.REGISTRY_KEY],
    "mutex": [single_instance.MUTEX_NAME, single_instance.SHOW_EVENT_NAME,
              single_instance.SHOWN_EVENT_NAME, single_instance.FORGE_EVENT_NAME],
    "pipe": handover.PIPE_PREFIX,
    "this_pc": [this_pc.FOLDER_NAME, str(file_subtitles.THIS_PC_FILE.parent)],
    "app_ids": [identity.APP_USER_MODEL_ID, identity.PLAYER_APP_USER_MODEL_ID],
    "ports": [list(server.PORTS), list(play_links.PLAY_PORTS)],
    "player_data": data_folder().name,
    "firewall": tailscale_app.RULE_NAME,
}))
"""


def names_of(marker: bool, data_dir: str | None = None) -> tuple[dict[str, Any], Path]:
    """The names a copy of the install gives itself, in a process of its own."""
    with tempfile.TemporaryDirectory() as temp:
        install = Path(temp, "install")
        shutil.copytree(
            REPO / "app", install / "app", ignore=shutil.ignore_patterns("__pycache__", "assets")
        )
        if marker:
            (install / identity.EDITION_FILE).write_text("", encoding="utf-8")
        local = Path(temp, "local")
        env = {k: v for k, v in os.environ.items()
               if k not in ("AIRGRABBER_DATA_DIR", "PYTHONPATH")}
        env["LOCALAPPDATA"] = env["XDG_DATA_HOME"] = str(local)
        if data_dir is not None:
            env["AIRGRABBER_DATA_DIR"] = data_dir
        done = subprocess.run(
            [sys.executable, "-c", _NAMES_SCRIPT], cwd=install, env=env,
            capture_output=True, text=True, timeout=120, check=False,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr[-2000:])
        return json.loads(done.stdout.strip().splitlines()[-1]), local


class NamesTests(unittest.TestCase):
    def test_without_the_marker_nothing_changes(self) -> None:
        said, local = names_of(marker=False)
        self.assertEqual(Path(said["data"]), local / "AirGrabber")
        self.assertEqual(set(said["registry"]), {r"Software\AirGrabber"})
        self.assertEqual(
            said["mutex"],
            ["Local\\AirGrabber", "Local\\AirGrabber-show", "Local\\AirGrabber-shown",
             "Local\\AirGrabber-forge"],
        )
        self.assertEqual(said["pipe"], "\\\\.\\pipe\\AirGrabber.Desktop.")
        self.assertEqual(said["this_pc"], ["AirGrabber", "AirGrabber"])
        self.assertEqual(
            said["app_ids"], ["drunkgummyboy.AirGrabber", "drunkgummyboy.AirGrabber.Player"]
        )
        self.assertEqual(said["ports"], [[58760, 47760, 0], [58762, 47762, 0]])
        self.assertEqual(said["player_data"], "AirGrabber Player")
        self.assertEqual(said["firewall"], "AirGrabber phone connection (Tailscale only)")

    def test_the_marker_gives_every_name_of_its_own(self) -> None:
        said, local = names_of(marker=True)
        self.assertEqual(Path(said["data"]), local / "AirGrabber Nightwatch")
        self.assertEqual(set(said["registry"]), {r"Software\AirGrabber Nightwatch"})
        self.assertEqual(
            said["mutex"],
            ["Local\\AirGrabber Nightwatch", "Local\\AirGrabber Nightwatch-show",
             "Local\\AirGrabber Nightwatch-shown", "Local\\AirGrabber Nightwatch-forge"],
        )
        self.assertEqual(said["pipe"], "\\\\.\\pipe\\AirGrabber Nightwatch.Desktop.")
        self.assertEqual(said["this_pc"], ["AirGrabber Nightwatch", "AirGrabber Nightwatch"])
        self.assertEqual(
            said["app_ids"],
            ["drunkgummyboy.AirGrabber.Nightwatch", "drunkgummyboy.AirGrabber.Nightwatch.Player"],
        )
        self.assertEqual(said["ports"], [[58770, 47770, 0], [58772, 47772, 0]])
        self.assertEqual(said["player_data"], "AirGrabber Nightwatch Player")
        self.assertEqual(
            said["firewall"], "AirGrabber Nightwatch phone connection (Tailscale only)"
        )

    def test_the_data_folder_variable_still_wins(self) -> None:
        said, _local = names_of(marker=True, data_dir=str(Path(tempfile.gettempdir(), "chosen")))
        self.assertEqual(Path(said["data"]).name, "chosen")


class GuardTests(unittest.IsolatedAsyncioTestCase):
    """In the test copy, each writer of something the real install shares does nothing."""

    def setUp(self) -> None:
        self.winreg = mock.MagicMock()
        for patch in (
            mock.patch.object(identity, "TEST_COPY", True),
            mock.patch.dict(sys.modules, {"winreg": self.winreg}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)

    def refused(self, module: Any, function: str, call: Any) -> None:
        with mock.patch.object(module, function) as low, self.assertRaises(OSError):
            call()
        low.assert_not_called()

    def test_open_with(self) -> None:
        registry = open_with.WindowsRegistry()
        self.refused(open_with, "_write_key", lambda: registry.write("k", {"": "v"}))
        self.refused(open_with, "_delete_tree", lambda: registry.delete_tree("k"))
        self.refused(open_with, "_delete_value", lambda: registry.delete_value("k", "n"))

    async def test_open_with_is_not_even_tried(self) -> None:
        with mock.patch.object(open_with, "refresh") as refresh:
            await open_with.apply(True)
        refresh.assert_not_called()

    def test_the_right_click_menu(self) -> None:
        registry = context_menu.WindowsRegistry()
        self.refused(context_menu, "_write_key", lambda: registry.write("k", {"": "v"}))
        self.refused(context_menu, "_delete_tree", lambda: registry.delete_tree("k"))

    def test_the_torrent_links(self) -> None:
        with self.assertRaises(OSError):
            torrent_app._write_user_class("magnet", "", "x")
        self.assertEqual(self.winreg.method_calls, [])

    def test_qbittorrents_settings_file(self) -> None:
        setup = qbittorrent_setup.QBittorrentSetup(
            self.temp / "qBittorrent.ini", running=lambda: False, theme=None
        )
        self.assertIs(setup.set_up(), QBittorrentSetupResult.FAILED)
        self.assertIs(setup.set_save_path("x"), QBittorrentSetupResult.FAILED)
        self.assertFalse(setup.path.exists())

    def test_qbittorrents_folders_are_never_set_aside(self) -> None:
        folder = self.temp / "qBittorrent"
        folder.mkdir()
        with self.assertRaises(OSError):
            qbittorrent_setup.set_aside((folder,), "now")
        self.assertTrue(folder.is_dir())

    async def test_qbittorrent_is_never_reinstalled(self) -> None:
        with mock.patch.object(torrent_app, "_run_winget") as winget:
            result = await torrent_app.reinstall_qbittorrent()
        winget.assert_not_called()
        self.assertIs(result, QBittorrentInstallResult.FAILED)

    async def test_qbittorrents_web_ui_preferences(self) -> None:
        client = QBittorrentClient.__new__(QBittorrentClient)
        with mock.patch.object(QBittorrentClient, "_call") as call, self.assertRaises(RemoteError):
            await client.set_save_path("x")
        call.assert_not_called()

    async def test_start_with_windows(self) -> None:
        folder = self.temp / "Startup"
        folder.mkdir()
        (folder / startup.SHORTCUT_NAME).write_text("the real one's", encoding="utf-8")
        self.assertFalse(startup.is_enabled(startup_dir=folder))
        for on in (True, False):
            with self.assertRaises(startup.StartupError):
                await startup.set_enabled(on, startup_dir=folder, write=mock.AsyncMock())
        self.assertEqual(
            (folder / startup.SHORTCUT_NAME).read_text(encoding="utf-8"), "the real one's"
        )

    async def test_the_start_menu(self) -> None:
        run = mock.AsyncMock()
        self.assertIs(
            await app_identity.ensure_start_menu_app_id(
                install_dir=self.temp, programs_dir=self.temp, run=run
            ),
            app_identity.Outcome.TEST_COPY,
        )
        self.assertIs(
            await forge_shortcut.ensure_start_menu_shortcut(
                install_dir=self.temp, programs_dir=self.temp,
                marker=self.temp / "marker", run=run,
            ),
            forge_shortcut.Outcome.TEST_COPY,
        )
        run.assert_not_called()

    def test_installed_apps(self) -> None:
        registry = mock.Mock()
        install_info.ensure_uninstall_entry(self.temp, "9.9.9", registry=registry)
        self.assertEqual(registry.method_calls, [])

    async def test_it_never_updates_itself(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(500))
        ) as http:
            updates = UpdateService(http, install_dir=self.temp)
            self.assertFalse(updates.installable)
            with self.assertRaises(UpdateError):
                await updates.install()

    def test_it_never_fetches_a_desktop_app(self) -> None:
        (self.temp / "app").mkdir()
        (self.temp / "app" / "desktop_release.json").write_text(
            json.dumps({"version": "9.9.9", "file": "a.zip", "size": 1, "sha256": "0" * 64}),
            encoding="utf-8",
        )
        self.assertIsNone(desktop_app.installed_release(self.temp))
        with mock.patch.object(identity, "TEST_COPY", False):
            self.assertIsNotNone(desktop_app.installed_release(self.temp))


@unittest.skipUnless(sys.platform == "win32", "uninstall.ps1 is Windows PowerShell")
class UninstallerTests(unittest.TestCase):
    """uninstall.ps1 in the test copy would remove the real data and shortcuts: it refuses."""

    def test_the_uninstaller_leaves_the_test_copy_alone(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            install = Path(temp, "install")
            (install / "app").mkdir(parents=True)
            shutil.copy(REPO / "app" / "uninstall.ps1", install / "app" / "uninstall.ps1")
            (install / "main.py").write_text("", encoding="utf-8")
            (install / identity.EDITION_FILE).write_text("", encoding="utf-8")
            env = {**os.environ, "LOCALAPPDATA": temp, "APPDATA": temp,
                   "AIRGRABBER_DATA_DIR": str(Path(temp, "data"))}
            done = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(install / "app" / "uninstall.ps1"), "-Quiet"],
                env=env, capture_output=True, text=True, timeout=120, check=False,
            )
            self.assertIn("test copy", done.stdout)
            self.assertTrue((install / "main.py").is_file())


class FinderPortTests(unittest.TestCase):
    def test_the_test_copys_finder_never_wants_the_real_ones_ports(self) -> None:
        # Sharing them, the copy's finder couldn't start beside a running AirGrabber (OSError 10048).
        real, copy = identity.names(False), identity.names(True)
        self.assertEqual(real.finder_ports, (58761, 47761))
        self.assertEqual(copy.finder_ports, (58771, 47771))
        for name in ("phone_ports", "play_ports", "finder_ports"):
            with self.subTest(name=name):
                self.assertFalse(set(getattr(real, name)) & set(getattr(copy, name)) - {0})

    def test_the_finder_listens_on_the_editions_ports(self) -> None:
        self.assertEqual(FINDER_PORTS, identity.NAMES.finder_ports)


if __name__ == "__main__":
    unittest.main()
