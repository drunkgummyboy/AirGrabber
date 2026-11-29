"""The whole move: the PC makes its file (app/services/server_move.py), the server takes it in at
its first start (app/server_import.py). Temporary folders and real SQLite files only."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.config import AppPaths
from app.server_import import import_bundle
from app.services.server_move import make_bundle
from app.services.server_paths import PathPair
from tests.test_server_import import _create_airgrabber, _create_forge, _rows, _write

SERIES = "\\\\Owner-NAS\\video\\series"
FILE = SERIES + "\\The Ark (2023)\\Season 01\\The Ark S01E01.mkv"


def _settings(path: Path) -> dict[str, Any]:
    return {key: json.loads(value) for key, value in _rows(path, "SELECT key, value FROM settings")}


class RoundTripTests(unittest.TestCase):
    def test_what_the_pc_makes_the_server_takes_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pc = AppPaths(Path(tmp) / "pc")
            pc.forge.mkdir(parents=True)
            _create_airgrabber(pc.database)
            _create_forge(pc.forge / "forge.db")
            _write(
                pc.database,
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                [
                    ("series_folders", json.dumps([SERIES])),
                    ("plex_token", json.dumps("a-plex-token")),
                    ("client_only", json.dumps(True)),
                ],
            )
            columns = [row[1] for row in _rows(pc.database, "PRAGMA table_info(library_files)")]
            self.assertIn("path", columns)
            if "path" in columns:  # the folder library's files, keyed by their path
                values: dict[str, object] = {name: "" for name in columns}
                values.update({"path": FILE})
                for name in columns:  # numbers where the schema wants them
                    kind = next(
                        r[2] for r in _rows(pc.database, "PRAGMA table_info(library_files)")
                        if r[1] == name
                    )
                    if "INT" in kind.upper() or "REAL" in kind.upper():
                        values[name] = 0
                _write(
                    pc.database,
                    f"INSERT INTO library_files ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' for _ in columns)})",
                    [tuple(values[name] for name in columns)],
                )
            phone = pc.root / "phone"
            phone.mkdir()
            (phone / "certificate.pem").write_text("cert")
            (phone / "key.pem").write_text("key")

            bundle = asyncio.run(make_bundle(pc, [PathPair(SERIES, "/media/series")], posters=False))

            server = Path(tmp) / "server"
            (server / "import").mkdir(parents=True)
            shutil.copy(bundle, server / "import" / bundle.name)
            result = import_bundle(server)

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.outcome, "imported")
            settings = _settings(server / "airgrabber.db")
            self.assertEqual(settings["series_folders"], ["/media/series"])
            self.assertNotIn("plex_token", settings)  # never left the PC
            self.assertNotIn("client_only", settings)  # the PC's own switch
            self.assertIs(settings["phone_connection_on"], True)  # the server's only way in
            if "path" in columns:
                self.assertEqual(
                    [row[0] for row in _rows(server / "airgrabber.db", "SELECT path FROM library_files")],
                    ["/media/series/The Ark (2023)/Season 01/The Ark S01E01.mkv"],
                )
            self.assertEqual((server / "phone" / "key.pem").read_text(), "key")
            self.assertTrue((server / "forge" / "forge.db").exists())
            self.assertEqual(
                [p.name for p in (server / "import").iterdir()], ["done-" + _day(bundle) + "-" + bundle.name]
            )


def _day(bundle: Path) -> str:
    return bundle.stem.removeprefix("server-move-")


if __name__ == "__main__":
    unittest.main()
