"""The Docker image's way back (app/image_guard.py): a copy before a migration, the right copy put
back when an older image starts after a newer one. Temporary folders and SQLite files only."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import image_guard
from app.config import IN_IMAGE_ENV
from app.image_guard import KEEP, PREVIOUS_DIR, guard, schema


def _make(path: Path, version: int, marker: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE IF NOT EXISTS t (v TEXT)")
        connection.execute("DELETE FROM t")
        connection.execute("INSERT INTO t VALUES (?)", (marker,))
        connection.execute(f"PRAGMA user_version = {version}")
        connection.commit()
    finally:
        connection.close()


def _marker(path: Path) -> str:
    connection = sqlite3.connect(path)
    try:
        return str(connection.execute("SELECT v FROM t").fetchone()[0])
    finally:
        connection.close()


class ImageGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.db = self.data / "airgrabber.db"
        self.previous = self.data / PREVIOUS_DIR

    def test_a_database_about_to_migrate_is_copied_first(self) -> None:
        _make(self.db, 12, "before")
        with self.assertLogs("app.image_guard", "INFO") as logs:
            guard(self.data, {self.db: 14})
        copy = self.previous / "airgrabber.db.v12"
        self.assertEqual((schema(copy), _marker(copy)), (12, "before"))
        self.assertEqual(schema(self.db), 12)  # the migration itself is the database's
        self.assertNotIn(str(self.data), "".join(logs.output))  # never a path

    def test_nothing_happens_at_the_same_schema_or_without_a_database(self) -> None:
        guard(self.data, {self.db: 14})
        _make(self.db, 14, "now")
        guard(self.data, {self.db: 14})
        self.assertFalse(self.previous.exists())

    def test_only_the_newest_copies_are_kept(self) -> None:
        for version in range(1, KEEP + 3):
            _make(self.db, version, f"v{version}")
            guard(self.data, {self.db: 99})
        kept = sorted(p.name for p in self.previous.iterdir())
        self.assertEqual(len(kept), KEEP)
        self.assertNotIn("airgrabber.db.v1", kept)

    def test_an_older_image_gets_the_copy_it_can_read_and_the_newer_is_kept(self) -> None:
        _make(self.db, 12, "v12")
        guard(self.data, {self.db: 14})  # 12 → 14 by the newer image
        _make(self.db, 14, "v14")
        with self.assertLogs("app.image_guard", "INFO"):
            guard(self.data, {self.db: 12})  # the older image starts again
        self.assertEqual((schema(self.db), _marker(self.db)), (12, "v12"))
        newer = self.data / "airgrabber.db.v14.newer"
        self.assertEqual(_marker(newer), "v14")

    def test_without_a_copy_it_starts_anew_and_keeps_the_newer(self) -> None:
        _make(self.db, 20, "v20")
        with self.assertLogs("app.image_guard", "WARNING"):
            guard(self.data, {self.db: 14})
        self.assertFalse(self.db.exists())
        self.assertEqual(_marker(self.data / "airgrabber.db.v20.newer"), "v20")

    def test_a_second_go_back_keeps_both_newer_files(self) -> None:
        for _ in range(2):
            _make(self.db, 20, "v20")
            guard(self.data, {self.db: 14})
        names = sorted(p.name for p in self.data.iterdir() if ".newer" in p.name)
        self.assertEqual(names, ["airgrabber.db.v20.newer", "airgrabber.db.v20.newer.2"])

    def test_a_failure_is_logged_and_the_start_goes_on(self) -> None:
        _make(self.db, 12, "x")
        with (
            mock.patch.object(image_guard, "_copy", side_effect=OSError("disk full")),
            self.assertLogs("app.image_guard", "WARNING") as logs,
        ):
            guard(self.data, {self.db: 14})
        self.assertIn("left as it is (OSError)", "".join(logs.output))


class UpdatesInTheImageTests(unittest.TestCase):
    def test_the_image_never_updates_itself(self) -> None:
        from app.services.updates import UpdateService

        service = UpdateService.__new__(UpdateService)
        service._dir = Path(tempfile.gettempdir()) / "no-tests-folder-here"
        with mock.patch.dict(os.environ, {IN_IMAGE_ENV: "1"}):
            self.assertFalse(service.installable)
        with mock.patch.dict(os.environ, {IN_IMAGE_ENV: ""}):
            self.assertTrue(service.installable)


if __name__ == "__main__":
    unittest.main()
