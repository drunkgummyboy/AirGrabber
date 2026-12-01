"""CC ▾ without the window (app/forge/core/subtitle_requests.py): its menu, a request from
History's rows and from the queue's done files (answered at once, run in the background), each
row's state in the lists, and History's rows with theirs; a file renamed for real on a temporary
forge.db, a fake OpenSubtitles."""

from __future__ import annotations

import asyncio
import logging

from app.forge.core.history_page import HistoryPage
from app.forge.core.history_service import HistoryService
from app.forge.core.subtitle_requests import (
    NO_SUCH_LANGUAGE,
    NOT_OFFERED,
    NOTHING_TO_FETCH,
    CcState,
    SubtitleRequests,
    file_key_of,
    op_key,
)
from app.forge.core.undo import UndoService
from app.forge.models.history import OpKind
from app.forge.models.media import MediaKind
from app.forge.models.moves import MoveRecord
from app.forge.models.subtitles import SubtitleFetch, SubtitleFetchOutcome
from app.i18n import Language, set_language, t
from tests.forge.core.test_hand_queue import FILM, FILM_NAME, HandQueueCase
from tests.forge.ui.subtitle_kit import FakeSubtitleSource


class NoMoves:
    async def of_operation(self, op_id: int) -> MoveRecord | None:
        return None


