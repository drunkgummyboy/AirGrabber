"""Keeping the databases whole (app/db_guard.py): the check at every start, the repair of a damaged
file (salvage, then the newest good backup), one set of files each, the daily backup. The damaged
files are made here, in a temporary folder, from small databases of the real tables' shape; never a
real user's file."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from app import db_guard

DAY = date(2026, 12, 18)
EPISODES = 1500
SCHEMA = """
CREATE TABLE shows (id INTEGER PRIMARY KEY, name TEXT NOT NULL) STRICT;
CREATE TABLE episodes (
    id INTEGER PRIMARY KEY, show_id INTEGER NOT NULL REFERENCES shows (id) ON DELETE CASCADE,
    name TEXT NOT NULL
) STRICT;
CREATE INDEX ix_episodes_show ON episodes (show_id);
CREATE TABLE tracked_shows (
    profile_id INTEGER NOT NULL, show_id INTEGER NOT NULL REFERENCES shows (id) ON DELETE CASCADE,
    synced_at TEXT, PRIMARY KEY (profile_id, show_id)
) STRICT;
CREATE TABLE profiles (id INTEGER PRIMARY KEY, name TEXT NOT NULL) STRICT;
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
"""


def make_database(path: Path, *, wal: bool = True, version: int = 15) -> None:
    """A small database of the real tables' shape: 3 shows, many episodes, a person, a setting."""
    connection = sqlite3.connect(path)
    try:
        if wal:
            connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(SCHEMA)
        connection.executemany("INSERT INTO shows VALUES (?, ?)", [(1, "One"), (2, "Two"), (3, "Three")])
        connection.executemany(
            "INSERT INTO episodes VALUES (?, ?, ?)",
            [(number, 1 + number % 3, f"Episode number {number:05d} " + "x" * 40) for number in range(EPISODES)],
        )
        connection.executemany(
            "INSERT INTO tracked_shows VALUES (?, ?, ?)",
            [(1, 1, "2026-12-01"), (1, 2, "2026-12-02"), (2, 3, "2026-12-03")],
        )
        connection.execute("INSERT INTO profiles VALUES (1, 'Kim')")
        connection.execute("INSERT INTO settings VALUES ('language', 'nl')")
        connection.execute(f"PRAGMA user_version = {version}")
        connection.commit()
    finally:
        connection.close()


def damage_leaf_with(path: Path, text: bytes) -> None:
    """Overwrite the whole page that holds `text` with 0xFF: a b-tree page that isn't one."""
    data = bytearray(path.read_bytes())
    page_size = int.from_bytes(data[16:18], "big") or 65536
    at = bytes(data).find(text)
    assert at > 0, "the text isn't in the file"
    start = at // page_size * page_size
    data[start : start + page_size] = b"\xff" * page_size
    path.write_bytes(bytes(data))


