"""MediaForge's History as the app shows it (app/forge/core/history_page.py), on a real journal:
runs newest first in pages, a search, a run's files by name only, and Undo of a run or of some of
its files."""

from __future__ import annotations

import logging

from app.forge.core.executor import RunResult
from app.forge.core.history_page import (
    ALREADY_UNDONE,
    NOT_THIS_RUN,
    NOTHING_TO_UNDO,
    HistoryPage,
)
from app.forge.core.history_service import HistoryService
from app.forge.core.planner import build_plan
from app.forge.core.undo import MOVED_AGAIN, UndoService
from app.forge.models.history import OpKind
from app.forge.models.preset import PresetOptions
from app.i18n import Language, set_language, t
from tests.forge.core.journal_base import FakePosters, HistoryTestCase, make_inputs


class HistoryPageCase(HistoryTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.page = HistoryPage(HistoryService(self.history), UndoService(self.history))

    async def forge(self, names: dict[str, str], fmt: str = "{ny}") -> int:
        plan = build_plan(make_inputs(self.tmp, names), fmt, PresetOptions())
        result: RunResult = await self.execute(plan, posters=FakePosters(b"poster"), preset_name=None)
        assert result.run_id is not None
        return result.run_id


class RunsTest(HistoryPageCase):
    async def test_runs_newest_first_in_pages(self) -> None:
        ids = [await self.forge({f"{n}.mkv": f"Film {n}"}) for n in range(3)]
        first = await self.page.runs(limit=2)
        self.assertEqual([run.id for run in first.runs], ids[::-1][:2])
        self.assertTrue(first.more)
        rest = await self.page.runs(offset=2, limit=2)
        self.assertEqual([run.id for run in rest.runs], [ids[0]])
        self.assertFalse(rest.more)

    async def test_a_search_keeps_the_runs_it_found_and_says_what(self) -> None:
        await self.forge({"a.mkv": "Alien"})
        heat = await self.forge({"b.mkv": "Heat"})
        found = await self.page.runs("heat")
        [run] = found.runs
        self.assertEqual(run.id, heat)
        [op_id] = run.found
        [file] = [f for f in await self.page.files(heat) if f.op_id == op_id]
        self.assertEqual(file.name, "Heat (2024).mkv")

    async def test_files_by_name_only(self) -> None:
        run = await self.forge({"x.mkv": "Dune"}, "{ny}/{ny}")
        files = await self.page.files(run)
        [rename] = [f for f in files if f.kind is OpKind.RENAME]
        self.assertEqual((rename.name, rename.was, rename.folder), ("Dune (2024).mkv", "x.mkv", "Dune (2024)"))
        self.assertTrue(rename.can_undo)
        self.assertNotIn(OpKind.CREATE_DIR, [f.kind for f in files])  # goes along with the files
        for file in files:
            self.assertNotIn(str(self.tmp), file.model_dump_json())


class UndoTest(HistoryPageCase):
    async def test_undo_a_whole_run(self) -> None:
        run = await self.forge({"x.mkv": "Dune"}, "{ny}/{ny}")
        outcome = await self.page.undo(run)
        self.assertTrue(outcome.done)
        self.assertEqual(outcome.message, "Put 1 file back.")
        self.assertTrue((self.tmp / "x.mkv").exists())
        [summary] = (await self.page.runs()).runs
        self.assertEqual(summary.status, "undone")
        [again] = [f for f in await self.page.files(run) if f.kind is OpKind.RENAME]
        self.assertEqual((again.can_undo, again.why_not, again.undone), (False, t(ALREADY_UNDONE), True))

    async def test_undo_some_files_of_a_run(self) -> None:
        run = await self.forge({"a.mkv": "Alien", "b.mkv": "Heat"})
        alien = next(f for f in await self.page.files(run) if f.was == "a.mkv")
        outcome = await self.page.undo(run, [alien.op_id])
        self.assertEqual(outcome.undone, 1)
        self.assertTrue((self.tmp / "a.mkv").exists())
        self.assertTrue((self.tmp / "Heat (2024).mkv").exists())

    async def test_a_file_of_another_run_is_refused(self) -> None:
        first = await self.forge({"a.mkv": "Alien"})
        second = await self.forge({"b.mkv": "Heat"})
        theirs = (await self.page.files(second))[0]
        outcome = await self.page.undo(first, [theirs.op_id])
        self.assertEqual((outcome.done, outcome.message), (False, t(NOT_THIS_RUN)))
        self.assertTrue((self.tmp / "Heat (2024).mkv").exists())

    async def test_a_run_that_isnt_kept(self) -> None:
        outcome = await self.page.undo(424242)
        self.assertEqual((outcome.done, outcome.message), (False, t(NOTHING_TO_UNDO)))

    async def test_a_file_moved_since_stays_and_says_why_by_name(self) -> None:
        run = await self.forge({"a.mkv": "Alien"})
        (self.tmp / "Alien (2024).mkv").rename(self.tmp / "elsewhere.mkv")
        outcome = await self.page.undo(run)
        self.assertEqual(outcome.skipped, (("Alien (2024).mkv", t(MOVED_AGAIN)),))
        self.assertEqual(outcome.message, "1 file stayed where it is.")

    async def test_the_log_gives_counts_only(self) -> None:
        run = await self.forge({"a.mkv": "Alien"})
        with self.assertLogs("app.forge.core.history_page", logging.INFO) as logs:
            await self.page.undo(run)
        text = "\n".join(logs.output)
        self.assertNotIn("Alien", text)
        self.assertNotIn(str(self.tmp), text)

    async def test_dutch(self) -> None:
        run = await self.forge({"a.mkv": "Alien"})
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        outcome = await self.page.undo(run)
        self.assertEqual(outcome.message, "1 bestand teruggezet.")


