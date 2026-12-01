"""Files and folders added to the queue without the window (app/forge/core/adding.py, the Server's
POST /v1/forge/add): the real queue on a temporary forge.db and temporary files, a fake TMDB."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path

from app.forge.core.adding import (
    NO_SUCH_PRESET,
    NOT_A_PATH,
    NOTHING_NEW,
    TOO_SLOW,
    QueueAdder,
)
from app.forge.core.queue import QueueItem
from app.i18n import Language, set_language, t
from tests.forge.core.test_auto_renamer import RenamerTestCase

FILM = "Dune.2021.2160p.WEB-DL.mkv"
EPISODE = "VisionQuest.S01E02.Theseus.1080p.WEB.mkv"


class AddingCase(RenamerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.adder = QueueAdder(self.queue, self.parts.presets, lambda: self.settings.current)
        self.dropped = self.tmp / "Dropped"
        (self.dropped / "Season 1").mkdir(parents=True)
        self.film = self.dropped / FILM
        self.film.write_bytes(b"video")
        self.episode = self.dropped / "Season 1" / EPISODE
        self.episode.write_bytes(b"video")
        (self.dropped / "notes.txt").write_text("not a video")


class AddTest(AddingCase):
    async def test_a_folder_is_added_with_its_subfolders_as_settings_say(self) -> None:
        outcome = await self.adder.add([str(self.dropped)])
        self.assertEqual(outcome.added, 2)
        self.assertEqual(outcome.message, "Added 2 files to the queue")
        added = [item for item in map(self.queue.get, outcome.ids) if item is not None]
        self.assertEqual({item.path for item in added}, {self.film, self.episode})

    async def test_without_subfolders(self) -> None:
        await self.settings.update(scan_subfolders=False)
        outcome = await self.adder.add([self.dropped])
        self.assertEqual(outcome.added, 1)

    async def test_a_named_preset_is_kept_for_those_files_only(self) -> None:
        first = await self.adder.add([self.film], "Movie (Flat)")
        second = await self.adder.add([self.episode])
        self.assertEqual(self.adder.preset_for(first.ids[0]), "Movie (Flat)")
        self.assertIsNone(self.adder.preset_for(second.ids[0]))

    async def test_files_already_queued_arent_new(self) -> None:
        await self.adder.add([self.film])
        again = await self.adder.add([self.film])
        self.assertEqual((again.added, again.problem, again.message), (0, False, t(NOTHING_NEW)))

    async def test_a_preset_that_isnt_there_adds_nothing(self) -> None:
        outcome = await self.adder.add([self.film], "Gone")
        self.assertEqual((outcome.problem, outcome.message), (True, t(NO_SUCH_PRESET)))
        self.assertEqual(self.queue.items, [])

    async def test_relative_paths_are_refused(self) -> None:
        outcome = await self.adder.add(["Dropped"])
        self.assertEqual((outcome.problem, outcome.message), (True, t(NOT_A_PATH)))
        self.assertEqual((await self.adder.add([])).message, t(NOT_A_PATH))

    async def test_the_kept_presets_forget_files_that_left(self) -> None:
        outcome = await self.adder.add([self.film], "Movie (Flat)")
        self.queue.remove_many(list(outcome.ids))
        await self.adder.add([self.episode])
        self.assertEqual(self.adder.presets, {})

    async def test_the_log_gives_counts_only(self) -> None:
        with self.assertLogs("app.forge.core.adding", logging.INFO) as logs:
            await self.adder.add([self.dropped])
        text = "\n".join(logs.output)
        for secret in ("Dune", "Dropped", str(self.tmp)):
            self.assertNotIn(secret, text)

    async def test_dutch(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        outcome = await self.adder.add([self.film])
        self.assertEqual(outcome.message, "1 bestand aan de wachtrij toegevoegd")


class SlowQueue:
    """A queue whose folder never answers (a NAS asleep)."""

    items: list[QueueItem] = []

    async def add_paths(self, paths: Sequence[Path], recursive: bool) -> int:
        await asyncio.sleep(3600)
        return 0


class SlowFolderTest(AddingCase):
    async def test_a_folder_that_doesnt_answer_adds_nothing_and_says_so(self) -> None:
        adder = QueueAdder(
            SlowQueue(), self.parts.presets, lambda: self.settings.current, timeout_s=0.05
        )
        outcome = await adder.add([self.dropped])
        self.assertEqual((outcome.problem, outcome.message), (True, t(TOO_SLOW)))