def count(path: Path, table: str) -> int:
    connection = sqlite3.connect(path)
    try:
        return int(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
    finally:
        connection.close()


class GuardCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.database = self.root / "airgrabber.db"
        make_database(self.database)

    def aside(self) -> list[Path]:
        return sorted(
            path for path in self.root.glob("airgrabber.db.damaged-*") if not path.name.endswith(("-wal", "-shm"))
        )


class CheckTests(GuardCase):
    def test_a_sound_database_is_sound_and_left_alone(self) -> None:
        self.assertTrue(db_guard.is_sound(self.database))
        before = self.database.read_bytes()
        self.assertEqual(db_guard.at_start(self.root, [self.database], DAY), ())
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self.aside(), [])

    def test_a_file_that_isnt_there_is_sound(self) -> None:
        self.assertTrue(db_guard.is_sound(self.root / "none.db"))
        self.assertEqual(db_guard.at_start(self.root, [self.root / "none.db"], DAY), ())

    def test_a_damaged_page_is_found(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        self.assertFalse(db_guard.is_sound(self.database))
        self.assertFalse(db_guard.is_intact(self.database))

    def test_a_file_that_is_no_database_is_damaged(self) -> None:
        self.database.write_bytes(b"this is not a database" * 100)
        self.assertFalse(db_guard.is_sound(self.database))

    def test_a_locked_database_is_not_called_damaged(self) -> None:
        blocker = sqlite3.connect(self.database, isolation_level=None)
        try:
            blocker.execute("PRAGMA journal_mode = DELETE")
            blocker.execute("BEGIN EXCLUSIVE")
            self.assertTrue(db_guard.is_sound(self.database))
        finally:
            blocker.close()

    def test_what_says_malformed(self) -> None:
        self.assertTrue(db_guard.is_malformed(sqlite3.DatabaseError("database disk image is malformed")))
        self.assertTrue(db_guard.is_malformed(sqlite3.DatabaseError("file is not a database")))
        self.assertFalse(db_guard.is_malformed(sqlite3.OperationalError("database is locked")))
        self.assertFalse(db_guard.is_malformed(sqlite3.OperationalError("no such table: x")))
        self.assertFalse(db_guard.is_malformed(ValueError("malformed")))


class SalvageTests(GuardCase):
    def test_what_can_be_read_is_copied_and_the_rest_counted(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        target = self.root / "new.db"
        saved = db_guard.salvage(self.database, target)
        self.assertEqual(saved.schema, 15)
        self.assertGreater(saved.lost, 0)
        kept = count(target, "episodes")
        self.assertGreater(kept, EPISODES // 2)
        self.assertLess(kept, EPISODES)
        self.assertEqual(
            (count(target, "profiles"), count(target, "settings"), count(target, "tracked_shows")),
            (1, 1, 3),
        )
        self.assertTrue(db_guard.is_intact(target))
        connection = sqlite3.connect(target)
        try:
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 15)
        finally:
            connection.close()
        self.assertIn("ix_episodes_show", names)  # the indexes are built again

    def test_the_damaged_file_is_never_written_to(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        before = self.database.read_bytes()
        db_guard.salvage(self.database, self.root / "new.db")
        self.assertEqual(self.database.read_bytes(), before)

    def test_a_file_that_cant_say_its_tables_is_an_error(self) -> None:
        self.database.write_bytes(b"garbage" * 1000)
        with self.assertRaises(db_guard.SalvageError):
            db_guard.salvage(self.database, self.root / "new.db")


class RepairTests(GuardCase):
    def test_a_damaged_database_is_set_aside_and_rebuilt(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual((done.name, done.how, done.resync), ("airgrabber.db", "salvage", True))
        self.assertGreater(done.lost, 0)
        self.assertTrue(db_guard.is_sound(self.database))
        (aside,) = self.aside()
        self.assertEqual(aside.name, "airgrabber.db.damaged-20261218")
        # What the person made stays, the followed shows are fetched again (a cache).
        self.assertEqual(count(self.database, "profiles"), 1)
        self.assertEqual(count(self.database, "tracked_shows"), 3)
        connection = sqlite3.connect(self.database)
        try:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM tracked_shows WHERE synced_at IS NOT NULL").fetchone()[0],
                0,
            )
            self.assertEqual(
                connection.execute("SELECT value FROM settings WHERE key = 'language'").fetchone()[0], "nl"
            )
        finally:
            connection.close()

    def test_a_followed_show_whose_row_was_lost_comes_back_bare_for_the_sync(self) -> None:
        connection = sqlite3.connect(self.database)
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("DELETE FROM shows WHERE id = 3")
        connection.commit()
        connection.close()
        db_guard.mark_for_repair(self.root, "airgrabber.db")
        db_guard.at_start(self.root, [self.database], DAY)
        connection = sqlite3.connect(self.database)
        try:
            self.assertEqual(connection.execute("SELECT name FROM shows WHERE id = 3").fetchone()[0], "Show 3")
        finally:
            connection.close()

    def test_a_table_that_came_out_emptier_is_filled_from_the_newest_good_backup(self) -> None:
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "salvage")
        self.assertGreater(done.refilled, 0)
        self.assertEqual(count(self.database, "episodes"), EPISODES)

    def test_a_backup_of_another_layout_is_not_read_into_it(self) -> None:
        old = self.root / "backups"
        old.mkdir()
        make_database(old / "airgrabber-2026-12-17.db", version=14)
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.refilled, 0)

    def test_when_the_salvage_fails_the_newest_good_backup_goes_back(self) -> None:
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))
        self.database.write_bytes(b"garbage" * 2000)
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual((done.how, done.resync), ("backup", True))
        self.assertEqual(count(self.database, "episodes"), EPISODES)
        self.assertEqual(len(self.aside()), 1)

    def test_a_damaged_newest_backup_is_passed_over(self) -> None:
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=2))
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))
        newest = self.root / "backups" / "airgrabber-2026-12-17.db"
        damage_leaf_with(newest, b"Episode number 00700")
        found = db_guard.newest_good_backup(self.root, self.database)
        assert found is not None
        self.assertEqual(found.name, "airgrabber-2026-12-16.db")

    def test_with_nothing_to_save_it_starts_anew_and_keeps_the_damaged_file(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual((done.how, done.resync), ("new", False))
        self.assertFalse(self.database.exists())
        self.assertEqual(len(self.aside()), 1)

    def test_the_wal_goes_aside_with_its_database(self) -> None:
        keeper = sqlite3.connect(self.database)
        keeper.execute("INSERT INTO profiles VALUES (2, 'Sam')")
        keeper.commit()
        self.assertTrue((self.root / "airgrabber.db-wal").exists())
        damage_leaf_with(self.database, b"Episode number 00700")
        keeper.close()  # the file's own writer is gone, as at a start
        for extra in ("-wal", "-shm"):
            (self.root / ("airgrabber.db" + extra)).write_bytes(b"")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertFalse((self.root / "airgrabber.db-wal").exists() and (self.root / "airgrabber.db-wal").stat().st_size > 0)

    def test_a_repair_asked_for_by_a_running_copy_runs_once_at_the_next_start(self) -> None:
        db_guard.mark_for_repair(self.root, "airgrabber.db")
        db_guard.mark_for_repair(self.root, "airgrabber.db")  # a second time changes nothing
        self.assertEqual(db_guard.requested(self.root), {"airgrabber.db"})
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "salvage")
        self.assertEqual(db_guard.requested(self.root), frozenset())
        self.assertEqual(db_guard.at_start(self.root, [self.database], DAY), ())  # not again

    def test_the_repair_is_told_once(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        told = db_guard.take_report(self.root)
        self.assertEqual([one.name for one in told], ["airgrabber.db"])
        self.assertEqual(db_guard.take_report(self.root), ())
        self.assertFalse(db_guard.lost_nothing(told))

    def test_only_a_cache_lost_is_nothing_lost(self) -> None:
        db_guard.mark_for_repair(self.root, "airgrabber.db")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertTrue(db_guard.lost_nothing(db_guard.take_report(self.root)))

    def test_the_log_gives_names_and_counts_never_a_path_or_a_row(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        with self.assertLogs("app.db_guard", logging.INFO) as logs:
            db_guard.at_start(self.root, [self.database], DAY)
        text = "\n".join(logs.output)
        self.assertNotIn(self.tmp.name, text)
        self.assertNotIn("Episode number", text)
        self.assertNotIn("Kim", text)

    def test_nothing_in_the_check_raises(self) -> None:
        with mock.patch.object(db_guard, "reconcile", side_effect=RuntimeError("boom")):
            self.assertEqual(db_guard.at_start(self.root, [self.database], DAY), ())


ACCESS_SCHEMA = """
CREATE TABLE person_rights (profile_id INTEGER PRIMARY KEY, rights TEXT NOT NULL) STRICT;
CREATE TABLE approval_requests (id INTEGER PRIMARY KEY, profile_id INTEGER NOT NULL, thing TEXT NOT NULL) STRICT;
"""
TWO_DEVICES = '[{"id": "a"}, {"id": "b"}]'
ONE_DEVICE = '[{"id": "a"}]'


def add_access(path: Path, *, devices: str = TWO_DEVICES, people: int = 2) -> None:
    """Who may do what, as the real tables hold it: the paired devices (one settings value), each person's rights, and
    a waiting request."""
    connection = sqlite3.connect(path)
    try:
        connection.executescript(ACCESS_SCHEMA)
        connection.execute("INSERT OR IGNORE INTO profiles VALUES (2, 'Sam')")
        connection.execute("INSERT INTO settings VALUES ('phone_devices', ?)", (devices,))
        for person in range(1, people + 1):
            connection.execute("INSERT INTO person_rights VALUES (?, '{}')", (person,))
        connection.execute("INSERT INTO approval_requests VALUES (1, 2, 'a film')")
        connection.commit()
    finally:
        connection.close()


LEAST = '{"download":"ask","follow":"ask","tonight_add":true,"tonight_remove":"own","downloads":false,"forge":false,"settings":false}'


def rights_of(path: Path) -> dict[int, str]:
    connection = sqlite3.connect(path)
    try:
        return {int(row[0]): str(row[1]) for row in connection.execute("SELECT profile_id, rights FROM person_rights")}
    finally:
        connection.close()


def value_of(path: Path, key: str) -> str | None:
    connection = sqlite3.connect(path)
    try:
        row = connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])
    finally:
        connection.close()


