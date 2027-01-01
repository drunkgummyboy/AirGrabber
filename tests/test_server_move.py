"""Settings → Updates & backup → "Move to a server…" (app/services/server_move.py,
app/ui/server_move_dialog.py): the file's exact names and manifest, the copy without this PC's
Plex settings (the live database untouched), the phone files only as a pair, posters only when
asked, no usable pair refused, logs without paths, the suggested folders, the client-only
switch skipping the start's background work, the dialog and its Settings box.

Temporary data folders, real SQLite files, fake settings; nothing of this PC's is read."""

from __future__ import annotations

import asyncio
import gc
import inspect
import json
import logging
import sqlite3
import tempfile
import tkinter as tk
import unittest
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import customtkinter as ctk
import httpx

from app import __version__
from app.config import AppPaths
from app.models import Settings
from app.services import Services, SettingsService
from app.services import server_move as server_move_module
from app.services.backup import MACHINE_FIELDS
from app.services.playback import LibraryFolders
from app.services.server_move import (
    ServerMoveError,
    ServerMoveService,
    bundle_name,
    make_bundle,
    suggested_folders,
)
from app.services.server_paths import PathPair
from app.ui.server_move_dialog import (
    CLIENT_ONLY_SWITCH,
    DONE_HEADING,
    MAKE_BUTTON,
    ServerMoveDialog,
)
from app.ui.settings_dialog import (
    BACKGROUND_WORK_SWITCH,
    SERVER_MOVE_BUTTON,
    SERVER_MOVE_TITLE,
    SettingsDialog,
)
from app.ui.settings_pages_registry import PAGE_UPDATES
from tests.test_backup_dialog import FakeProwlarr, FakeRepository, FakeShortcut, buttons, texts

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
TOKEN = "secret-plex-token-0123456789"
PAIRS = [PathPair("\\\\nas\\video\\series", "/media/series")]


