"""The server's side of the move to a server (app/server_import.py): a bundle in <data>/import taken
in once, its paths rewritten through the pairs. Real databases made by the real migrations, in
temporary folders; never a real data folder."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import tempfile
import unittest
import zipfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock

from app import __version__, server_import
from app.database import Database
from app.forge.db.database import Database as ForgeDatabase
from app.forge.db.ignored import ignore_key
from app.forge.db.moves import path_key
from app.forge.models.settings import ForgeSettings
from app.server_import import ImportResult, Outcome, import_bundle

BUNDLE = "server-move-2026-11-22.zip"
PAIRS = [
    {"windows": "\\\\nas\\video\\series", "server": "/media/series"},
    {"windows": "D:\\Films", "server": "/media/films/"},
]
OWN_QBITTORRENT = {
    "download_mode": "remote",
    "remote_kind": "qbittorrent",
    "remote_username": "airgrabber",
    "remote_url": "http://127.0.0.1:8090",
    "remote_password": "generated-secret",
}
# What may never reach a log line: the PC's paths, the server's, the folder names.
SECRET_BITS = ("D:\\", "\\\\nas", "nas\\", "/media", "Films", "Incoming", "Subs", "generated-secret")


def _create_airgrabber(path: Path) -> None:
    async def run() -> None:
        db = await Database.open(path)
        await db.close()

    asyncio.run(run())


def _create_forge(path: Path) -> None:
    async def run() -> None:
        db = await ForgeDatabase.open(path)
        await db.close()

    asyncio.run(run())


def _write(path: Path, sql: str, rows: list[tuple[Any, ...]]) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executemany(sql, rows)
        connection.commit()
    finally:
        connection.close()


def _rows(path: Path, sql: str) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(path)
    try:
        return list(connection.execute(sql))
    finally:
        connection.close()


def _settings(path: Path) -> dict[str, Any]:
    return {key: json.loads(value) for key, value in _rows(path, "SELECT key, value FROM settings")}


class ServerImportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.inbox = self.data / "import"
        self.source = self.tmp / "pc"
        self.source.mkdir()

    # -- the bundle --------------------------------------------------------------------------

    def _airgrabber_db(self, settings: Mapping[str, Any]) -> Path:
        path = self.source / "airgrabber.db"
        _create_airgrabber(path)
        _write(
            path,
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            [(key, json.dumps(value)) for key, value in settings.items()],
        )
        return path

    def _forge_db(self) -> Path:
        path = self.source / "forge.db"
        _create_forge(path)
        document = {
            "tmdb_language": "nl-NL",
            "series_folder": "\\\\NAS\\Video\\Series",
            "movies_folder": "F:\\Movies",
            "watch_folders": ["D:\\Films\\Incoming", "Z:\\Elsewhere"],
            "kept_back": ["d:\\films\\incoming\\a.mkv"],
            "manual_once": ["d:\\films\\incoming\\b.mkv"],
            "airgrabber": {"folders": [{"path": "D:\\Films\\Incoming", "why": "finished"}]},
        }
        _write(path, "INSERT INTO settings (key, value) VALUES ('app', ?)", [(json.dumps(document),)])
        _write(
            path,
            "INSERT INTO rules (id, position, folder, shows_preset, shows_folder, films_preset, "
            "films_folder) VALUES (?, ?, ?, 'Series', ?, 'Movie', ?)",
            [
                (1, 0, "D:\\Films\\Incoming", "Q:\\Shows", ""),
                (2, 1, "", "", "\\\\nas\\video\\series\\Kids"),
            ],
        )
        _write(
            path,
            "INSERT INTO runs (id, started_at, source) VALUES (?, 0, 'auto')",
            [(1,)],
        )
        _write(
            path,
            "INSERT INTO operations (id, run_id, seq, kind, src, dst, state) "
            "VALUES (?, 1, ?, 'move', ?, ?, 'done')",
            [(1, 0, "D:\\Films\\Incoming\\a.mkv", "Q:\\Old\\a.mkv")],
        )
        _write(
            path,
            "INSERT INTO moves (id, src, src_key, dst, moved_at, kind) VALUES (?, ?, ?, ?, 0, 'movie')",
            [
                (
                    1,
                    "D:\\Films\\Incoming\\A.mkv",
                    "d:\\films\\incoming\\a.mkv",
                    "\\\\nas\\video\\series\\A.mkv",
                ),
                (2, "Q:\\Old\\B.mkv", "q:\\old\\b.mkv", "Q:\\Lib\\B.mkv"),
            ],
        )
        _write(
            path,
            "INSERT INTO ignored (path_key, path, folder, added_at) VALUES (?, ?, ?, 0)",
            [
                ("d:\\films\\incoming\\junk", "D:\\Films\\Incoming\\Junk\\", 1),
                ("q:\\old\\c.mkv", "Q:\\Old\\c.mkv", 0),
            ],
        )
        return path

    def _bundle(
        self,
        *,
        name: str = BUNDLE,
        manifest: Mapping[str, Any] | None = None,
        files: Mapping[str, bytes | Path] | None = None,
        extra: Callable[[zipfile.ZipFile], None] | None = None,
    ) -> Path:
        self.inbox.mkdir(exist_ok=True)
        bundle = self.inbox / name
        document = {
            "format": 1,
            "app_version": __version__,
            "made_at": "2026-11-22T10:00:00",
            "pairs": PAIRS,
            "posters": False,
            **(manifest or {}),
        }
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("manifest.json", json.dumps(document))
            for member, content in (files or {}).items():
                if isinstance(content, Path):
                    archive.write(content, member)
                else:
                    archive.writestr(member, content)
            if extra is not None:
                extra(archive)
        return bundle

    def _full_bundle(self, settings: Mapping[str, Any] | None = None) -> Path:
        stored = {
            **OWN_QBITTORRENT,
            "download_dir": "D:\\Films\\Incoming",
            "movie_download_dir": None,
            "subtitles_folder": "C:\\Users\\Someone\\Subs",
            "film_folders": ["D:\\Films", "E:\\Other"],
            "series_folders": ["\\\\NAS\\Video\\Series\\"],
            "remote_destination": "D:\\Films\\Done",
            "movie_remote_destination": "C:\\Elsewhere",
            "phone_connection_on": False,
            "start_with_windows": True,
            "client_only": True,
            "plex_token": "left-behind",
            "language": "nl",
            **(settings or {}),
        }
        airgrabber = self._airgrabber_db(stored)
        _write(
            airgrabber,
            "INSERT INTO library_files (path, size, mtime, kind, tmdb_id, recognised) "
            "VALUES (?, ?, 1.5, 'movie', ?, 1)",
            [
                ("D:\\Films\\A (2020)\\A.mkv", 100, 11),
                ("d:\\films\\B (2021)\\B.mkv", 200, 12),
                ("E:\\Other\\C.mkv", 300, 13),
            ],
        )
        _write(
            airgrabber,
            "INSERT INTO download_history (id, media_type, media_id, release_title, saved_path, "
            "downloaded_at) VALUES (?, 'movie', 1, 'A', ?, '2026-11-01T00:00:00Z')",
            [(1, "D:\\Films\\Incoming\\a.torrent"), (2, "Q:\\Old\\b.torrent")],
        )
        return self._bundle(
            files={
                "databases/airgrabber.db": airgrabber,
                "databases/forge.db": self._forge_db(),
                "phone/certificate.pem": b"CERT",
                "phone/key.pem": b"KEY",
                "posters/w342/abc.jpg": b"JPEG",
            },
            manifest={"posters": True},
        )

    @contextmanager
    def _logs(self, level: str = "INFO") -> Iterator[list[str]]:
        with self.assertLogs("app.server_import", level) as captured:
            yield captured.output
        text = "\n".join(captured.output)
        for bit in (*SECRET_BITS, str(self.tmp), self.tmp.name):
            self.assertNotIn(bit, text)

    # -- the happy path ----------------------------------------------------------------------

    def test_a_bundle_is_taken_in_with_its_paths_rewritten(self) -> None:
        bundle = self._full_bundle()
        with self._logs() as output:
            result = import_bundle(self.data)

        assert result is not None
        self.assertIs(result.outcome, Outcome.IMPORTED)
        self.assertTrue(result.phone_identity)
        self.assertEqual(result.bundle_version, __version__)
        self.assertIn("phone identity carried over", output[-1])
        # Dropped: subtitles_folder, E:\Other (list), movie_remote_destination, a library row,
        # movies_folder, Z:\Elsewhere (watch), a rule's shows_folder, an ignored row.
        self.assertEqual(result.dropped, 8)
        self.assertGreater(result.rewritten, 10)

        settings = _settings(self.data / "airgrabber.db")
        self.assertEqual(settings["download_dir"], "/media/films/Incoming")
        self.assertIsNone(settings["movie_download_dir"])
        self.assertEqual(settings["subtitles_folder"], "")
        self.assertEqual(settings["film_folders"], ["/media/films"])
        self.assertEqual(settings["series_folders"], ["/media/series"])
        self.assertEqual(settings["remote_destination"], "/media/films/Done")
        self.assertEqual(settings["movie_remote_destination"], "")
        # The qBittorrent AirGrabber set up on that PC: an unconfigured remote program now.
        self.assertEqual(settings["download_mode"], "remote")
        self.assertEqual(settings["remote_url"], "")
        self.assertEqual(settings["remote_password"], "")
        self.assertIs(settings["phone_connection_on"], True)
        self.assertIs(settings["start_with_windows"], False)
        self.assertIs(settings["client_only"], False)
        self.assertNotIn("plex_token", settings)
        self.assertEqual(settings["language"], "nl")  # the rest as it was

        library = _rows(self.data / "airgrabber.db", "SELECT path, size, tmdb_id FROM library_files")
        self.assertCountEqual(
            library,
            [("/media/films/A (2020)/A.mkv", 100, 11), ("/media/films/B (2021)/B.mkv", 200, 12)],
        )
        history = _rows(
            self.data / "airgrabber.db", "SELECT saved_path FROM download_history ORDER BY id"
        )
        self.assertEqual(history, [("/media/films/Incoming/a.torrent",), ("Q:\\Old\\b.torrent",)])

        forge = self.data / "forge" / "forge.db"
        (document,) = _rows(forge, "SELECT value FROM settings WHERE key = 'app'")
        loaded = json.loads(document[0])
        self.assertEqual(loaded["series_folder"], "/media/series")
        self.assertEqual(loaded["movies_folder"], "")
        self.assertEqual(loaded["watch_folders"], ["/media/films/Incoming"])
        self.assertEqual(loaded["kept_back"], [])
        self.assertEqual(loaded["manual_once"], [])
        self.assertEqual(loaded["airgrabber"], {})
        self.assertEqual(loaded["tmdb_language"], "nl-NL")
        ForgeSettings.model_validate_json(document[0])  # still Forge's settings

        rules = _rows(forge, "SELECT folder, shows_folder, films_folder FROM rules ORDER BY id")
        self.assertEqual(rules, [("/media/films/Incoming", "", ""), ("", "", "/media/series/Kids")])
        operations = _rows(forge, "SELECT src, dst FROM operations")
        self.assertEqual(operations, [("/media/films/Incoming/a.mkv", "Q:\\Old\\a.mkv")])
        moves = _rows(forge, "SELECT src, src_key, dst FROM moves ORDER BY id")
        self.assertEqual(
            moves,
            [
                (
                    "/media/films/Incoming/A.mkv",
                    path_key("/media/films/Incoming/A.mkv"),
                    "/media/series/A.mkv",
                ),
                ("Q:\\Old\\B.mkv", "q:\\old\\b.mkv", "Q:\\Lib\\B.mkv"),  # history: as it was
            ],
        )
        ignored = _rows(forge, "SELECT path_key, path, folder FROM ignored")
        self.assertEqual(
            ignored,
            [(ignore_key("/media/films/Incoming/Junk"), "/media/films/Incoming/Junk", 1)],
        )

        self.assertEqual((self.data / "phone" / "certificate.pem").read_bytes(), b"CERT")
        self.assertEqual((self.data / "phone" / "key.pem").read_bytes(), b"KEY")
        self.assertEqual((self.data / "posters" / "w342" / "abc.jpg").read_bytes(), b"JPEG")
        # Done: renamed, the temporary folder gone.
        self.assertFalse(bundle.exists())
        done = f"done-{date.today().isoformat()}-{BUNDLE}"
        self.assertEqual([path.name for path in self.inbox.iterdir()], [done])

    def test_the_imported_settings_load_without_a_complaint(self) -> None:
        self._full_bundle()
        with self._logs():
            import_bundle(self.data)

        async def load() -> None:
            db = await Database.open(self.data / "airgrabber.db")
            try:
                with self.assertNoLogs("app.database", "WARNING"):
                    settings = await db.settings.load()
            finally:
                await db.close()
            self.assertTrue(settings.phone_connection_on)
            self.assertEqual(settings.download_dir.as_posix(), "/media/films/Incoming")

        asyncio.run(load())

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX's")
    def test_the_key_is_for_its_owner_only(self) -> None:
        self._full_bundle()
        with self._logs():
            import_bundle(self.data)
        mode = stat.S_IMODE((self.data / "phone" / "key.pem").stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_an_unmapped_download_folder_takes_the_default(self) -> None:
        self._bundle(
            files={"databases/airgrabber.db": self._airgrabber_db({"download_dir": "X:\\Down"})}
        )
        with self._logs():
            result = import_bundle(self.data)
        assert result is not None
        self.assertNotIn("download_dir", _settings(self.data / "airgrabber.db"))
        self.assertFalse(result.phone_identity)

    def test_the_torrent_program_on_that_pc_is_left_to_set_up_again(self) -> None:
        self._bundle(
            files={
                "databases/airgrabber.db": self._airgrabber_db(
                    {"download_mode": "app", "remote_url": "http://192.168.1.5:8080"}
                )
            }
        )
        with self._logs():
            import_bundle(self.data)
        settings = _settings(self.data / "airgrabber.db")
        self.assertEqual(
            (settings["download_mode"], settings["remote_url"], settings["remote_password"]),
            ("remote", "", ""),
        )

    def test_a_nas_program_and_its_folders_stay_as_they_are(self) -> None:
        stored = {
            "download_mode": "remote",
            "remote_kind": "synology",
            "remote_url": "http://192.168.1.5:5000",
            "remote_password": "nas-pass",
            "remote_destination": "video/downloads",
            "movie_remote_destination": "D:\\Films",  # another machine's name: not ours to map
        }
        self._bundle(files={"databases/airgrabber.db": self._airgrabber_db(stored)})
        with self._logs():
            import_bundle(self.data)
        settings = _settings(self.data / "airgrabber.db")
        for key, value in stored.items():
            self.assertEqual(settings[key], value, key)

    def test_the_newest_bundle_by_name_is_taken(self) -> None:
        older = self._bundle(name="server-move-2026-11-01.zip")
        newer = self._bundle(name="server-move-2026-11-22.zip")
        self._bundle(name="refused-server-move-2026-12-01.zip")
        with self._logs():
            import_bundle(self.data)
        self.assertTrue(older.exists())
        self.assertFalse(newer.exists())

    # -- nothing to do -----------------------------------------------------------------------

    def test_nothing_without_an_import_folder(self) -> None:
        self.assertIsNone(import_bundle(self.data))
        self.assertFalse(self.inbox.exists())

    def test_nothing_when_only_old_bundles_are_there(self) -> None:
        self._bundle(name=f"done-2026-11-22-{BUNDLE}")
        self._bundle(name=f"refused-{BUNDLE}")
        self.assertIsNone(import_bundle(self.data))

    # -- refusals ----------------------------------------------------------------------------

    def test_a_database_already_there_is_never_overwritten(self) -> None:
        live = self.data / "airgrabber.db"
        live.write_bytes(b"live")
        bundle = self._full_bundle()
        with self._logs("WARNING") as output:
            result = import_bundle(self.data)
        self.assertEqual(result, ImportResult(Outcome.DATABASE_THERE))
        self.assertIn("delete it to import", output[0])
        self.assertEqual(live.read_bytes(), b"live")
        self.assertFalse((self.data / "forge").exists())
        self.assertFalse((self.data / "phone").exists())
        self.assertFalse(bundle.exists())
        self.assertTrue((self.inbox / f"refused-{BUNDLE}").exists())

    def test_a_forge_database_already_there_is_never_overwritten(self) -> None:
        (self.data / "forge").mkdir()
        (self.data / "forge" / "forge.db").write_bytes(b"live")
        self._full_bundle()
        with self._logs("WARNING"):
            result = import_bundle(self.data)
        assert result is not None
        self.assertIs(result.outcome, Outcome.DATABASE_THERE)
        self.assertEqual((self.data / "forge" / "forge.db").read_bytes(), b"live")
        self.assertFalse((self.data / "airgrabber.db").exists())

    def test_a_bundle_from_a_newer_version_is_refused(self) -> None:
        self._bundle(
            manifest={"app_version": "99.0.0"},
            files={"databases/airgrabber.db": self._airgrabber_db({})},
        )
        with self._logs("WARNING") as output:
            result = import_bundle(self.data)
        self.assertEqual(result, ImportResult(Outcome.NEWER))
        self.assertIn("99.0.0", output[0])
        self.assertIn(__version__, output[0])
        self.assertFalse((self.data / "airgrabber.db").exists())
        self.assertEqual([path.name for path in self.inbox.iterdir()], [f"refused-{BUNDLE}"])

    def test_an_older_version_is_taken(self) -> None:
        self._bundle(manifest={"app_version": "3.0.0"})
        with self._logs():
            result = import_bundle(self.data)
        assert result is not None
        self.assertIs(result.outcome, Outcome.IMPORTED)

    def test_what_isnt_a_bundle_is_refused(self) -> None:
        cases: dict[str, Callable[[], Path]] = {
            "not a zip": lambda: self._write_bundle(b"not a zip at all"),
            "format 2": lambda: self._bundle(manifest={"format": 2}),
            "format true": lambda: self._bundle(manifest={"format": True}),
            "no version": lambda: self._bundle(manifest={"app_version": None}),
            "no manifest": lambda: self._write_zip({"databases/forge.db": b""}),
        }
        for label, make in cases.items():
            with self.subTest(label):
                make()
                with self._logs("WARNING"):
                    result = import_bundle(self.data)
                self.assertEqual(result, ImportResult(Outcome.NOT_A_BUNDLE))
                self.assertEqual([path.name for path in self.inbox.iterdir()], [f"refused-{BUNDLE}"])
                (self.inbox / f"refused-{BUNDLE}").unlink()

    def _write_bundle(self, content: bytes) -> Path:
        self.inbox.mkdir(exist_ok=True)
        bundle = self.inbox / BUNDLE
        bundle.write_bytes(content)
        return bundle

    def _write_zip(self, members: Mapping[str, bytes]) -> Path:
        self.inbox.mkdir(exist_ok=True)
        bundle = self.inbox / BUNDLE
        with zipfile.ZipFile(bundle, "w") as archive:
            for name, content in members.items():
                archive.writestr(name, content)
        return bundle

    def test_names_that_reach_outside_are_refused(self) -> None:
        def link(archive: zipfile.ZipFile) -> None:
            info = zipfile.ZipInfo("posters/link.jpg")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "../../outside")

        unsafe = {
            "parent": {"../evil.txt": b"x"},
            "parent under posters": {"posters/../../evil.txt": b"x"},
            "absolute": {"/etc/evil": b"x"},
            "drive": {"C:/evil.txt": b"x"},
            "backslash": {"posters\\..\\evil.txt": b"x"},
            "dot": {"posters/./a.jpg": b"x"},
            "unknown": {"databases/other.db": b"x"},
            "unknown top": {"evil.txt": b"x"},
        }
        cases: list[tuple[str, Mapping[str, bytes], Callable[[zipfile.ZipFile], None] | None]] = [
            (label, files, None) for label, files in unsafe.items()
        ]
        cases.append(("symlink", {}, link))
        for label, files, extra in cases:
            with self.subTest(label):
                self._bundle(files=files, extra=extra)
                with self._logs("WARNING"):
                    result = import_bundle(self.data)
                self.assertEqual(result, ImportResult(Outcome.NOT_A_BUNDLE))
                self.assertEqual(sorted(path.name for path in self.data.iterdir()), ["import"])
                self.assertFalse((self.tmp / "evil.txt").exists())
                self.assertEqual([path.name for path in self.inbox.iterdir()], [f"refused-{BUNDLE}"])
                (self.inbox / f"refused-{BUNDLE}").unlink()

    # -- failures ----------------------------------------------------------------------------

    def test_a_failure_while_placing_puts_everything_back(self) -> None:
        bundle = self._full_bundle()
        (self.data / "posters").mkdir()
        (self.data / "posters" / "kept.jpg").write_bytes(b"old")
        real_place = server_import._Placed.place
        calls: list[Path] = []

        def place(placed: server_import._Placed, source: Path, target: Path) -> None:
            calls.append(target)
            if target.name == "key.pem":
                raise OSError("disk full")
            real_place(placed, source, target)

        with mock.patch.object(server_import._Placed, "place", place):
            with self._logs("ERROR") as output:
                result = import_bundle(self.data)

        self.assertEqual(result, ImportResult(Outcome.FAILED))
        self.assertIn("OSError", output[0])
        self.assertIn("starts as a new one", output[0])
        self.assertNotIn("disk full", output[0])
        self.assertGreaterEqual(len(calls), 4)  # both databases and the certificate were placed
        self.assertFalse((self.data / "airgrabber.db").exists())
        self.assertFalse((self.data / "forge" / "forge.db").exists())
        self.assertFalse((self.data / "phone" / "certificate.pem").exists())
        self.assertEqual((self.data / "posters" / "kept.jpg").read_bytes(), b"old")
        self.assertTrue(bundle.exists())  # left in place
        self.assertEqual([path.name for path in self.inbox.iterdir()], [BUNDLE])

    def test_a_broken_database_places_nothing(self) -> None:
        files = {
            "databases/airgrabber.db": b"not sqlite" * 100,
            "phone/certificate.pem": b"C",
            "phone/key.pem": b"K",
        }
        bundle = self._bundle(files=files)
        with self._logs("ERROR") as output:
            result = import_bundle(self.data)
        self.assertEqual(result, ImportResult(Outcome.FAILED))
        self.assertIn("DatabaseError", output[0])
        self.assertEqual(sorted(path.name for path in self.data.iterdir()), ["import"])
        self.assertEqual([path.name for path in self.inbox.iterdir()], [bundle.name])

    def test_a_previous_poster_is_put_back_after_a_failure(self) -> None:
        self._bundle(files={"posters/a.jpg": b"new", "posters/b.jpg": b"new"})
        (self.data / "posters").mkdir()
        (self.data / "posters" / "a.jpg").write_bytes(b"old")
        real_place = server_import._Placed.place

        def place(placed: server_import._Placed, source: Path, target: Path) -> None:
            if target.name == "b.jpg":
                raise PermissionError
            real_place(placed, source, target)

        with mock.patch.object(server_import._Placed, "place", place), self._logs("ERROR"):
            import_bundle(self.data)
        self.assertEqual(
            sorted(path.name for path in (self.data / "posters").iterdir()), ["a.jpg"]
        )
        self.assertEqual((self.data / "posters" / "a.jpg").read_bytes(), b"old")


class ServerStartTests(unittest.TestCase):
    def test_the_import_runs_before_the_image_guard_and_the_databases(self) -> None:
        import main
        from app.config import AppPaths

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = AppPaths(Path(tmp.name))
        order: list[str] = []

        async def create(_paths: AppPaths) -> None:
            order.append("services")
            raise RuntimeError("stop here")

        def bundle(root: Path) -> None:
            order.append(f"import {root == paths.root}")

        with (
            mock.patch("app.server_import.import_bundle", bundle),
            mock.patch.object(main, "in_image", return_value=True),
            mock.patch.object(main, "_guard_image_databases", lambda _p: order.append("guard")),
            mock.patch("app.services.Services.create", create),
            mock.patch.object(main, "_apply_staged_update"),
            mock.patch("app.ui.quit_watchdog.arm"),
            self.assertLogs("airgrabber", "ERROR"),
        ):
            code = main._run_server(paths, mock.Mock())
        self.assertEqual(code, 1)
        self.assertEqual(order, ["import True", "guard", "services"])


if __name__ == "__main__":
    unittest.main()
