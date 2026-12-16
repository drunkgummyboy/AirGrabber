"""Per-person rights (docs/companion/2026-12-12-permissions-design.md): what is stored per person,
what people and devices get at the upgrade, and that someone can always manage."""

from __future__ import annotations

import contextlib
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from app.database import MIGRATIONS, BackupRepository, Database
from app.i18n_nl import NL
from app.models import (
    FAMILY,
    MANAGER,
    VIEWER_BEFORE,
    Allow,
    PairedPhone,
    ProfileColour,
    Removal,
    Rights,
    Settings,
)
from app.models.backup import BackupData, BackupProfile
from app.services import SettingsService
from app.services.profiles import THIS_PC_NAMES, LastManagerPerson, ProfileService, can_manage
from app.services.watchlist import WatchlistService
from unittest import mock

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def phone(id: str, profile_id: int, *, manager: bool, name: str = "Phone") -> PairedPhone:
    return PairedPhone(
        id=id,
        name=name,
        token_hash=id,
        profile_id=profile_id,
        paired_at=NOW,
        manager=manager,
    )


class RightsModelTests(unittest.TestCase):
    def test_the_presets_are_the_designs(self) -> None:
        self.assertEqual(
            MANAGER.model_dump(mode="json"),
            {"download": "yes", "follow": "yes", "tonight_add": True, "tonight_remove": "all",
             "downloads": True, "forge": True, "settings": True},
        )
        self.assertEqual(
            FAMILY.model_dump(mode="json"),
            {"download": "ask", "follow": "ask", "tonight_add": True, "tonight_remove": "own",
             "downloads": False, "forge": False, "settings": False},
        )
        self.assertEqual(
            VIEWER_BEFORE.model_dump(mode="json"),
            {"download": "yes", "follow": "no", "tonight_add": True, "tonight_remove": "all",
             "downloads": False, "forge": False, "settings": False},
        )

    def test_a_value_from_a_newer_version_allows_nothing(self) -> None:
        rights = Rights.model_validate(
            {"download": "maybe", "follow": "yes", "tonight_remove": "some", "settings": "yes",
             "new_right": True}
        )
        self.assertEqual(rights.download, Allow.NO)
        self.assertEqual(rights.follow, Allow.YES)
        self.assertEqual(rights.tonight_remove, Removal.NONE)
        self.assertFalse(rights.settings)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = await Database.open(self.folder / "airgrabber.db")
        self.addAsyncCleanup(self.db.close)

    async def service(self, *phones: PairedPhone) -> ProfileService:
        self.settings = SettingsService(self.db.settings, Settings(phone_devices=phones))
        service = ProfileService(
            self.db.profiles, self.settings, WatchlistService(self.db.watchlist, mock.MagicMock(), mock.MagicMock())
        )
        await service.load()
        return service


class UpgradeTests(Case):
    async def test_a_new_install_has_one_person_who_may_do_everything(self) -> None:
        service = await self.service()
        self.assertEqual(service.people[0].rights, MANAGER)

    async def test_a_person_with_a_managers_device_gets_everything_the_others_stay_viewers(
        self,
    ) -> None:
        sam = await self.db.profiles.add("Sam", ProfileColour.PINK, NOW)
        kim = await self.db.profiles.add("Kim", ProfileColour.GREEN, NOW)
        bo = await self.db.profiles.add("Bo", ProfileColour.COPPER, NOW)
        service = await self.service(
            phone("a", sam.id, manager=True), phone("b", kim.id, manager=False)
        )
        self.assertEqual(service.rights(1), MANAGER)  # the first person, always
        self.assertEqual(service.rights(sam.id), MANAGER)
        self.assertEqual(service.rights(kim.id), VIEWER_BEFORE)
        self.assertEqual(service.rights(bo.id), VIEWER_BEFORE)  # no device
        # The other device keeps a viewer's limits until someone picks its person.
        phones = self.settings.current.phone_devices
        self.assertEqual([one.unpicked for one in phones], [False, True])

    async def test_a_device_nobody_picked_a_person_for_manages_nothing(self) -> None:
        service = await self.service()
        unpicked = phone("a", 1, manager=False).model_copy(update={"unpicked": True})
        self.assertFalse(can_manage(service.people, (unpicked,), needs_device=True))
        picked = phone("a", 1, manager=True)
        self.assertTrue(can_manage(service.people, (picked,), needs_device=True))

    async def test_the_upgrade_marks_this_pcs_device(self) -> None:
        self.assertIn(NL["This PC"], THIS_PC_NAMES)
        await self.service(
            phone("a", 1, manager=True, name="This PC"),
            phone("b", 1, manager=True, name="Deze pc"),
            phone("c", 1, manager=False, name="This PC"),
        )
        self.assertEqual(
            [one.this_pc for one in self.settings.current.phone_devices], [True, True, False]
        )

    async def test_a_name_given_later_never_makes_a_device_this_pc(self) -> None:
        await self.service(phone("a", 1, manager=True))
        await self.settings.update(phone_devices=(phone("a", 1, manager=True, name="This PC"),))
        service = ProfileService(
            self.db.profiles, self.settings, WatchlistService(self.db.watchlist, mock.MagicMock(), mock.MagicMock())
        )
        await service.load()
        self.assertFalse(self.settings.current.phone_devices[0].this_pc)

    async def test_a_new_person_starts_as_family(self) -> None:
        service = await self.service()
        kim = await service.add("Kim", ProfileColour.GREEN)
        self.assertEqual(service.rights(kim.id), FAMILY)

    async def test_somebody_who_is_gone_may_do_nothing(self) -> None:
        service = await self.service()
        self.assertEqual(service.rights(99), Rights())

    async def test_an_older_database_upgrades(self) -> None:
        path = self.folder / "old.db"
        with contextlib.closing(sqlite3.connect(path)) as raw:
            for version, script in enumerate(MIGRATIONS[:13], start=1):
                raw.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
        db = await Database.open(path)
        self.addAsyncCleanup(db.close)
        self.assertEqual([person.rights for person in await db.profiles.all()], [None])


