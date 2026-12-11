"""MediaForge's queue of files added by hand without the window (app/forge/core/hand_queue.py):
the real queue, adder, executor, journal and undo on a temporary forge.db and temporary files, a
fake TMDB; only temporary files are renamed."""

from __future__ import annotations

import logging

from app.forge.core.adding import QueueAdder
from app.forge.core.hand_queue import (
    DOESNT_FIT,
    NO_SUCH_PRESET,
    NOTHING_READY,
    NOTHING_TO_UNDO,
    NOT_ON_TMDB,
    NOT_THERE,
    TMDB_AWAY,
    HandQueue,
    default_preset,
    preset_fits,
)
from app.forge.core.matcher import Resolver
from app.forge.core.owner_waits import file_key
from app.forge.core.queue import ItemStatus, Queue
from app.forge.core.undo import UndoService
from app.forge.db.presets import PresetRepo
from app.forge.db.matches import MatchRepo
from app.forge.models.media import MediaKind
from app.forge.models.preset import DEFAULT_PRESETS
from app.i18n import Language, set_language, t
from tests.forge.core.test_auto_renamer import NoTrailerTools, RenamerTestCase
from tests.test_phone_forge import FILM_GUESS, FILM_RIGHT, UnsureTmdb

FILM = "Dune.2021.2160p.WEB-DL.mkv"
EPISODE = "VisionQuest.S01E02.Theseus.1080p.WEB.mkv"
FILM_NAME = "Dune (2021).mkv"


