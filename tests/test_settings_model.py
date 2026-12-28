"""Settings model: Prowlarr and remote torrent program fields, URL validation, secret persistence,
the move from the Download Station (`ds_*`) settings, the quality per kind (moved from the one
`quality`), the size ranges, the card size default and the theme (light / dark / like
Windows)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pydantic import SecretStr, ValidationError

from app.database import Database
from app import windows_user
from app.models import (
    CalendarLayout,
    CardSize,
    DownloadMode,
    QualityProfile,
    RemoteKind,
    Settings,
    ThemeMode,
    stored_settings,
)

# Preferences as stored before the Prowlarr / Download Station fields existed.
OLD_STORED: dict[str, Any] = {
    "quality": "1080p",
    "download_dir": "Z:\\watch",
    "first_day": "Monday",
    "weeks_to_show": 3,
    "prev_weeks_to_show": 1,
    "tmdb_api_key": "tmdbkey",
    "excluded_keywords": ["cam", "telesync"],
    "preferred_groups": [],
}


class SettingsModelTests(unittest.TestCase):
    def test_old_stored_settings_load_with_new_defaults(self) -> None:
        settings = Settings.model_validate(stored_settings(json.loads(json.dumps(OLD_STORED))))
        self.assertEqual(settings.tmdb_api_key.get_secret_value(), "tmdbkey")
        self.assertEqual(settings.weeks_to_show, 3)
        # The retired "previous weeks" setting is ignored; suggestions are on by default.
        self.assertNotIn("prev_weeks_to_show", settings.model_dump())
        self.assertTrue(settings.show_suggestions)
        self.assertEqual(settings.prowlarr_url, "")
        self.assertEqual(settings.prowlarr_api_key.get_secret_value(), "")
        self.assertIs(settings.remote_kind, RemoteKind.SYNOLOGY)  # its default then
        self.assertFalse(settings.remote_configured)
        self.assertEqual(settings.remote_url, "")
        self.assertEqual(settings.remote_username, "")
        self.assertEqual(settings.remote_password.get_secret_value(), "")
        self.assertTrue(settings.remote_verify_tls)
        self.assertEqual(settings.remote_destination, "")
        self.assertEqual(settings.disabled_indexers, ())

    def test_urls_are_normalized(self) -> None:
        cases = {
            "": "",
            "   ": "",
            " http://192.168.1.20:5000 ": "http://192.168.1.20:5000",
            "https://nas.local:5001/": "https://nas.local:5001",
            "HTTPS://NAS.local:5001//": "HTTPS://NAS.local:5001",
            "http://localhost:9696/prowlarr/": "http://localhost:9696/prowlarr",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(Settings(remote_url=raw).remote_url, expected)
                self.assertEqual(Settings(prowlarr_url=raw).prowlarr_url, expected)

    def test_urls_must_be_full_http_addresses(self) -> None:
        for raw in ("nas.local:5001", "192.168.1.20", "ftp://nas", "https://", "http:/nas"):
            for field in ("remote_url", "prowlarr_url"):
                with self.subTest(raw=raw, field=field):
                    with self.assertRaises(ValidationError) as caught:
                        Settings(**{field: raw})
                    self.assertIn(
                        "Use a full address like https://nas.local:5001", str(caught.exception)
                    )

    def test_secrets_persist_verbatim_but_stay_masked(self) -> None:
        settings = Settings(
            tmdb_api_key=" tmdb ", prowlarr_api_key=" prowlarr ", remote_password=" DSMPASS123 "
        )
        stored = settings.model_dump(mode="json")
        self.assertEqual(stored["tmdb_api_key"], "tmdb")
        self.assertEqual(stored["prowlarr_api_key"], "prowlarr")
        self.assertEqual(stored["remote_password"], " DSMPASS123 ")  # passwords are never stripped
        for text in (repr(settings), str(settings), repr(settings.model_dump())):
            self.assertNotIn("DSMPASS123", text)
            self.assertNotIn("prowlarr'", text)
        self.assertEqual(Settings.model_validate(stored), settings)

    def test_every_secret_field_is_persisted(self) -> None:
        secrets = [
            name for name, field in Settings.model_fields.items() if field.annotation is SecretStr
        ]
        self.assertEqual(
            set(secrets),
            {
                "tmdb_api_key",
                "prowlarr_api_key",
                "prowlarr_previous_key",  # this PC's own, for the way back: never in a backup
                "remote_password",
                "opensubtitles_password",
                "opensubtitles_own_key",
                "plex_token",  # this PC's own: never in a backup (app/services/backup.py)
                "plex_server_token",  # a shared or Plex Home server's own token, the same
            },
        )
        settings = Settings(**{name: f"value-{name}" for name in secrets})
        stored = settings.model_dump(mode="json")
        for name in secrets:
            self.assertEqual(stored[name], f"value-{name}")

    def test_other_new_fields(self) -> None:
        settings = Settings(
            remote_username=" beau ",
            remote_destination=" /video/tv/ ",
            remote_verify_tls=False,
            disabled_indexers="EZTV, yts ,",
        )
        self.assertEqual(settings.remote_username, "beau")
        # Only spaces: qBittorrent and Transmission want absolute paths ("/downloads/tv").
        self.assertEqual(settings.remote_destination, "/video/tv/")
        self.assertFalse(settings.remote_verify_tls)
        self.assertEqual(settings.disabled_indexers, ("eztv", "yts"))

    def test_films_have_an_optional_place_of_their_own(self) -> None:
        # Settings stored before it existed: films go where everything goes.
        old = Settings.model_validate(json.loads(json.dumps(DOWNLOAD_STATION_STORED)))
        self.assertIsNone(old.movie_download_dir)
        self.assertEqual(old.movie_remote_destination, "")
        self.assertEqual(old.remote_destination, "")  # the ds_* move still happens
        self.assertEqual(old.remote_url, "http://192.168.1.20:5000")
        # Empty = none; spaces only stripped, slashes kept (as for remote_destination).
        settings = Settings(movie_download_dir="  ", movie_remote_destination=" /video/movies/ ")
        self.assertIsNone(settings.movie_download_dir)
        self.assertEqual(settings.movie_remote_destination, "/video/movies/")
        chosen = Settings(movie_download_dir=r"Z:\films")
        self.assertEqual(chosen.movie_download_dir, Path(r"Z:\films"))
        # Neither stops a ds_* move: they aren't remote_* keys.
        moved = Settings.model_validate(
            {**DOWNLOAD_STATION_STORED, "movie_remote_destination": "video/movies"}
        )
        self.assertEqual(moved.remote_url, "http://192.168.1.20:5000")
        self.assertEqual(moved.movie_remote_destination, "video/movies")


# The owner's stored settings from 2.0: FOLDER mode with Download Station as the magnet fallback.
DOWNLOAD_STATION_STORED: dict[str, Any] = {
    **OLD_STORED,
    "download_mode": "folder",
    "ds_url": "http://192.168.1.20:5000",
    "ds_username": "beau",
    "ds_password": "DSMPASS123",
}


class DownloadStationMigrationTests(unittest.TestCase):
    def test_ds_settings_become_the_remote_program(self) -> None:
        settings = Settings.model_validate(json.loads(json.dumps(DOWNLOAD_STATION_STORED)))
        self.assertIs(settings.remote_kind, RemoteKind.SYNOLOGY)
        self.assertEqual(settings.remote_url, "http://192.168.1.20:5000")
        self.assertEqual(settings.remote_username, "beau")
        self.assertEqual(settings.remote_password.get_secret_value(), "DSMPASS123")
        self.assertTrue(settings.remote_verify_tls)
        self.assertEqual(settings.remote_destination, "")
        self.assertIs(settings.download_mode, DownloadMode.FOLDER)  # the owner keeps the mode
        self.assertTrue(settings.remote_configured)  # and the magnet fallback
        self.assertNotIn("ds_url", settings.model_dump())

    def test_every_ds_setting_moves(self) -> None:
        settings = Settings.model_validate(
            {"ds_url": "https://nas.local:5001/", "ds_username": " beau ", "ds_password": "pw",
             "ds_verify_tls": False, "ds_destination": "video/tv"}
        )
        self.assertEqual(settings.remote_url, "https://nas.local:5001")
        self.assertEqual(settings.remote_username, "beau")
        self.assertFalse(settings.remote_verify_tls)
        self.assertEqual(settings.remote_destination, "video/tv")

    def test_remote_settings_win_over_leftover_ds_keys(self) -> None:
        settings = Settings.model_validate(
            {"ds_url": "http://old:5000", "remote_kind": "qbittorrent",
             "remote_url": "http://new:8080"}
        )
        self.assertIs(settings.remote_kind, RemoteKind.QBITTORRENT)
        self.assertEqual(settings.remote_url, "http://new:8080")

    def test_configured_needs_an_account_only_for_download_station(self) -> None:
        for kind, expected in (
            (RemoteKind.SYNOLOGY, False),
            (RemoteKind.QBITTORRENT, True),
            (RemoteKind.TRANSMISSION, True),
        ):
            with self.subTest(kind=kind):
                settings = Settings(remote_kind=kind, remote_url="http://nas:1234")
                self.assertEqual(settings.remote_configured, expected)
        self.assertTrue(
            Settings(remote_url="http://nas:5000", remote_username="u",
                     remote_password="p").remote_configured
        )
        self.assertFalse(Settings(remote_kind=RemoteKind.QBITTORRENT).remote_configured)

    def test_program_names(self) -> None:
        self.assertEqual(
            [kind.program for kind in RemoteKind],
            ["Download Station", "qBittorrent", "Transmission"],
        )


class QualityAndSizeTests(unittest.TestCase):
    def test_the_one_stored_quality_becomes_both(self) -> None:
        for stored, expected in (
            ("720p", QualityProfile.HD),
            ("2160p", QualityProfile.UHD),
            ("x265/HEVC", QualityProfile.HEVC),  # 1.x's name
        ):
            with self.subTest(stored=stored):
                settings = Settings.model_validate({**OLD_STORED, "quality": stored})
                self.assertIs(settings.quality_tv, expected)
                self.assertIs(settings.quality_movie, expected)
                self.assertNotIn("quality", settings.model_dump())

    def test_new_keys_win_over_the_old_one(self) -> None:
        settings = Settings.model_validate(
            {"quality": "720p", "quality_tv": "1080p", "quality_movie": "2160p"}
        )
        self.assertIs(settings.quality_tv, QualityProfile.FULL_HD)
        self.assertIs(settings.quality_movie, QualityProfile.UHD)

    def test_defaults(self) -> None:
        settings = Settings()
        self.assertIs(settings.quality_tv, QualityProfile.FULL_HD)
        self.assertIs(settings.quality_movie, QualityProfile.FULL_HD)
        for name in SIZE_FIELDS:
            self.assertIsNone(getattr(settings, name))

    def test_sizes_as_typed(self) -> None:
        settings = Settings(
            size_tv_min_gb=" 2,5 ", size_tv_max_gb="4", size_movie_min_gb="", size_movie_max_gb=15
        )
        self.assertEqual(settings.size_tv_min_gb, 2.5)
        self.assertEqual(settings.size_tv_max_gb, 4.0)
        self.assertIsNone(settings.size_movie_min_gb)  # empty: no limit
        self.assertEqual(settings.size_movie_max_gb, 15.0)
        self.assertEqual(Settings.model_validate(settings.model_dump(mode="json")), settings)

    def test_bad_sizes(self) -> None:
        cases = {
            "size_tv_min_gb": ("lots", "Use a number, like 2.5"),
            "size_tv_max_gb": ("0", "Use a size above 0"),
            "size_movie_min_gb": (-3, "Use a size above 0"),
            "size_movie_max_gb": ("inf", "Use a size above 0"),
        }
        for name, (value, message) in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ValidationError) as caught:
                    Settings(**{name: value})
                errors = caught.exception.errors()
                self.assertEqual(errors[0]["loc"], (name,))
                self.assertIn(message, errors[0]["msg"])

    def test_the_first_size_cant_be_bigger(self) -> None:
        for low, high in (("size_tv_min_gb", "size_tv_max_gb"),
                          ("size_movie_min_gb", "size_movie_max_gb")):
            with self.subTest(field=high):
                with self.assertRaises(ValidationError) as caught:
                    Settings(**{low: 6, high: "5"})
                errors = caught.exception.errors()
                self.assertEqual(errors[0]["loc"], (high,))
                self.assertIn("The first number can't be bigger than the second", errors[0]["msg"])
                self.assertEqual(getattr(Settings(**{low: 5, high: 5}), high), 5.0)

    def test_card_size_defaults_to_m_and_a_stored_size_stays(self) -> None:
        self.assertIs(Settings().card_size, CardSize.M)
        self.assertIs(Settings.model_validate(OLD_STORED).card_size, CardSize.M)
        self.assertIs(Settings.model_validate({"card_size": "xl"}).card_size, CardSize.XL)

    def test_theme_follows_windows_by_default_also_for_older_settings(self) -> None:
        self.assertIs(Settings().theme_mode, ThemeMode.SYSTEM)
        self.assertIs(Settings.model_validate(OLD_STORED).theme_mode, ThemeMode.SYSTEM)

    def test_a_stored_theme_stays(self) -> None:
        for stored, expected in (
            ("dark", ThemeMode.DARK),
            ("light", ThemeMode.LIGHT),
            ("system", ThemeMode.SYSTEM),
            (" Light ", ThemeMode.LIGHT),
        ):
            with self.subTest(stored=stored):
                self.assertIs(Settings.model_validate({"theme_mode": stored}).theme_mode, expected)

    def test_an_unknown_theme_follows_windows(self) -> None:
        # A newer version's choice, say: no error, and the other settings stay.
        loaded = Settings.model_validate({"theme_mode": "sepia", "card_size": "xl"})
        self.assertIs(loaded.theme_mode, ThemeMode.SYSTEM)
        self.assertIs(loaded.card_size, CardSize.XL)


SIZE_FIELDS = ("size_tv_min_gb", "size_tv_max_gb", "size_movie_min_gb", "size_movie_max_gb")


class NewSettingsDefaultsTests(unittest.IsolatedAsyncioTestCase):
    """New settings start at qBittorrent and the Downloads folder where Windows has it; stored
    ones keep what they have, and a key they lack keeps the meaning it had."""

    async def database(self, stored: dict[str, Any]) -> Database:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "settings.db"
        await (await Database.open(path)).close()  # create the schema
        with contextlib.closing(sqlite3.connect(path)) as raw, raw:
            raw.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                [(key, json.dumps(value)) for key, value in stored.items()],
            )
        db = await Database.open(path)
        self.addAsyncCleanup(db.close)
        return db

    async def test_a_new_install_starts_at_qbittorrent(self) -> None:
        self.assertIs(Settings().remote_kind, RemoteKind.QBITTORRENT)
        db = await self.database({})
        self.assertIs((await db.settings.load()).remote_kind, RemoteKind.QBITTORRENT)

    async def test_stored_settings_without_the_key_keep_synology(self) -> None:
        db = await self.database(OLD_STORED)
        loaded = await db.settings.load()
        self.assertIs(loaded.remote_kind, RemoteKind.SYNOLOGY)
        await db.settings.save(loaded)  # and from then on it is stored
        self.assertIs((await db.settings.load()).remote_kind, RemoteKind.SYNOLOGY)

    async def test_a_new_install_starts_with_the_rolling_week(self) -> None:
        self.assertIs(Settings().calendar_layout, CalendarLayout.ROLLING)
        db = await self.database({})
        self.assertIs((await db.settings.load()).calendar_layout, CalendarLayout.ROLLING)

    async def test_stored_settings_without_a_calendar_view_keep_weeks(self) -> None:
        db = await self.database(OLD_STORED)
        loaded = await db.settings.load()
        self.assertIs(loaded.calendar_layout, CalendarLayout.WEEKS)
        await db.settings.save(loaded)  # and from then on it is stored
        self.assertIs((await db.settings.load()).calendar_layout, CalendarLayout.WEEKS)

    async def test_a_stored_calendar_view_stays(self) -> None:
        for layout in CalendarLayout:
            with self.subTest(layout=layout):
                db = await self.database({**OLD_STORED, "calendar_layout": layout.value})
                self.assertIs((await db.settings.load()).calendar_layout, layout)

    async def test_a_stored_program_stays(self) -> None:
        for kind in RemoteKind:
            with self.subTest(kind=kind):
                db = await self.database({**OLD_STORED, "remote_kind": kind.value})
                self.assertIs((await db.settings.load()).remote_kind, kind)

    async def test_download_station_keys_still_move(self) -> None:
        db = await self.database(DOWNLOAD_STATION_STORED)
        loaded = await db.settings.load()
        self.assertIs(loaded.remote_kind, RemoteKind.SYNOLOGY)
        self.assertEqual(loaded.remote_url, "http://192.168.1.20:5000")
        self.assertEqual(loaded.remote_password.get_secret_value(), "DSMPASS123")

    async def test_the_downloads_folder_where_windows_has_it(self) -> None:
        moved = r"D:\Users\Alex\Downloads"
        original = windows_user._known_downloads
        windows_user._known_downloads = lambda: moved
        self.addCleanup(setattr, windows_user, "_known_downloads", original)
        self.assertEqual(Settings().download_dir, Path(moved))
        new_install = await self.database({})
        self.assertEqual((await new_install.settings.load()).download_dir, Path(moved))
        # A stored folder stays as it is.
        db = await self.database(OLD_STORED)
        self.assertEqual((await db.settings.load()).download_dir, Path(r"Z:\watch"))


class SettingsStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_old_quality_moves_and_is_dropped_on_the_next_save(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "settings.db"
        await (await Database.open(path)).close()  # create the schema
        old = {**OLD_STORED, "quality": "720p"}
        with contextlib.closing(sqlite3.connect(path)) as raw, raw:
            raw.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                [(key, json.dumps(value)) for key, value in old.items()],
            )
        db = await Database.open(path)
        self.addAsyncCleanup(db.close)
        loaded = await db.settings.load()
        self.assertIs(loaded.quality_tv, QualityProfile.HD)
        self.assertIs(loaded.quality_movie, QualityProfile.HD)
        await db.settings.save(loaded)
        with contextlib.closing(sqlite3.connect(path)) as raw:
            rows = raw.execute("SELECT key, value FROM settings")
            stored = {row[0]: json.loads(row[1]) for row in rows}
        self.assertNotIn("quality", stored)
        self.assertEqual((stored["quality_tv"], stored["quality_movie"]), ("720p", "720p"))
        self.assertIsNone(stored["size_tv_min_gb"])
        self.assertEqual(await db.settings.load(), loaded)

    async def test_ds_keys_migrate_on_load_and_are_pruned_on_the_next_save(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "settings.db"
        await (await Database.open(path)).close()  # create the schema
        with contextlib.closing(sqlite3.connect(path)) as raw, raw:
            raw.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                [(key, json.dumps(value)) for key, value in DOWNLOAD_STATION_STORED.items()],
            )
        db = await Database.open(path)
        self.addAsyncCleanup(db.close)
        loaded = await db.settings.load()
        self.assertEqual(loaded.remote_url, "http://192.168.1.20:5000")
        self.assertEqual(loaded.remote_password.get_secret_value(), "DSMPASS123")
        await db.settings.save(loaded.model_copy(update={"weeks_to_show": 4}))
        with contextlib.closing(sqlite3.connect(path)) as raw:
            stored = {row[0]: json.loads(row[1]) for row in raw.execute("SELECT key, value FROM settings")}
        self.assertFalse([key for key in stored if key.startswith("ds_")])
        self.assertEqual(stored["remote_kind"], "synology")
        self.assertEqual(stored["remote_url"], "http://192.168.1.20:5000")
        self.assertEqual(stored["remote_username"], "beau")
        self.assertEqual(stored["remote_password"], "DSMPASS123")
        reloaded = await db.settings.load()
        self.assertEqual(reloaded.remote_password.get_secret_value(), "DSMPASS123")
        self.assertTrue(reloaded.remote_configured)

    async def test_round_trip_through_the_database(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = await Database.open(Path(tmp.name) / "settings.db")
        self.addAsyncCleanup(db.close)
        settings = Settings(
            remote_url="http://192.168.1.20:5000",
            remote_username="beau",
            remote_password="DSMPASS123",
            prowlarr_url="http://localhost:9696",
            prowlarr_api_key="abc123",
            remote_verify_tls=False,
            disabled_indexers=("yts",),
            theme_mode=ThemeMode.LIGHT,
        )
        await db.settings.save(settings)
        loaded = await db.settings.load()
        self.assertEqual(loaded, settings)
        self.assertEqual(loaded.remote_password.get_secret_value(), "DSMPASS123")

    async def test_films_places_round_trip_through_the_database(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        db = await Database.open(Path(tmp.name) / "settings.db")
        self.addAsyncCleanup(db.close)
        for films in (Path(r"\\nas\films"), None):
            with self.subTest(films=films):
                settings = Settings(movie_download_dir=films, movie_remote_destination="video/movies")
                await db.settings.save(settings)
                loaded = await db.settings.load()
                self.assertEqual(loaded, settings)
                self.assertEqual(loaded.movie_download_dir, films)

    async def test_retired_keys_are_ignored_on_load_and_removed_on_save(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "settings.db"
        await (await Database.open(path)).close()  # create the schema
        # A database written by an older version, with settings that no longer exist.
        with contextlib.closing(sqlite3.connect(path)) as raw, raw:
            raw.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                [
                    ("retired_limit", "500"),
                    ("retired_flag", "true"),
                    ("prev_weeks_to_show", "2"),
                    ("weeks_to_show", "4"),
                ],
            )
        db = await Database.open(path)
        self.addAsyncCleanup(db.close)
        loaded = await db.settings.load()
        self.assertEqual(loaded.weeks_to_show, 4)
        self.assertNotIn("retired_limit", loaded.model_dump())
        await db.settings.save(loaded)
        with contextlib.closing(sqlite3.connect(path)) as raw:
            keys = {row[0] for row in raw.execute("SELECT key FROM settings")}
        self.assertEqual(keys, set(Settings.model_fields))
        self.assertEqual(await db.settings.load(), loaded)


if __name__ == "__main__":
    unittest.main()


class WaitHoursTests(unittest.TestCase):
    def test_the_nearest_choice(self) -> None:
        from app.models.settings import AUTO_WAIT_CHOICES

        self.assertEqual(Settings().auto_wait_hours, 2)
        self.assertEqual(Settings(auto_wait_hours=6).auto_wait_hours, 6)
        self.assertEqual(Settings(auto_wait_hours=5).auto_wait_hours, 4)  # nearest, lower first
        self.assertEqual(Settings(auto_wait_hours=48).auto_wait_hours, 12)
        self.assertEqual(Settings(auto_wait_hours="soon").auto_wait_hours, 2)
        self.assertIn(Settings().auto_wait_hours, AUTO_WAIT_CHOICES)
