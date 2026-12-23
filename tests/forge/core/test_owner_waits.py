"""The watched downloads waiting for the owner, and the app's "Move now" (no window: `main.py
--server`). The real queue, resolver, renamer and executor on a temporary forge.db, a fake TMDB;
only temporary files are moved."""

from __future__ import annotations

import logging
from pathlib import Path

from app.forge.core.owner_waits import OwnerWaits, file_key, waiting_files
from app.forge.core.queue import ItemStatus, Queue, QueueItem
from app.forge.core.rules import rules_from_settings
from app.forge.core.matcher import Resolver
from app.forge.db.matches import MatchRepo
from app.forge.models.media import MediaKind
from app.i18n import Language, set_language
from app.services.phone.forge import path_key
from tests.forge.core.test_auto_renamer import Clock, RenamerTestCase
from tests.test_phone_forge import UnsureTmdb

SHOW_NAME = "VisionQuest.S01E02.Theseus.1080p.WEB.mkv"
FILM_NAME = "Dune.2021.2160p.WEB-DL.mkv"
SEASON = Path("VisionQuest (2025)", "VisionQuest (2025) - Season 01")
EPISODE = "VisionQuest (2025) - S01E02 - Theseus.mkv"


class OwnerWaitsCase(RenamerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.use("trial")  # Manual: sure files wait for the owner
        self.auto = self.renamer(Clock())
        self.waits = OwnerWaits(
            self.queue,
            self.auto,
            self.parts.presets,
            rules=lambda: rules_from_settings(self.settings.current),
            settings=lambda: self.settings.current,
        )

    async def watched(self, *names: str) -> list[QueueItem]:
        files = [(self.folders.download(name), self.folders.downloads) for name in names]
        ids = await self.queue.add_watched(files)
        await self.queue.wait_idle()
        return [item for item in map(self.queue.get, ids) if item is not None]


class ListTest(OwnerWaitsCase):
    async def test_a_manual_rules_sure_download_is_listed_with_where_it_goes(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        assert item.status is ItemStatus.READY
        [entry] = await self.waits.waiting()
        self.assertEqual(entry.id, item.id)
        self.assertEqual(entry.key, file_key(item.path))
        self.assertEqual(entry.file_name, SHOW_NAME)
        self.assertEqual(entry.title, "VisionQuest (2025)")
        self.assertIs(entry.kind, MediaKind.EPISODE)
        self.assertEqual(entry.why, "manual")
        self.assertTrue(entry.moves)
        # Folder names only: the library folder's own name, then the folders the name makes.
        self.assertEqual(entry.folders, ("Series", *SEASON.parts))
        self.assertEqual(entry.new_name, EPISODE)
        self.assertNotIn(str(self.tmp), entry.model_dump_json())

    async def test_the_key_is_the_phones(self) -> None:
        # Either can be sent back: the same hash of the same file.
        [item] = await self.watched(SHOW_NAME)
        self.assertEqual(file_key(item.path), path_key(item.path))

    async def test_automatic_sure_downloads_go_by_themselves_and_are_not_listed(self) -> None:
        await self.use("on")
        await self.watched(SHOW_NAME)
        self.assertEqual(await self.waits.waiting(), [])

    async def test_one_taken_as_manual_once_waits_under_an_automatic_rule(self) -> None:
        await self.use("on")
        [item] = await self.watched(SHOW_NAME)
        item.manual = True
        [entry] = await self.waits.waiting()
        self.assertEqual(entry.why, "manual")

    async def test_one_whose_rule_changed_since_waits_as_changed(self) -> None:
        await self.use("on")
        [item] = await self.watched(SHOW_NAME)
        item.rule_changed = True
        [entry] = await self.waits.waiting()
        self.assertEqual(entry.why, "changed")

    async def test_files_added_by_hand_are_not_listed(self) -> None:
        file = self.tmp / "elsewhere" / SHOW_NAME
        file.parent.mkdir()
        file.write_bytes(b"video")
        await self.queue.add_paths([file], False)
        await self.queue.wait_idle()
        self.assertEqual(await self.waits.waiting(), [])

    async def test_one_without_its_library_folder_is_not_listed(self) -> None:
        await self.watched(SHOW_NAME)
        await self.settings.update(series_folder="")
        self.assertEqual(await self.waits.waiting(), [])

    async def test_one_that_needs_a_match_is_not_listed(self) -> None:
        # The phone's own list has those (choose a match); this one only what can move now.
        unsure = Queue(Resolver(UnsureTmdb(), MatchRepo(self.db)), lambda event: None)
        files = [(self.folders.download(FILM_NAME), self.folders.downloads)]
        await unsure.add_watched(files)
        await unsure.wait_idle()
        self.addAsyncCleanup(unsure.wait_idle)
        presets = await self.parts.presets.list()
        settings = self.settings.current
        listed = waiting_files(unsure.items, rules_from_settings(settings), settings, presets)
        self.assertEqual(listed, [])


class MoveNowTest(OwnerWaitsCase):
    async def test_move_now_moves_it_where_its_rule_sends_it(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        source = item.path
        outcome = await self.waits.move_now([(item.id, file_key(source))])
        self.assertEqual((outcome.moved, outcome.held, outcome.failed, outcome.gone), (1, 0, 0, 0))
        self.assertEqual(outcome.message, "Moved 1 file.")
        self.assertTrue((self.folders.series / SEASON / EPISODE).exists())
        self.assertFalse(source.exists())
        self.assertEqual(await self.waits.waiting(), [])

    async def test_a_wrong_key_moves_nothing(self) -> None:
        # After a restart an id can mean another file: the key says which.
        [item] = await self.watched(SHOW_NAME)
        outcome = await self.waits.move_now([(item.id, "0" * 32)])
        self.assertEqual((outcome.moved, outcome.gone), (0, 1))
        self.assertEqual(outcome.message, "Already sorted, or AirGrabber restarted.")
        self.assertTrue(item.path.exists())

    async def test_a_second_tap_finds_it_sorted(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        wanted = [(item.id, file_key(item.path))]
        await self.waits.move_now(wanted)
        again = await self.waits.move_now(wanted)
        self.assertEqual((again.moved, again.gone), (0, 1))

    async def test_a_taken_name_holds_the_file(self) -> None:
        taken = self.folders.series / SEASON / EPISODE
        taken.parent.mkdir(parents=True)
        taken.write_bytes(b"the library's own")
        [item] = await self.watched(SHOW_NAME)
        outcome = await self.waits.move_now([(item.id, file_key(item.path))])
        self.assertEqual(outcome.moved, 0)
        self.assertEqual(outcome.held, 1)
        self.assertIn("Sort it out on the PC", outcome.message)
        self.assertEqual(taken.read_bytes(), b"the library's own")
        self.assertTrue(item.path.exists())

    async def test_the_log_gives_counts_only(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        with self.assertLogs("app.forge.core.owner_waits", logging.INFO) as logs:
            await self.waits.move_now([(item.id, file_key(item.path))])
        text = "\n".join(logs.output)
        for secret in ("VisionQuest", "Theseus", str(self.tmp)):
            self.assertNotIn(secret, text)

    async def test_dutch(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        outcome = await self.waits.move_now([(item.id, file_key(item.path))])
        self.assertEqual(outcome.message, "1 bestand verplaatst.")


class ForgeNowTest(OwnerWaitsCase):
    """The queue's "Forge this" / Forge button (`POST /v1/forge/queue/forge`) on watched downloads:
    the app's band sends the band's queue ids, the top button none."""

    async def test_a_band_s_forge_this_moves_a_waiting_download(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        source = item.path
        outcome = await self.waits.forge_now([item.id])
        self.assertEqual((outcome.moved, outcome.held, outcome.failed), (1, 0, 0))
        self.assertEqual(outcome.message, "Moved 1 file.")
        self.assertTrue((self.folders.series / SEASON / EPISODE).exists())
        self.assertFalse(source.exists())

    async def test_the_forge_button_without_ids_moves_every_waiting_download(self) -> None:
        first, second = await self.watched(SHOW_NAME, "VisionQuest.S01E03.Gone.1080p.WEB.mkv")
        sources = (first.path, second.path)
        outcome = await self.waits.forge_now(None)
        self.assertEqual(outcome.moved, 2)
        self.assertFalse(any(source.exists() for source in sources))

    async def test_only_the_named_downloads_move(self) -> None:
        first, second = await self.watched(SHOW_NAME, "VisionQuest.S01E03.Gone.1080p.WEB.mkv")
        first_source, second_source = first.path, second.path
        outcome = await self.waits.forge_now([second.id])
        self.assertEqual(outcome.moved, 1)
        self.assertTrue(first_source.exists())
        self.assertFalse(second_source.exists())

    async def test_a_held_download_is_tried_again_by_its_band(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        self.queue.hold(item.id, "Waiting for the owner")
        outcome = await self.waits.forge_now([item.id])
        self.assertEqual(outcome.moved, 1)

    async def test_one_whose_match_is_still_to_choose_stays(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        item.status = ItemStatus.NEEDS_CHOICE
        outcome = await self.waits.forge_now([item.id])
        self.assertEqual((outcome.moved, outcome.held), (0, 0))
        self.assertTrue(item.path.exists())

    async def test_files_added_by_hand_and_unknown_ids_are_left_to_the_hand_queue(self) -> None:
        file = self.tmp / "elsewhere" / SHOW_NAME
        file.parent.mkdir()
        file.write_bytes(b"video")
        await self.queue.add_paths([file], False)
        await self.queue.wait_idle()
        [hand] = [item.id for item in self.queue.items if item.watched is None]
        outcome = await self.waits.forge_now([hand, 9999])
        self.assertEqual((outcome.moved, outcome.held, outcome.failed, outcome.gone), (0, 0, 0, 0))
        self.assertTrue(file.exists())

    async def test_one_that_cannot_go_is_said_to_wait_not_to_have_a_taken_name(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        await self.settings.update(series_folder="")  # no library folder to go to
        outcome = await self.waits.forge_now([item.id])
        self.assertEqual((outcome.moved, outcome.held), (0, 1))
        self.assertNotIn("taken", outcome.message)
        self.assertIn("still waits", outcome.message)
        self.assertTrue(item.path.exists())

    async def test_a_taken_name_holds_it_as_move_now_does(self) -> None:
        taken = self.folders.series / SEASON / EPISODE
        taken.parent.mkdir(parents=True)
        taken.write_bytes(b"the library's own")
        [item] = await self.watched(SHOW_NAME)
        outcome = await self.waits.forge_now([item.id])
        self.assertEqual((outcome.moved, outcome.held), (0, 1))
        self.assertEqual(taken.read_bytes(), b"the library's own")
        self.assertTrue(item.path.exists())

    async def test_the_log_gives_counts_only(self) -> None:
        [item] = await self.watched(SHOW_NAME)
        with self.assertLogs("app.forge.core.owner_waits", logging.INFO) as logs:
            await self.waits.forge_now([item.id])
        text = "\n".join(logs.output)
        for secret in ("VisionQuest", "Theseus", str(self.tmp)):
            self.assertNotIn(secret, text)
