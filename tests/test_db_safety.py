"""The databases' safety in the app (app/services/db_safety.py and where it is wired): a damaged file
met while running is noted once and repaired at the next start, what a start repaired is told once
(the bell and the sentence), the daily backup loop, and the copies of a live database that are
never kept damaged (update_guard, image_guard)."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from app import db_guard, image_guard, update_guard
from app.database import Database
from app.forge.db.database import Database as ForgeDatabase
from app.i18n import Language, set_language
from app.services.background import TASK_NAMES
from app.services.db_safety import DatabaseSafety, repaired_words
from app.services.notice_store import KEPT_KINDS
from app.services.notices import Notice, Notices
from tests.test_db_guard import DAY, damage_leaf_with, make_database

MALFORMED = sqlite3.DatabaseError("database disk image is malformed")


def repair(
    how: str = "salvage",
    lost: int = 0,
    resync: bool = True,
    name: str = "airgrabber.db",
    forgot_access: bool = False,
) -> db_guard.Repair:
    return db_guard.Repair(
        name=name, how=how, lost=lost, refilled=0, resync=resync, forgot_access=forgot_access
    )


class SafetyCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(db_guard.watch, self.root)  # unset again: a later test notes nothing
        self.addCleanup(lambda: db_guard._seen.clear())
        set_language(Language.EN)
        self.notices = Notices()
        self.heard: list[Notice] = []
        self.notices.subscribe(self.heard.append)
        self.database = self.root / "airgrabber.db"
        make_database(self.database)
        self.safety = DatabaseSafety(self.root, [self.database], self.notices)


class WiringTests(unittest.TestCase):
    def test_the_two_kinds_are_kept_for_the_bell(self) -> None:
        self.assertLessEqual({"database_repaired", "database_damaged"}, KEPT_KINDS)

    def test_the_backup_is_one_of_the_background_loops(self) -> None:
        self.assertIn("db-backup", TASK_NAMES)


class WordsTests(unittest.TestCase):
    def setUp(self) -> None:
        set_language(Language.EN)
        self.addCleanup(set_language, Language.EN)

    def test_nothing_lost(self) -> None:
        self.assertEqual(
            repaired_words([repair()]),
            "AirGrabber found damage in its database and repaired it. Nothing you made was lost.",
        )

    def test_some_rows_lost_means_lists_fetched_again(self) -> None:
        self.assertEqual(
            repaired_words([repair(lost=3)]),
            "AirGrabber found damage in its database and repaired it. Some episode lists are being fetched again.",
        )

    def test_a_backup_put_back_and_a_new_start_are_said_as_they_are(self) -> None:
        self.assertIn("newest backup", repaired_words([repair("backup")]))
        self.assertIn("started a new one", repaired_words([repair("new", resync=False)]))
        self.assertIn("started a new one", repaired_words([repair(), repair("new", name="forge.db")]))

    def test_dutch(self) -> None:
        set_language(Language.NL)
        self.assertIn("hersteld", repaired_words([repair()]))

    def test_forgotten_access_is_said_after_whatever_else_happened(self) -> None:
        said = repaired_words([repair("backup", forgot_access=True)])
        self.assertIn("newest backup", said)
        self.assertTrue(
            said.endswith(
                "Paired phones were forgotten for safety: pair them again, and check under People who may do what."
            )
        )
        self.assertIn("pair them again", repaired_words([repair(forgot_access=True)]))

    def test_it_is_not_nothing_lost_when_access_was_forgotten(self) -> None:
        self.assertFalse(db_guard.lost_nothing([repair(forgot_access=True)]))
        self.assertNotIn("Nothing you made was lost", repaired_words([repair(forgot_access=True)]))

    def test_access_forgotten_in_dutch(self) -> None:
        set_language(Language.NL)
        said = repaired_words([repair(forgot_access=True)])
        self.assertIn("Gekoppelde telefoons zijn voor de veiligheid vergeten", said)
        self.assertNotIn("Paired phones", said)


class PostingTests(SafetyCase):
    def posted(self) -> list[tuple[str, dict[str, object]]]:
        return [(notice.kind, dict(notice.values)) for notice in self.heard]

    async def test_a_repair_is_kept_for_the_bell_with_plain_values(self) -> None:
        self.safety.post_repaired([repair(lost=2)])
        self.assertEqual(
            self.posted(),
            [
                (
                    "database_repaired",
                    {"nothing_lost": 0, "resync": 1, "from_backup": 0, "fresh": 0, "forge": 0, "access_forgotten": 0},
                )
            ],
        )

    async def test_forgotten_access_is_in_the_notice(self) -> None:
        self.safety.post_repaired([repair("backup", forgot_access=True)])
        (_, values), = self.posted()
        self.assertEqual((values["access_forgotten"], values["from_backup"]), (1, 1))

    async def test_a_forge_repair_says_so(self) -> None:
        self.safety.post_repaired([repair(name="forge.db", resync=False)])
        (_, values), = self.posted()
        self.assertEqual((values["forge"], values["nothing_lost"], values["resync"]), (1, 1, 0))

    async def test_nothing_repaired_says_nothing(self) -> None:
        self.safety.post_repaired([])
        self.assertEqual(self.posted(), [])

    async def test_a_damaged_file_met_while_running_is_told_once(self) -> None:
        self.safety.found("airgrabber.db")
        self.safety.found("airgrabber.db")
        self.assertEqual(self.posted(), [("database_damaged", {"forge": 0})])

    async def test_the_repair_of_a_start_is_taken_once(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(len(self.safety.take_repair()), 1)
        self.assertEqual(self.safety.take_repair(), ())


class RunningDamageTests(SafetyCase):
    async def test_the_database_notes_a_malformed_file_once_and_marks_it(self) -> None:
        told: list[str] = []
        db_guard.watch(self.root, told.append)
        db = await Database.open(self.root / "live.db")
        self.addAsyncCleanup(db.close)
        with mock.patch.object(db._conn, "execute_fetchall", side_effect=MALFORMED):
            for _ in range(3):
                with self.assertRaises(sqlite3.DatabaseError):
                    await db.fetch_all("SELECT 1")
        self.assertEqual(told, ["live.db"])
        self.assertEqual(db_guard.requested(self.root), {"live.db"})

    async def test_a_lock_or_a_missing_table_is_not_damage(self) -> None:
        told: list[str] = []
        db_guard.watch(self.root, told.append)
        db = await Database.open(self.root / "live.db")
        self.addAsyncCleanup(db.close)
        with self.assertRaises(sqlite3.OperationalError):
            await db.fetch_all("SELECT * FROM no_such_table")
        with mock.patch.object(db._conn, "execute_fetchall", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                await db.fetch_all("SELECT 1")
        self.assertEqual((told, db_guard.requested(self.root)), ([], frozenset()))

    async def test_a_transaction_that_meets_damage_notes_it_too(self) -> None:
        told: list[str] = []
        db_guard.watch(self.root, told.append)
        db = await Database.open(self.root / "live.db")
        self.addAsyncCleanup(db.close)
        with self.assertRaises(sqlite3.DatabaseError):
            async with db.transaction() as conn:
                raise MALFORMED
        self.assertEqual(told, ["live.db"])
        async with db.transaction() as conn:  # the connection is usable after the rollback
            await conn.execute("CREATE TABLE ok (x INTEGER)")

    async def test_forges_database_does_the_same(self) -> None:
        told: list[str] = []
        db_guard.watch(self.root, told.append)
        db = await ForgeDatabase.open(self.root / "forge" / "forge.db")
        self.addAsyncCleanup(db.close)
        with mock.patch.object(db._conn, "execute_fetchall", side_effect=MALFORMED):
            with self.assertRaises(sqlite3.DatabaseError):
                await db.fetch_all("SELECT 1")
        self.assertEqual(told, ["forge.db"])

    async def test_without_a_watch_nothing_is_marked(self) -> None:
        db_guard.watch(self.root)  # `told` unset: still marks
        db_guard._root = None  # as in a test or a tool that never ran Services.create
        db = await Database.open(self.root / "live.db")
        self.addAsyncCleanup(db.close)
        with mock.patch.object(db._conn, "execute_fetchall", side_effect=MALFORMED):
            with self.assertRaises(sqlite3.DatabaseError):
                await db.fetch_all("SELECT 1")
        self.assertEqual(db_guard.requested(self.root), frozenset())


class JournalModeTests(SafetyCase):
    async def mode_of(self, path: Path, *, store: bool, forge: bool = False) -> str:
        opener = ForgeDatabase if forge else Database
        with mock.patch.object(db_guard, "store_python", return_value=store):
            db = await opener.open(path)
        try:
            row = await db.fetch_one("PRAGMA journal_mode")
            assert row is not None
            return str(row[0])
        finally:
            await db.close()

    async def test_wal_everywhere_but_the_microsoft_stores_python(self) -> None:
        self.assertEqual(await self.mode_of(self.root / "a.db", store=False), "wal")
        self.assertEqual(await self.mode_of(self.root / "f" / "forge.db", store=False, forge=True), "wal")

    async def test_the_store_python_keeps_no_wal_beside_its_databases(self) -> None:
        self.assertEqual(await self.mode_of(self.root / "b.db", store=True), "delete")
        self.assertEqual(await self.mode_of(self.root / "g" / "forge.db", store=True, forge=True), "delete")
        self.assertEqual(list(self.root.glob("b.db-*")), [])

    async def test_a_database_made_under_wal_is_checkpointed_into_its_file_on_the_switch(self) -> None:
        path = self.root / "c.db"
        self.assertEqual(await self.mode_of(path, store=False), "wal")
        db = await Database.open(path)  # a row written under WAL
        async with db.transaction() as conn:
            await conn.execute("CREATE TABLE x (v TEXT)")
            await conn.execute("INSERT INTO x VALUES ('kept')")
        await db.close()
        self.assertEqual(await self.mode_of(path, store=True), "delete")
        self.assertEqual(list(self.root.glob("c.db-*")), [])
        copy = sqlite3.connect(path)
        try:
            self.assertEqual(copy.execute("SELECT v FROM x").fetchone()[0], "kept")
        finally:
            copy.close()


class BackupLoopTests(SafetyCase):
    async def test_a_backup_soon_after_the_start_then_one_a_day(self) -> None:
        waits: list[float] = []

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 3:
                raise asyncio.CancelledError

        with mock.patch.object(db_guard, "backup_now", wraps=db_guard.backup_now) as backup:
            with self.assertRaises(asyncio.CancelledError):
                await self.safety.run(sleep=sleep, first_after_s=5.0)
        self.assertEqual(waits, [5.0, 86400.0, 86400.0])
        self.assertEqual(backup.call_count, 2)
        self.assertTrue(any((self.root / "backups").glob("airgrabber-*.db")))

    async def test_a_failing_backup_goes_on_and_logs_the_type_only(self) -> None:
        calls = 0

        async def sleep(seconds: float) -> None:
            nonlocal calls
            calls += 1
            if calls == 3:
                raise asyncio.CancelledError

        with mock.patch.object(db_guard, "backup_now", side_effect=PermissionError(r"C:\secret\path")):
            with self.assertLogs("app.services.db_safety", "WARNING") as logs:
                with self.assertRaises(asyncio.CancelledError):
                    await self.safety.run(sleep=sleep, first_after_s=0.0)
        self.assertIn("PermissionError", "\n".join(logs.output))
        self.assertNotIn("secret", "\n".join(logs.output))

    async def test_a_damaged_live_file_found_by_the_backup_is_told(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        result = await self.safety.backup()
        self.assertEqual(result.damaged, ("airgrabber.db",))
        self.assertEqual([notice.kind for notice in self.heard], ["database_damaged"])
        self.assertEqual(db_guard.requested(self.root), {"airgrabber.db"})


class CopiesOfALiveDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.database = self.root / "airgrabber.db"
        make_database(self.database)

    def test_an_update_keeps_a_sound_copy(self) -> None:
        folder = self.root / "kept"
        folder.mkdir()
        update_guard._copy_database(self.database, folder / "airgrabber.db")
        self.assertTrue(db_guard.is_sound(folder / "airgrabber.db"))
        self.assertFalse((folder / "airgrabber.db-wal").exists())

    def test_an_update_never_keeps_a_damaged_copy_as_the_way_back(self) -> None:
        damage_leaf_with(self.database, b"Episode number 00700")
        folder = self.root / "kept"
        folder.mkdir()
        with self.assertRaises(sqlite3.DatabaseError):
            update_guard._copy_database(self.database, folder / "airgrabber.db")
        self.assertFalse((folder / "airgrabber.db").exists())

    def test_keep_previous_says_no_way_back_for_a_damaged_database(self) -> None:
        install = self.root / "install"
        old = install / "app-old"
        old.mkdir(parents=True)
        (old / "main.py").write_text("x", encoding="utf-8")
        damage_leaf_with(self.database, b"Episode number 00700")
        kept = update_guard.keep_previous(install, old, was="4.0.0", now="4.1.0", databases=[self.database])
        self.assertFalse(kept)
        self.assertFalse((install / update_guard.PREVIOUS_DIR).exists())

    def test_going_back_over_a_damaged_database_puts_the_kept_copy_back(self) -> None:
        kept = self.root / "kept"
        kept.mkdir()
        make_database(kept / "airgrabber.db", version=14)
        damage_leaf_with(self.database, b"Episode number 00700")
        update_guard._restore_databases([self.database], kept)
        self.assertTrue(db_guard.is_sound(self.database))
        self.assertEqual(update_guard._schema(self.database), 14)

    def test_going_back_leaves_a_damaged_database_with_no_kept_copy_for_the_repair(self) -> None:
        kept = self.root / "kept"
        kept.mkdir()
        self.database.write_bytes(b"garbage" * 2000)  # not even its schema can be read
        update_guard._restore_databases([self.database], kept)
        self.assertTrue(self.database.exists())
        self.assertFalse(db_guard.is_sound(self.database))
        (done,) = db_guard.at_start(self.root, [self.database], DAY)
        self.assertEqual(done.how, "new")  # nothing readable, no backup: set aside and started anew
        self.assertEqual(len(list(self.root.glob("airgrabber.db.damaged-*"))), 1)

    def test_the_images_copy_is_sound_or_not_kept(self) -> None:
        copy = self.root / "airgrabber.db.v14"
        image_guard._copy(self.database, copy)
        self.assertTrue(db_guard.is_sound(copy))
        damage_leaf_with(self.database, b"Episode number 00700")
        other = self.root / "airgrabber.db.v13"
        with self.assertRaises(sqlite3.DatabaseError):
            image_guard._copy(self.database, other)
        self.assertFalse(other.exists())

    def test_the_images_way_back_passes_over_a_damaged_copy(self) -> None:
        folder = self.root / ".previous"
        folder.mkdir()
        make_database(folder / "live.db.v13", version=13)
        make_database(folder / "live.db.v14", version=14)
        damage_leaf_with(folder / "live.db.v14", b"Episode number 00700")
        newer = self.root / "live.db"
        make_database(newer, version=16)
        image_guard._go_back(folder, newer, 16, 15)
        self.assertEqual(image_guard.schema(newer), 13)


class RepairBeforeAnUpdatesMigrationTests(unittest.TestCase):
    def test_the_start_after_an_update_finds_a_database_the_old_version_left_damaged(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            database = root / "airgrabber.db"
            make_database(database, version=14)  # what 4.0.0 left: the migration to v15 is still to run
            damage_leaf_with(database, b"Episode number 00700")
            (done,) = db_guard.at_start(root, [database], date(2026, 12, 18))
            self.assertEqual(done.how, "salvage")
            self.assertTrue(db_guard.is_sound(database))
            self.assertEqual(update_guard._schema(database), 14)  # unchanged: the migration is next


if __name__ == "__main__":
    unittest.main()