def make_database(path: Path, rows: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT")
        db.executemany(
            "INSERT INTO settings VALUES (?, ?)",
            [(key, json.dumps(value)) for key, value in rows.items()],
        )
        db.commit()
    finally:
        db.close()


def keys(path: Path) -> set[str]:
    db = sqlite3.connect(path)
    try:
        return {row[0] for row in db.execute("SELECT key FROM settings")}
    finally:
        db.close()


SETTINGS_ROWS = {
    "tmdb_api_key": "tmdb",
    "plex_token": TOKEN,
    "plex_server_name": "Living room",
    "plex_client_id": "abc",
    "client_only": True,
    "language": "nl",
}


class BundleCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.paths = AppPaths(Path(tmp.name) / "data")
        self.paths.root.mkdir()
        make_database(self.paths.database, SETTINGS_ROWS)
        forge = self.paths.forge / "forge.db"
        forge.parent.mkdir()
        db = sqlite3.connect(forge)
        db.execute("CREATE TABLE rules (id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO rules VALUES (1)")
        db.commit()
        db.close()

    def phone(self, *names: str) -> None:
        folder = self.paths.root / "phone"
        folder.mkdir(exist_ok=True)
        for name in names:
            (folder / name).write_text(f"-- {name} --", encoding="utf-8")

    def posters(self) -> None:
        (self.paths.posters / "plex").mkdir(parents=True)
        (self.paths.posters / "a.jpg").write_bytes(b"a")
        (self.paths.posters / "plex" / "b.jpg").write_bytes(b"b")

    async def make(self, *, posters: bool = False, pairs: Any = PAIRS) -> Path:
        return await make_bundle(self.paths, pairs, posters=posters, clock=lambda: NOW)

    @staticmethod
    def names(path: Path) -> set[str]:
        with zipfile.ZipFile(path) as bundle:
            return set(bundle.namelist())


class BundleTests(BundleCase):
    async def test_the_files_exact_names(self) -> None:
        self.phone("certificate.pem", "key.pem")
        self.posters()
        path = await self.make(posters=True)
        self.assertEqual(path, self.paths.root / bundle_name(NOW))
        self.assertRegex(path.name, r"^server-move-\d{4}-\d{2}-\d{2}\.zip$")
        self.assertEqual(
            self.names(path),
            {
                "manifest.json",
                "databases/airgrabber.db",
                "databases/forge.db",
                "phone/certificate.pem",
                "phone/key.pem",
                "posters/a.jpg",
                "posters/plex/b.jpg",
            },
        )
        # Written as .part first, then put in place: no .part left behind.
        self.assertEqual(
            [p.name for p in self.paths.root.iterdir() if p.name.startswith("server-move-")],
            [path.name],
        )

    async def test_the_daily_backups_and_damaged_files_never_travel(self) -> None:
        # They hold keys and passwords of this PC (app/db_guard.py): only this PC's folder.
        backups = self.paths.root / "backups"
        backups.mkdir()
        (backups / "airgrabber-2026-12-18.db").write_bytes(b"backup")
        (self.paths.root / "airgrabber.db.damaged-20261218").write_bytes(b"damaged")
        (self.paths.root / "airgrabber.db-wal.stray-20261218").write_bytes(b"stray")
        names = self.names(await self.make())
        self.assertEqual(names, {"manifest.json", "databases/airgrabber.db", "databases/forge.db"})

    async def test_the_manifest(self) -> None:
        pairs = [
            PathPair(" \\\\nas\\video\\series ", "/media/series/"),
            PathPair("D:\\Films", "/media/films"),
            PathPair("relative\\folder", "/media/x"),  # not usable: left out
        ]
        path = await self.make(pairs=pairs)
        with zipfile.ZipFile(path) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
        self.assertEqual(set(manifest), {"format", "app_version", "made_at", "pairs", "posters"})
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(manifest["app_version"], __version__)
        self.assertEqual(datetime.fromisoformat(manifest["made_at"]), NOW)
        self.assertEqual(
            manifest["pairs"],
            [
                {"windows": "\\\\nas\\video\\series", "server": "/media/series"},
                {"windows": "D:\\Films", "server": "/media/films"},
            ],
        )
        self.assertIs(manifest["posters"], False)

    async def test_no_plex_settings_in_the_copy_but_still_in_the_original(self) -> None:
        path = await self.make()
        folder = self.paths.root.parent / "out"
        with zipfile.ZipFile(path) as bundle:
            bundle.extractall(folder)
            raw = bundle.read("databases/airgrabber.db")
        copy = folder / "databases" / "airgrabber.db"
        self.assertEqual(keys(copy), {"tmdb_api_key", "language"})
        self.assertNotIn(TOKEN.encode(), raw)  # not in the copy's free pages either
        self.assertEqual(keys(self.paths.database), set(SETTINGS_ROWS))
        db = sqlite3.connect(folder / "databases" / "forge.db")
        self.assertEqual(db.execute("SELECT id FROM rules").fetchall(), [(1,)])
        db.close()

    async def test_the_phone_files_only_both_together(self) -> None:
        self.phone("certificate.pem")
        path = await self.make()
        self.assertFalse({n for n in self.names(path) if n.startswith("phone/")})
        self.phone("key.pem")
        path = await self.make()
        self.assertEqual(
            {n for n in self.names(path) if n.startswith("phone/")},
            {"phone/certificate.pem", "phone/key.pem"},
        )

    async def test_the_tv_links_key_never_goes_with_it(self) -> None:
        # Send to the TV app: our own key for the TVs' remote service is this PC's alone (tv_link/keys.py).
        folder = self.paths.root / "tv-link"
        folder.mkdir()
        (folder / "client-key.pem").write_text("made-up key", encoding="utf-8")
        (folder / "client.pem").write_text("made-up certificate", encoding="utf-8")
        self.phone("certificate.pem")
        self.phone("key.pem")
        path = await self.make()
        self.assertFalse({n for n in self.names(path) if "tv-link" in n or "client" in n})

    async def test_posters_only_when_asked(self) -> None:
        self.posters()
        path = await self.make(posters=False)
        self.assertFalse({n for n in self.names(path) if n.startswith("posters/")})
        path = await self.make(posters=True)
        with zipfile.ZipFile(path) as bundle:
            self.assertIs(json.loads(bundle.read("manifest.json"))["posters"], True)
        self.assertIn("posters/a.jpg", self.names(path))

    async def test_a_missing_database_is_left_out(self) -> None:
        (self.paths.forge / "forge.db").unlink()
        path = await self.make()
        self.assertEqual(self.names(path), {"manifest.json", "databases/airgrabber.db"})

    async def test_no_usable_pair_is_refused(self) -> None:
        for pairs in (
            [],
            [PathPair("D:\\Films", "")],
            [PathPair("D:\\Films", "media/films")],
            [PathPair("Films", "/media/films")],
        ):
            with self.subTest(pairs=pairs), self.assertRaises(ServerMoveError) as caught:
                await self.make(pairs=pairs)
            self.assertIn("/media/series", str(caught.exception))
        self.assertFalse(list(self.paths.root.glob("server-move-*")))

    async def test_nothing_logged_names_a_path(self) -> None:
        self.phone("certificate.pem", "key.pem")
        with self.assertLogs("app.services.server_move", logging.INFO) as logs:
            await self.make()
        broken = AppPaths(self.paths.root / "gone")  # no such folder: the file can't be made
        with self.assertLogs("app.services.server_move", logging.INFO) as failed:
            with self.assertRaises(ServerMoveError):
                await make_bundle(broken, PAIRS, posters=False, clock=lambda: NOW)
        for line in logs.output + failed.output:
            for word in (str(self.paths.root), "nas", "media", "series", "certificate", ".db"):
                self.assertNotIn(word, line)
        self.assertIn("1 pairs", logs.output[0])


class SuggestedFolderTests(unittest.IsolatedAsyncioTestCase):
    def test_distinct_full_windows_folders_in_order(self) -> None:
        settings = Settings(
            download_dir=Path("D:\\Downloads"),
            movie_download_dir=Path("d:/downloads/"),  # the same folder
            subtitles_folder="E:\\Finished",
            film_folders=("\\\\nas\\video\\Films", "relative\\films"),
            series_folders=("\\\\NAS\\video\\films\\", "\\\\nas\\video\\Series"),
        )
        forge = LibraryFolders(series="\\\\nas\\VIDEO\\series", movies="F:\\Movies")
        self.assertEqual(
            suggested_folders(settings, forge),
            ("D:\\Downloads", "E:\\Finished", "\\\\nas\\video\\Films", "\\\\nas\\video\\Series",
             "F:\\Movies"),
        )
        self.assertEqual(suggested_folders(Settings(download_dir=Path("C:\\x"))), ("C:\\x",))

    async def test_the_service_carries_on_without_mediaforge(self) -> None:
        async def broken() -> LibraryFolders | None:
            raise RuntimeError("Forge didn't start")

        settings = SettingsService(
            FakeRepository(),  # type: ignore[arg-type]
            Settings(download_dir=Path("D:\\Downloads")),
        )
        service = ServerMoveService(AppPaths(Path("unused")), settings, broken)
        with self.assertLogs("app.services.server_move", logging.WARNING):
            self.assertEqual(await service.suggested(), ("D:\\Downloads",))


class ClientOnlyTests(unittest.TestCase):
    def test_a_machine_field(self) -> None:
        self.assertIn("client_only", MACHINE_FIELDS)
        self.assertFalse(Settings().client_only)

    def start(self, client_only: bool) -> tuple[mock.MagicMock, list[str | None], mock.MagicMock]:
        from app.ui import main_window

        window = mock.MagicMock()
        window._services.settings.current = Settings(client_only=client_only)
        names: list[str | None] = []

        def spawn(coro: Any, *, name: str | None = None) -> None:
            if asyncio.iscoroutine(coro):
                coro.close()
            names.append(name)

        with (
            mock.patch.object(main_window, "spawn", spawn),
            mock.patch.object(main_window, "start_background") as background,
            mock.patch("app.ui.main_window.open_with.apply", mock.MagicMock()),
        ):
            main_window.MainWindow._start(window)
        return background, names, window

    def test_client_only_skips_the_background_work(self) -> None:
        background, names, window = self.start(client_only=True)
        background.assert_not_called()
        self.assertNotIn("forge-start", names)
        window._report.assert_called_once()
        self.assertIn("background work is off", window._report.call_args.args[0])
        window.tray.start.assert_called_once()  # the window's own extras still start

    def test_otherwise_it_starts(self) -> None:
        background, names, window = self.start(client_only=False)
        background.assert_called_once()
        self.assertIn("forge-start", names)
        window._report.assert_not_called()


class HiddenClientOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.paths = AppPaths(Path(tmp.name))
        patch = mock.patch.object(httpx.AsyncClient, "send", side_effect=AssertionError("no network calls"))
        patch.start()
        self.addCleanup(patch.stop)
        services = await Services.create(self.paths)
        await services.settings.update(client_only=True)
        await services.aclose()

    async def test_a_start_with_the_switch_hidden_clears_it_for_good_and_says_so_once(self) -> None:
        with self.assertLogs("app.services.server_move", logging.INFO) as logs:
            services = await Services.create(self.paths)
        self.assertEqual(len(logs.output), 1)
        self.assertFalse(services.settings.current.client_only)
        await services.aclose()
        with self.assertNoLogs("app.services.server_move", logging.INFO):
            again = await Services.create(self.paths)
        self.assertFalse(again.settings.current.client_only)
        await again.aclose()

    async def test_with_the_switch_shown_the_choice_stays(self) -> None:
        with mock.patch.object(server_move_module, "SERVER_MOVE_SHOWN", True):
            services = await Services.create(self.paths)
        self.assertTrue(services.settings.current.client_only)
        await services.aclose()


# -- the UI ------------------------------------------------------------------------------------


class FakeMove:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.made: list[tuple[list[PathPair], bool]] = []

    async def suggested(self) -> tuple[str, ...]:
        return ("D:\\Downloads", "\\\\nas\\video\\series")

    async def make(self, pairs: list[PathPair], *, posters: bool) -> Path:
        self.made.append((list(pairs), posters))
        if not any(pair.server for pair in pairs):
            raise ServerMoveError("Fill in where the server has at least one folder")
        return self.folder / "server-move-2026-11-22.zip"


class UICase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self._destroy_root)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    async def asyncSetUp(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 10.0

    def _destroy_root(self) -> None:
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()
        gc.collect()

    async def settle(self) -> None:
        for _ in range(8):
            await asyncio.sleep(0.01)
            self.root.update()

    def keep(self, widget: Any) -> None:
        self.addCleanup(lambda: widget.destroy() if widget.winfo_exists() else None)


class DialogTests(UICase):
    async def test_rows_make_the_file_then_the_switch(self) -> None:
        fake = FakeMove(self.folder)
        stored: list[bool] = []
        opened: list[Path] = []
        dialog = ServerMoveDialog(
            self.root,
            service=fake,  # type: ignore[arg-type]
            client_only=False,
            on_client_only=stored.append,
            open_folder=opened.append,
        )
        self.keep(dialog)
        await self.settle()
        self.assertEqual([folder for folder, _entry in dialog.rows], list(await fake.suggested()))
        dialog.add_row("E:\\Films", "/media/films")
        dialog.rows[1][1].insert(0, "/media/series")
        dialog.posters.set(True)
        buttons(dialog)[MAKE_BUTTON].invoke()
        await self.settle()
        self.assertEqual(
            fake.made,
            [
                (
                    [
                        PathPair("D:\\Downloads", ""),
                        PathPair("\\\\nas\\video\\series", "/media/series"),
                        PathPair("E:\\Films", "/media/films"),
                    ],
                    True,
                )
            ],
        )
        self.assertEqual(dialog.heading.cget("text"), DONE_HEADING)
        self.assertIn(str(self.folder / "server-move-2026-11-22.zip"), texts(dialog))
        buttons(dialog)["Open the data folder"].invoke()
        self.assertEqual(opened, [self.folder / "server-move-2026-11-22.zip"])
        switch = next(
            w for w in _descendants(dialog)
            if isinstance(w, ctk.CTkSwitch) and w.cget("text") == CLIENT_ONLY_SWITCH
        )
        switch.toggle()
        self.assertEqual(stored, [True])

    async def test_a_refusal_stays_on_the_form(self) -> None:
        fake = FakeMove(self.folder)
        dialog = ServerMoveDialog(
            self.root, service=fake, client_only=False, on_client_only=lambda _on: None  # type: ignore[arg-type]
        )
        self.keep(dialog)
        await self.settle()
        buttons(dialog)[MAKE_BUTTON].invoke()
        await self.settle()
        self.assertNotEqual(dialog.heading.cget("text"), DONE_HEADING)
        self.assertIn("Fill in where the server has at least one folder", texts(dialog))
        self.assertEqual(str(buttons(dialog)[MAKE_BUTTON].cget("state")), "normal")


def _descendants(widget: Any) -> list[Any]:
    found: list[Any] = []
    for child in widget.winfo_children():
        found += [child, *_descendants(child)]
    return found


class SettingsBoxTests(UICase):
    def dialog(self, *, move: bool = True) -> tuple[SettingsDialog, SettingsService]:
        settings = SettingsService(
            FakeRepository(),  # type: ignore[arg-type]
            Settings(download_dir=self.folder),
        )
        dialog = SettingsDialog(
            self.root,
            settings,
            search=mock.MagicMock(),
            station=mock.MagicMock(),
            updates=SimpleNamespace(current="3.28.0", previous_version=None),  # type: ignore[arg-type]
            torrent_app=mock.MagicMock(find=mock.AsyncMock(return_value=None)),
            discovery=mock.MagicMock(),
            prowlarr=FakeProwlarr(),  # type: ignore[arg-type]
            startup_shortcut=FakeShortcut(),
            server_move=FakeMove(self.folder) if move else None,  # type: ignore[arg-type]
        )
        self.keep(dialog)
        return dialog, settings

    async def test_the_box_and_its_switch(self) -> None:
        dialog, settings = self.dialog()
        page = dialog.page(PAGE_UPDATES)
        self.assertIn(SERVER_MOVE_TITLE, texts(page))
        switch = next(
            w for w in _descendants(page)
            if isinstance(w, ctk.CTkSwitch) and w.cget("text") == BACKGROUND_WORK_SWITCH
        )
        self.assertEqual(switch.get(), 1)  # on: not client-only
        switch.toggle()
        await self.settle()
        self.assertTrue(settings.current.client_only)
        await settings.update(client_only=False)  # switched back elsewhere: the switch follows
        await self.settle()
        self.assertEqual(switch.get(), 1)
        buttons(page)[SERVER_MOVE_BUTTON].invoke()
        self.assertIsInstance(dialog._server_move_dialog, ServerMoveDialog)

    async def test_no_box_without_the_service(self) -> None:
        dialog, _settings = self.dialog(move=False)
        page = dialog.page(PAGE_UPDATES)
        self.assertNotIn(SERVER_MOVE_TITLE, texts(page))
        switches = [w.cget("text") for w in _descendants(page) if isinstance(w, ctk.CTkSwitch)]
        self.assertNotIn(BACKGROUND_WORK_SWITCH, switches)  # neither item


class HiddenForEveryoneTests(unittest.TestCase):
    """The owner, 2026-11-22: "Move to a server…" hidden for everyone until the Docker image is
    ready; showing it is flipping SERVER_MOVE_SHOWN."""

    def test_hidden_for_now(self) -> None:
        self.assertIs(server_move_module.SERVER_MOVE_SHOWN, False)
        self.assertIsNone(server_move_module.shown(mock.sentinel.service))

    def test_shown_once_switched_on(self) -> None:
        with mock.patch.object(server_move_module, "SERVER_MOVE_SHOWN", True):
            self.assertIs(
                server_move_module.shown(mock.sentinel.service),
                mock.sentinel.service,
            )

    def test_the_main_window_asks_it(self) -> None:
        from app.ui.main_window import MainWindow

        source = inspect.getsource(MainWindow._open_settings)
        self.assertIn("server_move=server_move.shown(self._services.server_move)", source)


if __name__ == "__main__":
    unittest.main()