class RequestCase(HandQueueCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.source = FakeSubtitleSource()
        self.changes: list[None] = []
        self.requests = SubtitleRequests(
            self.source, history=self.history, moves=NoMoves(), queue=self.queue, outcome_s=60
        )
        self.requests.subscribe(lambda: self.changes.append(None))
        self.addAsyncCleanup(self.requests.aclose)

    async def forged(self) -> tuple[int, int, int]:
        """A film added by hand and renamed: its queue id, its run and its rename's op id."""
        item_id = await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        [run] = await self.history.list_runs()
        [op] = [op for op in await self.history.operations(run.id) if op.kind is OpKind.RENAME]
        return item_id, run.id, op.id

    async def settle(self) -> None:
        for _ in range(500):
            if not self.requests._tasks:
                return
            await asyncio.sleep(0.01)
        self.fail("the request never finished")


class OfferTest(RequestCase):
    def test_the_menu(self) -> None:
        offer = self.requests.offer()
        self.assertTrue(offer.shown)
        self.assertFalse(offer.greyed)
        self.assertEqual(
            [(c.label, c.languages) for c in offer.choices],
            [
                ("Get English subtitles", ("en",)),
                ("Get Dutch subtitles", ("nl",)),
                ("Get all my languages", ("en", "nl")),
            ],
        )

    def test_one_language(self) -> None:
        self.source.languages = ("en",)
        self.assertEqual(len(self.requests.offer().choices), 1)

    def test_none_without_a_key_or_a_language(self) -> None:
        self.source.available = False
        self.assertFalse(self.requests.offer().shown)
        self.assertIsNone(self.requests.look(op_key(1)))
        self.source.available, self.source.languages = True, ()
        self.assertFalse(self.requests.offer().shown)

    def test_greyed_when_todays_allowance_is_used_up(self) -> None:
        self.source.used_up = True
        offer = self.requests.offer()
        self.assertTrue(offer.greyed)
        self.assertTrue(offer.tip)
        self.assertTrue(self.requests.look(op_key(1)).greyed)  # type: ignore[union-attr]

    def test_dutch(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        labels = [c.label for c in self.requests.offer().choices]
        self.assertEqual(labels[-1], t("Get all my languages"))
        self.assertNotEqual(labels[-1], "Get all my languages")


class QueueRequestTest(RequestCase):
    async def test_a_done_files_request(self) -> None:
        item_id, run_id, _op = await self.forged()
        started = await self.requests.fetch_queue([item_id], ["en"])
        self.assertTrue(started.started)
        key = file_key_of(item_id)
        self.assertEqual(
            self.requests.look(key), CcState(greyed=True, note="Looking for subtitles…")
        )
        await self.settle()
        self.assertEqual(self.requests.look(key), CcState(note="Found: EN"))
        [(video, identity, languages, asked_run)] = self.source.asked
        self.assertEqual((video.name, languages, asked_run), (FILM_NAME, ("en",), run_id))
        self.assertEqual((identity.kind, identity.title, identity.release), (MediaKind.MOVIE, "Dune", FILM))
        self.assertTrue(self.changes)

    async def test_a_file_not_renamed_has_none(self) -> None:
        item_id = await self.add(FILM)
        refused = await self.requests.fetch_queue([item_id], ["en"])
        self.assertEqual((refused.started, refused.message), (False, t(NOTHING_TO_FETCH)))

    async def test_one_request_at_a_time_per_row(self) -> None:
        item_id, _run, _op = await self.forged()
        await self.requests.fetch_queue([item_id], ["en"])
        again = await self.requests.fetch_queue([item_id], ["nl"])
        self.assertFalse(again.started)
        await self.settle()
        self.assertEqual(len(self.source.asked), 1)

    async def test_a_language_not_chosen_or_no_key(self) -> None:
        item_id, _run, _op = await self.forged()
        refused = await self.requests.fetch_queue([item_id], ["fr"])
        self.assertEqual(refused.message, t(NO_SUCH_LANGUAGE))
        self.source.available = False
        refused = await self.requests.fetch_queue([item_id], ["en"])
        self.assertEqual(refused.message, t(NOT_OFFERED))

    async def test_todays_limit_on_the_way(self) -> None:
        item_id, _run, _op = await self.forged()
        self.source.result = SubtitleFetch(outcome=SubtitleFetchOutcome.QUOTA)
        await self.requests.fetch_queue([item_id], ["en"])
        await self.settle()
        self.assertEqual(self.requests.look(file_key_of(item_id)), CcState(note="Today's limit reached"))

    async def test_the_outcome_goes_after_a_while(self) -> None:
        item_id, _run, _op = await self.forged()
        quick = SubtitleRequests(
            self.source, history=self.history, moves=NoMoves(), queue=self.queue, outcome_s=0.01
        )
        await quick.fetch_queue([item_id], ["en"])
        for _ in range(500):
            look = quick.look(file_key_of(item_id))
            if look == CcState():
                break
            await asyncio.sleep(0.01)
        self.assertEqual(quick.look(file_key_of(item_id)), CcState())


class HistoryRequestTest(RequestCase):
    async def test_a_rows_request(self) -> None:
        _item, run_id, op_id = await self.forged()
        started = await self.requests.fetch_history(run_id, [op_id], ["nl"])
        self.assertTrue(started.started)
        await self.settle()
        self.assertEqual(self.requests.look(op_key(op_id)), CcState(note="Found: NL"))
        [(video, identity, languages, asked_run)] = self.source.asked
        self.assertEqual((video.name, languages, asked_run), (FILM_NAME, ("nl",), run_id))
        self.assertEqual((identity.title, identity.year, identity.release), ("Dune", 2021, FILM))

    async def test_an_op_of_another_run_or_not_a_video(self) -> None:
        _item, run_id, op_id = await self.forged()
        refused = await self.requests.fetch_history(run_id + 1, [op_id], ["en"])
        self.assertEqual(refused.message, t(NOTHING_TO_FETCH))

    async def test_history_rows_carry_their_cc(self) -> None:
        item_id, run_id, op_id = await self.forged()
        page = HistoryPage(HistoryService(self.history), UndoService(self.history), self.requests)
        [row] = [f for f in await page.files(run_id) if f.op_id == op_id]
        self.assertTrue(row.video)
        self.assertEqual(row.cc, CcState())
        item = self.queue.get(item_id)
        assert item is not None
        item.path.unlink()  # the video is gone: greyed with why
        [row] = [f for f in await page.files(run_id) if f.op_id == op_id]
        self.assertEqual(row.cc, CcState(greyed=True, tip="The video is no longer there"))

    async def test_without_cc_the_rows_have_none(self) -> None:
        _item, run_id, op_id = await self.forged()
        self.source.available = False
        page = HistoryPage(HistoryService(self.history), UndoService(self.history), self.requests)
        [row] = [f for f in await page.files(run_id) if f.op_id == op_id]
        self.assertEqual((row.video, row.cc), (True, None))

    async def test_the_log_gives_counts_only(self) -> None:
        item_id, run_id, op_id = await self.forged()
        with self.assertLogs("app.forge.core.subtitle_requests", logging.INFO) as logs:
            await self.requests.fetch_history(run_id, [op_id], ["en"])
            await self.settle()
        text = "\n".join(logs.output)
        for secret in ("Dune", str(self.tmp)):
            self.assertNotIn(secret, text)