class HandQueueCase(RenamerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.use("off")  # the library folders chosen; nothing watched moves by itself
        self.adder = QueueAdder(self.queue, self.parts.presets, lambda: self.settings.current)
        self.hand = HandQueue(
            queue=self.queue,
            presets=PresetRepo(self.db),  # the renamer's (no cache: the same rows)
            settings=lambda: self.settings.current,
            chosen=self.adder.presets,
            executor=self.parts.executor,
            history=self.history,
            undo=UndoService(self.history),
            trailers=NoTrailerTools(),
            run_lock=self.run_lock,
            tmdb=self.tmdb,
            matching=self.queue,
        )
        self.dropped = self.tmp / "Dropped"
        self.dropped.mkdir()

    async def add(self, name: str, preset: str | None = None) -> int:
        file = self.dropped / name
        file.write_bytes(b"video")
        outcome = await self.adder.add([file], preset)
        await self.queue.wait_idle()
        [item_id] = outcome.ids
        return item_id


class PresetChoiceTest(HandQueueCase):
    def test_fits(self) -> None:
        by_name = {p.name: p for p in DEFAULT_PRESETS}
        self.assertTrue(preset_fits(by_name["Auto"], MediaKind.EPISODE))
        self.assertTrue(preset_fits(by_name["Movie (Flat)"], MediaKind.MOVIE))
        self.assertFalse(preset_fits(by_name["Movie (Flat)"], MediaKind.EPISODE))

    async def test_the_default_is_the_one_last_chosen_for_that_kind(self) -> None:
        presets = await self.parts.presets.list()
        await self.settings.update(last_film_preset="Movie (Flat)")
        found = default_preset(MediaKind.MOVIE, presets, self.settings.current)
        self.assertEqual(found.name if found else None, "Movie (Flat)")


class FilesTest(HandQueueCase):
    async def test_a_file_shows_its_new_name_by_its_kinds_default(self) -> None:
        item_id = await self.add(FILM)
        [entry] = await self.hand.files()
        self.assertEqual((entry.id, entry.status, entry.chosen), (item_id, ItemStatus.READY, False))
        self.assertEqual(entry.preset, "Movie (Folder)")
        self.assertTrue(entry.moves)
        self.assertEqual(entry.folders, ("Movies", "Dune (2021)"))
        self.assertEqual(entry.new_name, FILM_NAME)
        self.assertNotIn(str(self.tmp), entry.model_dump_json())

    async def test_a_preset_named_by_the_add_names_it(self) -> None:
        await self.add(FILM, "Movie (Flat)")
        [entry] = await self.hand.files()
        self.assertEqual((entry.preset, entry.chosen, entry.moves), ("Movie (Flat)", True, False))
        self.assertEqual(entry.folders, ())

    async def test_set_preset(self) -> None:
        item_id = await self.add(FILM)
        self.assertIsNone(await self.hand.set_preset([item_id], "Movie (Flat)"))
        [entry] = await self.hand.files()
        self.assertEqual(entry.preset, "Movie (Flat)")
        self.assertEqual(await self.hand.set_preset([item_id], "Series (Flat)"), t(DOESNT_FIT))
        self.assertEqual(await self.hand.set_preset([item_id], "Gone"), t(NO_SUCH_PRESET))

    async def test_watched_downloads_arent_listed(self) -> None:
        file = self.folders.download(EPISODE)
        await self.queue.add_watched([(file, self.folders.downloads)])
        await self.queue.wait_idle()
        self.assertEqual(await self.hand.files(), [])

    async def test_without_its_library_folder_it_says_so(self) -> None:
        await self.add(FILM)
        await self.settings.update(movies_folder="")
        [entry] = await self.hand.files()
        self.assertTrue(entry.no_library)


class ForgeTest(HandQueueCase):
    async def test_forge_moves_it_to_its_library_folder(self) -> None:
        item_id = await self.add(FILM)
        outcome = await self.hand.forge()
        self.assertEqual((outcome.renamed, outcome.failed), (1, 0))
        self.assertEqual(outcome.message, "Renamed 1 file.")
        self.assertTrue((self.folders.movies / "Dune (2021)" / FILM_NAME).exists())
        [entry] = await self.hand.files()
        self.assertEqual((entry.id, entry.status), (item_id, ItemStatus.DONE))
        self.assertIsNotNone(entry.run_id)

    async def test_flat_beside_the_file(self) -> None:
        await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        self.assertTrue((self.dropped / FILM_NAME).exists())

    async def test_only_the_ones_asked_for(self) -> None:
        first = await self.add(FILM, "Movie (Flat)")
        await self.add(EPISODE, "Series (Flat)")
        outcome = await self.hand.forge([first])
        self.assertEqual(outcome.renamed, 1)
        self.assertTrue((self.dropped / EPISODE).exists())

    async def test_one_without_its_library_folder_waits(self) -> None:
        await self.add(FILM)
        await self.settings.update(movies_folder="")
        outcome = await self.hand.forge()
        self.assertEqual((outcome.renamed, outcome.no_library), (0, 1))
        self.assertIn("choose its library folder first", outcome.message)
        self.assertTrue((self.dropped / FILM).exists())

    async def test_nothing_ready(self) -> None:
        self.assertEqual((await self.hand.forge()).message, t(NOTHING_READY))

    async def test_finished_files_leave_when_settings_say_so(self) -> None:
        await self.settings.update(remove_after_forge=True)
        await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        self.assertEqual(await self.hand.files(), [])

    async def test_the_log_gives_counts_only(self) -> None:
        await self.add(FILM)
        with self.assertLogs("app.forge.core.hand_queue", logging.INFO) as logs:
            await self.hand.forge()
        text = "\n".join(logs.output)
        for secret in ("Dune", str(self.tmp)):
            self.assertNotIn(secret, text)


class UndoAndClearTest(HandQueueCase):
    async def test_undo_puts_it_back_and_it_leaves_the_list(self) -> None:
        item_id = await self.add(FILM)
        await self.hand.forge()
        outcome = await self.hand.undo([item_id])
        self.assertEqual((outcome.put_back, outcome.message), (1, "Put back 1 file"))
        self.assertTrue((self.dropped / FILM).exists())
        self.assertFalse((self.folders.movies / "Dune (2021)").exists())
        self.assertEqual(await self.hand.files(), [])

    async def test_undo_of_one_not_renamed(self) -> None:
        item_id = await self.add(FILM)
        self.assertEqual((await self.hand.undo([item_id])).message, t(NOTHING_TO_UNDO))

    async def test_clear_finished_or_all(self) -> None:
        done = await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        waiting = await self.add(EPISODE)
        self.assertEqual(self.hand.clear(), 1)
        self.assertEqual([e.id for e in await self.hand.files()], [waiting])
        self.assertEqual(self.hand.clear("all"), 1)
        self.assertEqual(await self.hand.files(), [])
        self.assertNotIn(done, self.adder.presets)

    async def test_remove_these(self) -> None:
        film = await self.add(FILM)
        episode = await self.add(EPISODE)
        self.assertEqual(self.hand.remove([film, 999]), 1)  # an id not there: nothing
        self.assertEqual([e.id for e in await self.hand.files()], [episode])
        self.assertNotIn(film, self.adder.presets)


class DutchTest(HandQueueCase):
    async def test_dutch(self) -> None:
        await self.add(FILM)
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        self.assertEqual((await self.hand.forge()).message, "1 bestand hernoemd.")


class MatchTest(HandQueueCase):
    """A file MediaForge isn't sure of: its candidates, a search, the owner's choice."""

    async def asyncSetUp(self) -> None:
        self.unsure = UnsureTmdb()
        await super().asyncSetUp()

    async def use(self, automatic: str = "on") -> None:
        await super().use(automatic)
        # Every name these tests add is one TMDB can't be sure of.
        self.queue = Queue(Resolver(self.unsure, MatchRepo(self.db)), lambda event: None)
        self.tmdb = self.unsure

    async def waiting(self) -> tuple[int, str]:
        item_id = await self.add(FILM)
        item = self.queue.get(item_id)
        assert item is not None and item.status is ItemStatus.NEEDS_CHOICE
        return item_id, file_key(item.path)

    async def test_its_own_candidates(self) -> None:
        item_id, key = await self.waiting()
        found = await self.hand.search(item_id, key)
        self.assertTrue(found.found)
        self.assertIn(FILM_GUESS.id, [c.tmdb_id for c in found.candidates])
        self.assertEqual(found.candidates[0].kind, MediaKind.MOVIE)

    async def test_a_search(self) -> None:
        item_id, key = await self.waiting()
        found = await self.hand.search(item_id, key, "Dune")
        self.assertEqual(self.unsure.searches[-1], ("movie", "Dune", None))
        self.assertTrue(found.candidates)

    async def test_tmdb_away(self) -> None:
        item_id, key = await self.waiting()
        self.unsure.search_down = True
        found = await self.hand.search(item_id, key, "Dune")
        self.assertEqual((found.found, found.message), (True, t(TMDB_AWAY)))

    async def test_choosing_makes_it_ready_with_that_name(self) -> None:
        item_id, key = await self.waiting()
        chosen = await self.hand.choose_match(item_id, key, FILM_RIGHT.id)  # from a search
        self.assertTrue(chosen.chosen)
        [entry] = await self.hand.files()
        self.assertEqual(entry.status, ItemStatus.READY)
        self.assertEqual(entry.new_name, "Dune (2021).mkv")
        self.assertEqual((await self.hand.forge()).renamed, 1)

    async def test_use_top_results(self) -> None:
        item_id, _key = await self.waiting()
        self.assertEqual((await self.hand.forge()).renamed, 0)  # without it, it waits
        self.assertEqual((await self.hand.forge([999], top=True)).renamed, 0)  # another file's
        item = self.queue.get(item_id)
        assert item is not None and item.status is ItemStatus.NEEDS_CHOICE
        self.assertEqual((await self.hand.forge([item_id], top=True)).renamed, 1)

    async def test_a_title_tmdb_doesnt_know(self) -> None:
        item_id, key = await self.waiting()
        chosen = await self.hand.choose_match(item_id, key, 12345)
        self.assertEqual((chosen.chosen, chosen.message), (False, t(NOT_ON_TMDB)))

    async def test_a_wrong_key_or_a_done_file(self) -> None:
        item_id, key = await self.waiting()
        self.assertEqual((await self.hand.search(item_id, "0" * 32)).message, t(NOT_THERE))
        await self.hand.choose_match(item_id, key, FILM_GUESS.id)
        await self.hand.forge()
        done = self.queue.get(item_id)
        assert done is not None
        key = file_key(done.path)
        self.assertEqual((await self.hand.search(item_id, key)).message, t(NOT_THERE))
        again = await self.hand.choose_match(item_id, key, FILM_GUESS.id)
        self.assertEqual((again.chosen, again.message), (False, t(NOT_THERE)))

    async def test_wrong_film_on_a_ready_file(self) -> None:
        item_id, key = await self.waiting()
        await self.hand.choose_match(item_id, key, FILM_GUESS.id)  # ready now
        found = await self.hand.search(item_id, key)
        self.assertTrue(found.found)
        self.assertIn(FILM_GUESS.id, [c.tmdb_id for c in found.candidates])
        chosen = await self.hand.choose_match(item_id, key, FILM_RIGHT.id)
        self.assertTrue(chosen.chosen)
        [entry] = await self.hand.files()
        self.assertEqual((entry.status, entry.new_name), (ItemStatus.READY, "Dune (2021).mkv"))

    async def test_a_held_download_of_that_title_stays_held(self) -> None:
        item_id, key = await self.waiting()
        file = self.folders.download(FILM)
        [watched] = await self.queue.add_watched([(file, self.folders.downloads)])
        await self.queue.wait_idle()
        self.queue.hold(watched, "Waits for you", match_problem=True)
        await self.hand.choose_match(item_id, key, FILM_GUESS.id)
        held = self.queue.get(watched)
        assert held is not None
        self.assertEqual((held.status, held.message), (ItemStatus.HELD, "Waits for you"))
