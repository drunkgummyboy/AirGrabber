"""`python -m tools.nightwatch_copy` (tools/nightwatch_copy.py): the test copy's data folder,
seeded from the real one. Temporary folders only, never this PC's."""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.database import MIGRATIONS, Database, SettingsRepository
from app.forge.db.database import Database as ForgeDatabase
from app.forge.db.settings import SettingsRepo
from app.forge.models.settings import ForgeSettings
from app.models import PairedPhone

# Imported by name: mypy reads tools/ as top-level modules (it has no __init__.py).
nightwatch_copy: Any = importlib.import_module("tools.nightwatch_copy")

V13 = 13  # the schema of 4.0.0, which the real folder has
TOKEN = "secret-plex-token"
PHONE = PairedPhone(
    id="d1", name="Phone", token_hash="0" * 64, profile_id=1,
    paired_at=datetime(2026, 12, 1, tzinfo=UTC),
)


def files(folder: Path) -> list[str]:
    return sorted(
        p.relative_to(folder).as_posix() for p in folder.rglob("*")
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))
    )


class CopyCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.real = Path(temp.name, "AirGrabber")
        self.dest = Path(temp.name, "AirGrabber Nightwatch")
        self.real.mkdir()

        stored: dict[str, Any] = {
            "plex_token": TOKEN, "language": "nl", "remote_kind": "qbittorrent",
            "phone_devices": [PHONE.model_dump(mode="json")], "phone_pc_id": "realpc",
            "phone_fingerprint": "f" * 64, "phone_port": 58760, "phone_connection_on": True,
            "start_with_windows": True, "open_with_player": True, "away_on": True,
            "away_signed_in": True, "away_firewall": "58760",
        }
        # As a running 4.0.0: WAL, the newest rows not yet in the database file itself.
        conn = sqlite3.connect(self.real / "airgrabber.db", isolation_level=None)
        self.addCleanup(conn.close)
        conn.execute("PRAGMA journal_mode = WAL")
        for script in MIGRATIONS[:V13]:
            conn.executescript(script)
        conn.execute(f"PRAGMA user_version = {V13}")
        conn.executemany(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            [(key, json.dumps(value)) for key, value in stored.items()],
        )

        forge = await ForgeDatabase.open(self.real / "forge" / "forge.db")
        await SettingsRepo(forge).save(ForgeSettings(automatic="on"))
        await forge.close()

        for name, content in (
            ("prowlarr/data/config.xml", "<Config/>"),
            ("prowlarr/app/Prowlarr.exe", "program"),
            ("prowlarr/prowlarr.pid", "1234"),
            ("phone/certificate.pem", "cert"),
            ("phone/key.pem", "key"),
            ("phone-copies/film.mp4", "film"),
            ("logs/airgrabber.log", "log"),
            ("tailscale/state/node", "keys"),
            ("posters/a.jpg", "poster"),
            ("this-pc.json", "{}"),
            ("download-queue.json", "{}"),
            ("airgrabber.lock", ""),
        ):
            path = self.real / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        search = sqlite3.connect(self.real / "prowlarr" / "data" / "prowlarr.db")
        search.execute("CREATE TABLE Indexers (name TEXT)")
        search.execute("INSERT INTO Indexers VALUES ('a site')")
        search.commit()
        search.close()

    async def settings_of_the_copy(self) -> Any:
        db = await Database.open(self.dest / "airgrabber.db")  # as the test copy's first start
        try:
            return await SettingsRepository(db).load()
        finally:
            await db.close()


class SeedTests(CopyCase):
    async def test_only_what_the_test_copy_needs_comes_along(self) -> None:
        nightwatch_copy.seed(self.real, self.dest)
        self.assertEqual(
            files(self.dest),
            ["airgrabber.db", "forge/forge.db", "posters/a.jpg",
             "prowlarr/data/config.xml", "prowlarr/data/prowlarr.db"],
        )

    async def test_sign_ins_and_choices_come_along_pairings_dont(self) -> None:
        nightwatch_copy.seed(self.real, self.dest)
        settings = await self.settings_of_the_copy()
        self.assertEqual(settings.plex_token.get_secret_value(), TOKEN)
        self.assertEqual(settings.language.value, "nl")
        self.assertEqual(settings.phone_devices, ())
        self.assertEqual(
            (settings.phone_pc_id, settings.phone_fingerprint, settings.phone_port), ("", "", 0)
        )
        self.assertTrue(settings.phone_connection_on)

    async def test_nothing_in_the_copy_acts_on_what_the_real_one_does(self) -> None:
        nightwatch_copy.seed(self.real, self.dest)
        settings = await self.settings_of_the_copy()
        assert settings.auto_paused_until is not None
        self.assertGreater(settings.auto_paused_until.year, 2090)
        self.assertEqual(
            (settings.start_with_windows, settings.open_with_player, settings.away_on,
             settings.away_signed_in, settings.away_firewall),
            (False, False, False, False, ""),
        )
        forge = await ForgeDatabase.open(self.dest / "forge" / "forge.db")
        try:
            self.assertEqual((await SettingsRepo(forge).load()).automatic, "off")
        finally:
            await forge.close()

    async def test_the_real_folder_is_left_as_it_was(self) -> None:
        def snapshot() -> dict[str, bytes]:
            return {name: (self.real / name).read_bytes() for name in files(self.real)}

        wal = (self.real / "airgrabber.db-wal").read_bytes()
        before = snapshot()
        nightwatch_copy.seed(self.real, self.dest)
        self.assertEqual(snapshot(), before)
        self.assertEqual((self.real / "airgrabber.db-wal").read_bytes(), wal)
        # A database that was closed cleanly gets no new files beside it.
        self.assertEqual(list(self.real.rglob("forge.db-*")), [])
        self.assertEqual(list(self.real.rglob("prowlarr.db-*")), [])

    async def test_a_copy_that_exists_is_never_written_over(self) -> None:
        nightwatch_copy.seed(self.real, self.dest)
        with self.assertRaises(nightwatch_copy.SeedError):
            nightwatch_copy.seed(self.real, self.dest)

    async def test_it_refuses_to_write_into_the_real_folder(self) -> None:
        for dest in (self.real, self.real / "copy", self.real.parent):
            with self.assertRaises(nightwatch_copy.SeedError):
                nightwatch_copy.seed(self.real, dest)

    async def test_without_a_real_database_there_is_nothing_to_copy(self) -> None:
        with self.assertRaises(nightwatch_copy.SeedError):
            nightwatch_copy.seed(self.real / "nowhere", self.dest)
        self.assertFalse(self.dest.exists())


class CommandTests(CopyCase):
    def run_tool(self, *arguments: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = nightwatch_copy.main(list(arguments))
        return code, out.getvalue()

    async def test_it_says_counts_only(self) -> None:
        code, said = self.run_tool(str(self.dest), "--source", str(self.real))
        self.assertEqual(code, 0)
        self.assertIn("3 databases", said)
        self.assertIn("1 poster", said)
        for private in (TOKEN, str(self.real), str(self.dest), "a site"):
            self.assertNotIn(private, said)

    async def test_a_refusal_is_a_sentence_and_code_1(self) -> None:
        code, said = self.run_tool(str(self.real), "--source", str(self.real))
        self.assertEqual(code, 1)
        self.assertNotIn(str(self.real), said)
        self.assertNotIn("Traceback", said)


if __name__ == "__main__":
    unittest.main()
