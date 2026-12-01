"""The queue's bands without the window (app/forge/core/queue_bands.py): the PC's rows for files
added by hand (named by the hand queue's choices) and watched downloads (by their rules), CC ▾ on
a done band, the facts of a download already in the library, the filters' words; the real queue,
hand queue and renamer parts on a temporary forge.db and temporary files."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.forge.core.list_row import Row
from app.forge.core.queue import QueueItem
from app.forge.core.queue_bands import QueueBands, QueueBandsService
from app.forge.core.queue_rows import (
    DONE_TODAY,
    MANUAL_WAITS,
    MOVES_TO,
    READY_STATUS,
    STAYS,
)
from app.forge.core.replace_facts import ReplaceFacts
from app.forge.core.rules import rules_from_settings
from app.forge.core.subtitle_requests import SubtitleRequests
from app.forge.db.presets import PresetRepo
from app.i18n import t
from tests.forge.core.test_hand_queue import EPISODE, FILM, FILM_NAME, HandQueueCase
from tests.forge.core.test_subtitle_requests import NoMoves
from tests.forge.ui.subtitle_kit import FakeSubtitleSource


class BandsCase(HandQueueCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.source = FakeSubtitleSource()
        self.cc = SubtitleRequests(
            self.source, history=self.history, moves=NoMoves(), queue=self.queue, outcome_s=60
        )
        self.addAsyncCleanup(self.cc.aclose)
        self.read: list[tuple[int, Path]] = []
        self.bands = QueueBandsService(
            queue=self.queue,
            hand=self.hand,
            presets=PresetRepo(self.db),
            rules=lambda: rules_from_settings(self.settings.current),
            settings=lambda: self.settings.current,
            cc=self.cc,
            read_facts=self.facts,
        )
        self.addAsyncCleanup(self.bands.aclose)

    async def facts(self, item: QueueItem, target: Path) -> ReplaceFacts:
        self.read.append((item.id, target))
        return ReplaceFacts(library_quality="1080p", download_quality="2160p")

    @staticmethod
    def band(built: QueueBands) -> Row:
        [band] = [row for row in built.rows if row.kind == "band"]
        return band


class HandAddedTest(BandsCase):
    async def test_a_film_by_its_kinds_default(self) -> None:
        item_id = await self.add(FILM)
        built = await self.bands.rows()
        band = self.band(built)
        self.assertEqual((band.state, band.state_text), ("ready", t(READY_STATUS)))
        self.assertEqual(band.chip, "Movie (Folder) ▾")
        self.assertTrue(band.dest.startswith(t(MOVES_TO, folder="")))
        self.assertIn("Movies", band.dest)
        [line] = [row for row in built.rows if row.kind == "item"]
        self.assertEqual((line.key, line.title, line.band), (item_id, FILM_NAME, band.key))
        self.assertEqual(built.bands[band.key], (item_id,))
        self.assertEqual(set(built.keys), {item_id})
        self.assertEqual((built.counts["all"], built.counts["ready"]), (1, 1))
        self.assertEqual(built.kinds["movies"], 1)
        self.assertEqual((built.empty_title, built.empty_hint), ("", ""))
        self.assertNotIn(str(self.tmp), built.model_dump_json())

    async def test_the_chip_follows_the_hand_queues_choice(self) -> None:
        item_id = await self.add(FILM)
        await self.hand.set_preset([item_id], "Movie (Flat)")
        band = self.band(await self.bands.rows())
        self.assertEqual((band.chip, band.dest), ("Movie (Flat) ▾", t(STAYS)))
        await self.hand.change_card([item_id], custom="{t}")
        band = self.band(await self.bands.rows())
        self.assertEqual(band.chip, "✎ " + t("Custom"))

    async def test_a_filter_with_nothing_says_so(self) -> None:
        await self.add(FILM)
        built = await self.bands.rows("needs")
        self.assertEqual(built.rows, ())
        self.assertEqual(built.empty_title, t("Nothing needs you"))
        self.assertEqual(built.counts["all"], 1)

    async def test_an_empty_queue(self) -> None:
        built = await self.bands.rows()
        self.assertEqual(built.empty_title, t("Drop video files or folders here"))

    async def test_a_done_band_has_undo_and_cc(self) -> None:
        item_id = await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        built = await self.bands.rows()
        band = self.band(built)
        self.assertEqual(band.state, "done")
        self.assertEqual([a for a, _ in band.actions], ["explorer", "cc", "undo"])
        self.assertEqual(built.rows[0].title, t(DONE_TODAY))
        await self.cc.fetch_queue([item_id], ["en"])
        for _ in range(500):
            if not self.cc._tasks:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.band(await self.bands.rows()).note, "Found: EN")
        self.source.available = False
        band = self.band(await self.bands.rows())
        self.assertEqual([a for a, _ in band.actions], ["explorer", "undo"])


class WatchedTest(BandsCase):
    async def watched(self, name: str) -> QueueItem:
        file = self.folders.download(name)
        await self.queue.add_watched([(file, self.folders.downloads)])
        await self.queue.wait_idle()
        [item] = [i for i in self.queue.items if i.path == file]
        return item

    async def test_a_manual_rule_says_why_it_waits(self) -> None:
        await self.use("trial")  # Manual: a sure download waits for the owner
        await self.watched(EPISODE)
        band = self.band(await self.bands.rows())
        self.assertTrue(band.rule.startswith(t("Rule: {name}", name="")))
        name = band.rule.removeprefix(t("Rule: {name}", name=""))
        self.assertEqual(band.state_text, t(MANUAL_WAITS, name=name))
        self.assertEqual(band.chip, "Series (Folder) ▾")

    async def test_a_download_in_the_library_reads_its_facts_once(self) -> None:
        item = await self.watched(FILM)
        self.queue.hold(item.id, "in the library", in_library=True)
        heard: list[None] = []
        self.bands.subscribe(lambda: heard.append(None))
        first = self.band(await self.bands.rows())
        self.assertEqual(first.state, "needs")
        for _ in range(500):
            if heard:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(len(self.read), 1)
        again = await self.bands.rows()
        band = self.band(again)
        self.assertIn("2160p", band.ask_more)
        self.assertEqual(len(self.read), 1)  # read once
        self.assertEqual(again.keeps[band.key], (item.id,))
        self.assertNotIn(str(self.tmp), again.model_dump_json())