class AccessIsNeverBroughtBackTests(GuardCase):
    """A repair that uses a backup (up to a day old, or older) must not bring back who may do what: a device removed or a
    person demoted after that backup would be let in again (security review of 4.2.0; owner 2026-12-23: "pair again")."""

    def setUp(self) -> None:
        super().setUp()
        add_access(self.database)
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))

    def live(self, sql: str) -> None:
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute(sql)
            connection.commit()
        finally:
            connection.close()

    def test_a_removed_person_and_their_rights_stay_gone_after_the_salvage_but_the_lists_stay(self) -> None:
        self.live("DELETE FROM person_rights WHERE profile_id = 2")
        self.live("DELETE FROM approval_requests")
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "salvage")
        self.assertEqual(rights_of(self.database), {1: "{}", 2: LEAST})  # Sam's old rights aren't put back
        self.assertEqual(count(self.database, "approval_requests"), 0)
        self.assertEqual(count(self.database, "profiles"), 2)  # a person keeps their lists
        self.assertEqual(count(self.database, "episodes"), EPISODES)  # the rest is filled as before

    def test_a_device_list_the_salvage_lost_is_not_filled_from_the_backup(self) -> None:
        self.live("DELETE FROM settings WHERE key = 'phone_devices'")
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertIsNone(value_of(self.database, "phone_devices"))

    def test_other_settings_are_still_filled_from_the_backup(self) -> None:
        connection = sqlite3.connect(self.root / "backups" / "airgrabber-2026-12-17.db")
        connection.execute("INSERT INTO settings VALUES ('theme', 'dark')")
        connection.commit()
        connection.close()
        self.live("DELETE FROM settings WHERE key = 'phone_devices'")
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(value_of(self.database, "theme"), "dark")
        self.assertIsNone(value_of(self.database, "phone_devices"))

    def test_a_device_list_that_survived_is_left_as_it_is(self) -> None:
        self.live(f"UPDATE settings SET value = '{ONE_DEVICE}' WHERE key = 'phone_devices'")  # b was removed
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(value_of(self.database, "phone_devices"), ONE_DEVICE)

    def test_the_whole_backup_comes_back_without_devices_rights_or_requests(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "backup")
        self.assertIsNone(value_of(self.database, "phone_devices"))
        self.assertEqual(rights_of(self.database), {1: LEAST, 2: LEAST})  # nobody keeps what the backup said
        self.assertEqual(count(self.database, "approval_requests"), 0)
        self.assertEqual(count(self.database, "profiles"), 2)  # people stay: their lists hang on them
        self.assertEqual(count(self.database, "tracked_shows"), 3)
        self.assertEqual(value_of(self.database, "language"), "nl")
        self.assertEqual(count(self.database, "episodes"), EPISODES)
        self.assertTrue(db_guard.is_sound(self.database))

    def test_a_person_a_repair_brings_back_has_a_family_s_rights_not_the_old_migration_s(self) -> None:
        self.live("DELETE FROM profiles WHERE id = 2")
        self.live("DELETE FROM person_rights WHERE profile_id = 2")
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(count(self.database, "profiles"), 2)  # back, with their lists
        self.assertEqual(rights_of(self.database)[2], LEAST)  # asks first; never a manager, never download = yes

    def test_devices_tied_to_a_person_a_repair_brings_back_are_unpaired(self) -> None:
        devices = '[{"id": "a", "profile_id": 1}, {"id": "b", "profile_id": 2}]'
        self.live(f"UPDATE settings SET value = '{devices}' WHERE key = 'phone_devices'")
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))  # a newer backup, same devices
        self.live("DELETE FROM profiles WHERE id = 2")
        self.live("DELETE FROM person_rights WHERE profile_id = 2")
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(json.loads(value_of(self.database, "phone_devices") or "[]"), [{"id": "a", "profile_id": 1}])
        self.assertTrue(done.forgot_access)

    def test_devices_of_people_who_stayed_are_left_alone(self) -> None:
        devices = '[{"id": "a", "profile_id": 1}, {"id": "b", "profile_id": 2}]'
        self.live(f"UPDATE settings SET value = '{devices}' WHERE key = 'phone_devices'")
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(json.loads(value_of(self.database, "phone_devices") or "[]"), json.loads(devices))

    def test_a_device_list_that_cannot_be_read_goes_when_a_person_comes_back(self) -> None:
        self.live("UPDATE settings SET value = 'not json' WHERE key = 'phone_devices'")
        self.live("DELETE FROM profiles WHERE id = 2")
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertIsNone(value_of(self.database, "phone_devices"))

    def test_those_rights_are_what_a_new_person_starts_with(self) -> None:
        from app.models.rights import FAMILY

        self.assertEqual(json.loads(LEAST), json.loads(FAMILY.model_dump_json()))
        self.assertEqual(db_guard.LEAST_RIGHTS, LEAST)

    def test_a_backup_is_never_at_the_live_path_before_it_is_cleaned(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        real = db_guard._forget_access
        seen: list[bool] = []

        def watched(path: Path) -> bool:
            seen.append(self.database.exists())
            return real(path)

        with mock.patch.object(db_guard, "_forget_access", watched):
            db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(seen, [False])

    def test_a_cleaning_that_fails_leaves_no_database_rather_than_an_unclean_one(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        with mock.patch.object(db_guard, "_forget_access", side_effect=sqlite3.OperationalError("boom")):
            (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual((done.how, done.forgot_access), ("new", False))
        self.assertFalse(self.database.exists())
        self.assertEqual(list(self.root.glob("airgrabber.db.rebuilding*")), [])
        self.assertEqual(value_of(self.root / "backups" / "airgrabber-2026-12-17.db", "phone_devices"), TWO_DEVICES)

    def test_a_top_up_that_cannot_give_the_rest_rights_fails_instead_of_leaving_them_open(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        with mock.patch.object(db_guard, "_least_rights_for_the_rest", side_effect=sqlite3.OperationalError("boom")):
            with self.assertRaises(sqlite3.OperationalError):
                db_guard.fill_from(self.database, self.root / "backups" / "airgrabber-2026-12-17.db")

    def test_the_backup_itself_is_never_changed(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        db_guard.at_start(self.root, [self.database], DAY)
        kept = self.root / "backups" / "airgrabber-2026-12-17.db"
        self.assertEqual(value_of(kept, "phone_devices"), TWO_DEVICES)
        self.assertEqual(count(kept, "person_rights"), 2)

    def test_the_person_is_told_when_access_was_forgotten(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertTrue(done.forgot_access)
        (told,) = db_guard.take_report(self.root)
        self.assertTrue(told.forgot_access)  # through the report file, to the notice

    def test_a_salvage_that_holds_back_a_device_list_says_so_too(self) -> None:
        self.live("DELETE FROM settings WHERE key = 'phone_devices'")
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertTrue(done.forgot_access)

    def test_a_repair_with_no_access_to_forget_says_nothing(self) -> None:
        for path in (self.root / "backups").glob("airgrabber-*.db"):
            path.unlink()
        self.live("DELETE FROM person_rights")
        self.live("DELETE FROM approval_requests")
        self.live("UPDATE settings SET value = '[]' WHERE key = 'phone_devices'")
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))  # a backup with nothing to hold back
        damage_leaf_with(self.database, b"Episode number 00700")
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "salvage")
        self.assertFalse(done.forgot_access)

    def test_a_backup_with_empty_access_forgets_nothing(self) -> None:
        for path in (self.root / "backups").glob("airgrabber-*.db"):
            path.unlink()
        for stem in ("person_rights", "approval_requests"):
            self.live(f"DELETE FROM {stem}")
        self.live("UPDATE settings SET value = '[]' WHERE key = 'phone_devices'")
        db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=1))
        self.database.write_bytes(b"garbage" * 2000)
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "backup")
        self.assertFalse(done.forgot_access)

    def test_a_database_without_those_tables_is_repaired_as_before(self) -> None:
        other = self.root / "forge.db"
        make_database(other)
        db_guard.backup_now(self.root, [other], DAY - timedelta(days=1))
        other.write_bytes(b"garbage" * 2000)
        (done,) = db_guard.at_start(self.root, [other], DAY)
        self.assertEqual((done.how, done.forgot_access), ("backup", False))
        self.assertEqual(count(other, "episodes"), EPISODES)

    def test_the_log_still_gives_no_row(self) -> None:
        self.database.write_bytes(b"garbage" * 2000)
        with self.assertLogs("app.db_guard", logging.INFO) as logs:
            db_guard.at_start(self.root, [self.database], DAY)
        text = "\n".join(logs.output)
        self.assertNotIn('"id": "a"', text)
        self.assertNotIn("Sam", text)