class ChangeTests(Case):
    async def test_rights_are_stored(self) -> None:
        service = await self.service()
        kim = await service.add("Kim", ProfileColour.GREEN)
        wanted = FAMILY.model_copy(update={"forge": True})
        await service.set_rights(kim.id, wanted)
        self.assertEqual(service.rights(kim.id), wanted)
        self.assertEqual((await self.service()).rights(kim.id), wanted)

    async def test_someone_always_keeps_the_settings_right(self) -> None:
        service = await self.service()
        kim = await service.add("Kim", ProfileColour.GREEN)
        with self.assertRaises(LastManagerPerson):
            await service.set_rights(1, FAMILY)
        with self.assertRaises(LastManagerPerson):
            await service.remove(1)
        await service.set_rights(kim.id, MANAGER)
        await service.set_rights(1, FAMILY)  # Kim can manage now
        self.assertEqual(service.rights(1), FAMILY)

    async def test_without_a_window_the_last_manager_needs_a_device(self) -> None:
        service = await self.service(phone("a", 1, manager=True))
        service.needs_device = lambda: True
        kim = await service.add("Kim", ProfileColour.GREEN)
        await service.set_rights(kim.id, MANAGER)  # nothing lost: 1 still manages, with a device
        with self.assertRaises(LastManagerPerson):
            await service.set_rights(1, FAMILY)  # Kim has no device to manage with
        with self.assertRaises(LastManagerPerson):
            await service.remove(1)
        service.needs_device = lambda: False
        await service.set_rights(1, FAMILY)

    async def test_nobody_left_with_the_right_gives_it_to_the_first_person(self) -> None:
        await self.service()
        await self.db.profiles.set_rights(1, FAMILY)
        self.assertEqual((await self.service()).rights(1), MANAGER)


class BackupTests(Case):
    async def other(self) -> Database:
        db = await Database.open(self.folder / "other.db")
        self.addAsyncCleanup(db.close)
        return db

    async def test_a_backup_carries_the_rights(self) -> None:
        service = await self.service()
        kim = await service.add("Kim", ProfileColour.GREEN)
        await service.set_rights(kim.id, FAMILY.model_copy(update={"forge": True}))
        data = await BackupRepository(self.db).read()
        other = await self.other()
        await BackupRepository(other).restore(data, replace=True, when=NOW, selected=1)
        restored = {person.name: person.rights for person in await other.profiles.all()}
        self.assertEqual(restored["Kim"], service.rights(kim.id))

    async def test_a_person_from_a_backup_without_rights_starts_as_family(self) -> None:
        data = BackupData(
            profiles=(BackupProfile(id=1), BackupProfile(id=2, name="Kim", colour="green"))
        )
        other = await self.other()
        await BackupRepository(other).restore(data, replace=False, when=NOW, selected=1)
        restored = {person.name: person.rights for person in await other.profiles.all()}
        self.assertEqual(restored["Kim"], FAMILY)


if __name__ == "__main__":
    unittest.main()