class OneSetOfFilesTests(GuardCase):
    def physical(self, where: dict[str, str]) -> mock._patch:  # type: ignore[type-arg]
        return mock.patch.object(db_guard, "_physical_parent", lambda path: where.get(path.name))

    def test_a_wal_in_another_place_than_its_database_is_set_aside(self) -> None:
        for extra in ("-wal", "-shm"):
            (self.root / ("airgrabber.db" + extra)).write_bytes(b"stray")
        where = {"airgrabber.db": "private", "airgrabber.db-wal": "real", "airgrabber.db-shm": "real"}
        with self.physical(where):
            self.assertEqual(db_guard.reconcile([self.database], DAY), 2)
        self.assertFalse((self.root / "airgrabber.db-wal").exists())
        self.assertEqual((self.root / "airgrabber.db-wal.stray-20261218").read_bytes(), b"stray")
        self.assertEqual((self.root / "airgrabber.db-shm.stray-20261218").read_bytes(), b"stray")
        self.assertTrue(self.database.exists())

    def test_files_that_belong_together_stay(self) -> None:
        (self.root / "airgrabber.db-wal").write_bytes(b"mine")
        where = {"airgrabber.db": "real", "airgrabber.db-wal": "real"}
        with self.physical(where):
            self.assertEqual(db_guard.reconcile([self.database], DAY), 0)
        self.assertEqual((self.root / "airgrabber.db-wal").read_bytes(), b"mine")

    def test_a_second_stray_keeps_both(self) -> None:
        where = {"airgrabber.db": "private", "airgrabber.db-wal": "real"}
        for text in (b"first", b"second"):
            (self.root / "airgrabber.db-wal").write_bytes(text)
            with self.physical(where):
                db_guard.reconcile([self.database], DAY)
        self.assertEqual(
            sorted(path.name for path in self.root.glob("airgrabber.db-wal.stray-*")),
            ["airgrabber.db-wal.stray-20261218", "airgrabber.db-wal.stray-20261218-2"],
        )

    def test_without_a_split_realpath_finds_the_same_folder_for_all(self) -> None:
        (self.root / "airgrabber.db-wal").write_bytes(b"mine")
        self.assertEqual(db_guard.reconcile([self.database], DAY), 0)

    def test_a_start_sets_the_strays_aside_before_it_checks(self) -> None:
        (self.root / "airgrabber.db-wal").write_bytes(b"garbage that would corrupt the file")
        where = {"airgrabber.db": "private", "airgrabber.db-wal": "real"}
        with self.physical(where):
            self.assertEqual(db_guard.at_start(self.root, [self.database], DAY), ())
        self.assertTrue(db_guard.is_sound(self.database))


class CopyTests(GuardCase):
    def test_a_copy_has_what_is_still_only_in_the_wal(self) -> None:
        keeper = sqlite3.connect(self.database)
        try:
            keeper.execute("PRAGMA wal_autocheckpoint = 0")
            keeper.execute("INSERT INTO profiles VALUES (2, 'Sam')")
            keeper.commit()
            target = self.root / "copy.db"
            db_guard.copy_database(self.database, target)
            self.assertEqual(count(target, "profiles"), 2)
        finally:
            keeper.close()
        self.assertFalse((self.root / "copy.db.part").exists())


class BackupTests(GuardCase):
    def test_one_backup_a_day_that_passes_the_check(self) -> None:
        forge = self.root / "forge"
        forge.mkdir()
        make_database(forge / "forge.db")
        result = db_guard.backup_now(self.root, [self.database, forge / "forge.db"], DAY)
        self.assertEqual((result.made, result.kept, result.failed), (2, 0, 0))
        folder = self.root / "backups"
        self.assertEqual(
            sorted(path.name for path in folder.iterdir()),
            ["airgrabber-2026-12-18.db", "forge-2026-12-18.db"],
        )
        self.assertTrue(db_guard.is_intact(folder / "airgrabber-2026-12-18.db"))
        again = db_guard.backup_now(self.root, [self.database, forge / "forge.db"], DAY)
        self.assertEqual((again.made, again.kept), (0, 2))

    def test_the_last_seven_are_kept(self) -> None:
        for back in range(10, -1, -1):
            db_guard.backup_now(self.root, [self.database], DAY - timedelta(days=back))
        names = sorted(path.name for path in (self.root / "backups").iterdir())
        self.assertEqual(len(names), db_guard.KEEP_BACKUPS)
        self.assertEqual(names[-1], "airgrabber-2026-12-18.db")
        self.assertEqual(names[0], "airgrabber-2026-12-12.db")

    def test_a_copy_that_fails_the_check_is_thrown_away(self) -> None:
        with mock.patch.object(db_guard, "is_intact", return_value=False):
            result = db_guard.backup_now(self.root, [self.database], DAY)
        self.assertEqual((result.made, result.failed), (0, 1))
        self.assertEqual(list((self.root / "backups").iterdir()), [])
        self.assertEqual(db_guard.requested(self.root), frozenset())

    def test_a_damaged_live_database_is_not_backed_up_and_is_marked(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        result = db_guard.backup_now(self.root, [self.database], DAY)
        self.assertEqual(result.damaged, ("airgrabber.db",))
        self.assertEqual(list((self.root / "backups").iterdir()) if (self.root / "backups").exists() else [], [])
        self.assertEqual(db_guard.requested(self.root), {"airgrabber.db"})

    def test_a_backup_that_went_bad_is_made_again(self) -> None:
        db_guard.backup_now(self.root, [self.database], DAY)
        bad = self.root / "backups" / "airgrabber-2026-12-18.db"
        damage_leaf_with(bad, b"Episode number 00700")
        result = db_guard.backup_now(self.root, [self.database], DAY)
        self.assertEqual(result.made, 1)
        self.assertTrue(db_guard.is_intact(bad))

    def test_no_database_no_backup(self) -> None:
        self.assertEqual(db_guard.backup_now(self.root, [self.root / "none.db"], DAY), db_guard.Backups())
        self.assertFalse((self.root / "backups").exists())

    def test_the_log_gives_counts_only(self) -> None:
        with self.assertLogs("app.db_guard", logging.INFO) as logs:
            db_guard.backup_now(self.root, [self.database], DAY)
        self.assertNotIn(self.tmp.name, "\n".join(logs.output))


class WholeRealFileSetTests(unittest.TestCase):
    """The default `os.path.realpath` on a normal folder: no split."""

    def test_the_physical_folder_is_the_folder_itself(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "a.db"
            file.write_bytes(b"x")
            self.assertEqual(
                db_guard._physical_parent(file), os.path.normcase(os.path.dirname(os.path.realpath(file)))
            )
            self.assertIsNone(db_guard._physical_parent(Path(folder) / "none"))


if __name__ == "__main__":
    unittest.main()
