"""A download held as "Already in the library" may take that copy's place by itself when AirGrabber's
`swap` says so (owner's OK 2026-12-21, app/services/english_swap.py: the library copy starts in
another language and the person asked for another one). The copy moves aside the way "Use this one
instead" does it (`AutoRenamer.replace`: journaled, Undo puts both back); without a yes, or without
a swap, a held download waits as before.

On the renamer's real parts (tests/forge/core/test_auto_renamer.py's RenamerTestCase): a temporary
forge.db, the real queue, executor and undo, temporary folders only."""

from __future__ import annotations

import asyncio
import dataclasses
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from app.forge.core.auto import (
    AutoRenamer,
    RenamerParts,
    SwapAnswer,
    held_in_library,
    library_runs,
    swap_sentence,
)
from app.forge.core.executor import RunResult
from app.forge.core.queue import ItemStatus
from app.forge.core.upgrade import OldCopy
from app.forge.models.history import OpKind, RunSource
from app.forge.models.preset import DEFAULT_PRESETS
from app.i18n import t
from tests.forge.core.test_auto_decide import MOVIES, SETTINGS, movie
from tests.forge.core.test_auto_renamer import Clock, RenamerTestCase
from tests.forge.core.test_upgrade_flow import Lookup, Picture

FILM = "Dune (2021)"


class FakeSwap:
    """AirGrabber's English swap as the renamer asks it."""

    def __init__(self, yes: SwapAnswer) -> None:
        self.yes = yes
        self.asked: list[tuple[Path, tuple[Path, ...]]] = []
        self.done: list[tuple[Path, ...]] = []

    async def wanted(self, download: Path, copies: Sequence[Path]) -> SwapAnswer:
        self.asked.append((download, tuple(copies)))
        return self.yes

    def replaced(self, copies: Sequence[Path]) -> None:
        self.done.append(tuple(copies))


class SwapCase(RenamerTestCase):
    def library_copy(self, name: str = f"{FILM}.mkv") -> Path:
        folder = self.folders.movies / FILM
        folder.mkdir(parents=True, exist_ok=True)
        old = folder / name
        old.write_bytes(b"in another language")
        return old

    def swapping(self, swap: FakeSwap | None) -> None:
        self.parts: RenamerParts = dataclasses.replace(self.parts, swap=swap)

    def library_copy_elsewhere(self) -> Path:
        """An old DVD copy of the film in another folder of the library."""
        folder = self.folders.movies / "Low quality" / FILM
        folder.mkdir(parents=True, exist_ok=True)
        old = folder / "Dune.2021.DVDRip.avi"
        old.write_bytes(b"old dvd")
        return old

    async def arrive(
        self,
        release: str = "Dune.2021.2160p.WEB-DL.mkv",
        lookup: Lookup | None = None,
        picture: Picture | None = None,
    ) -> None:
        await self.use()
        self.folders.download(release)
        clock = Clock()
        auto = self.renamer(clock)
        if lookup is not None:
            auto.use_elsewhere(lookup)
        if picture is not None:
            auto.use_picture(picture)
        await self.two_looks(auto, clock)

    @property
    def aside(self) -> Path:
        return self.folders.movies.parent / "Duplicates" / "Movies" / FILM


class SwapTest(SwapCase):
    async def test_a_yes_replaces_the_copy_the_way_use_this_one_instead_does(self) -> None:
        old = self.library_copy()
        swap = FakeSwap(yes=True)
        self.swapping(swap)
        await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.DONE)
        self.assertEqual(old.read_bytes(), b"video")  # the new copy, in the old one's place
        self.assertEqual((self.aside / f"{FILM}.mkv").read_bytes(), b"in another language")
        self.assertEqual(swap.asked, [(swap.asked[0][0], (old,))])
        self.assertEqual(swap.done, [(old,)])
        [run] = await self.history.list_runs()
        renames = [o for o in await self.history.operations(run.id) if o.kind is OpKind.RENAME]
        self.assertEqual(len(renames), 2)  # the old copy aside, the new one in: one journaled run

    async def test_undo_puts_both_back(self) -> None:
        old = self.library_copy()
        self.swapping(FakeSwap(yes=True))
        await self.arrive()
        [run] = await self.history.list_runs()
        [new] = [
            o
            for o in await self.history.operations(run.id)
            if o.kind is OpKind.RENAME and o.dst == str(old)
        ]
        result = await self.undo.undo_card(run.id, [new.id])
        self.assertEqual(result.skipped, [])
        self.assertEqual(old.read_bytes(), b"in another language")

    async def test_a_no_leaves_the_download_held_and_the_copy_alone(self) -> None:
        old = self.library_copy()
        swap = FakeSwap(yes=False)
        self.swapping(swap)
        await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertTrue(item.in_library)  # "Use this one instead" is still offered
        self.assertEqual(old.read_bytes(), b"in another language")
        self.assertFalse(self.aside.exists())
        self.assertEqual(len(swap.asked), 1)
        self.assertEqual(swap.done, [])

    async def test_without_a_swap_nothing_changes(self) -> None:
        old = self.library_copy()
        self.swapping(None)
        await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertEqual(old.read_bytes(), b"in another language")

    async def test_a_download_with_no_copy_in_the_library_is_not_asked_about(self) -> None:
        swap = FakeSwap(yes=True)
        self.swapping(swap)
        await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.DONE)
        self.assertEqual(swap.asked, [])
        self.assertEqual(swap.done, [])

    async def test_a_copy_of_another_kind_of_video_counts_as_the_copy(self) -> None:
        old = self.library_copy(f"{FILM}.mp4")
        swap = FakeSwap(yes=True)
        self.swapping(swap)
        await self.arrive()
        self.assertEqual(swap.asked[0][1], (old,))
        self.assertEqual((old.parent / f"{FILM}.mkv").read_bytes(), b"video")
        self.assertFalse(old.exists())

    async def test_a_second_look_does_not_ask_again(self) -> None:
        self.library_copy()
        swap = FakeSwap(yes=False)
        self.swapping(swap)
        await self.use()
        self.folders.download("Dune.2021.2160p.WEB-DL.mkv")
        clock = Clock()
        auto = self.renamer(clock)
        await self.two_looks(auto, clock)
        clock.now += 300
        await auto.look()
        self.assertEqual(len(swap.asked), 1)

    async def test_a_swap_that_breaks_leaves_the_download_held(self) -> None:
        old = self.library_copy()

        class Broken(FakeSwap):
            async def wanted(self, download: Path, copies: Sequence[Path]) -> SwapAnswer:
                raise RuntimeError("boom")

        self.swapping(Broken(yes=True))
        with self.assertLogs("app.forge.core.auto", "WARNING"):
            await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertEqual(old.read_bytes(), b"in another language")


class SwapReasonTest(SwapCase):
    """The person picked this download, and `wanted` says no with a reason (contract
    docs/companion/2026-12-29-one-question-contract.md, Part 1): the held download keeps the reason
    and says it; a swap's no is never undone by the upgrade; a swap's yes is never asked twice."""

    async def test_the_owners_case_a_pick_that_may_take_the_place_asks_nothing(self) -> None:
        """Old: French with English; the pick: Italian with English. `wanted` says yes: the new one
        is in, the old one is aside, nothing is held, nothing asks, and the upgrade says nothing."""
        old = self.library_copy()
        elsewhere = self.library_copy_elsewhere()
        swap = FakeSwap(yes=True)
        self.swapping(swap)
        with self.assertLogs("app.forge.core.auto", "INFO") as logs:
            await self.arrive(lookup=Lookup([OldCopy(elsewhere, self.folders.movies)]))
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.DONE)
        self.assertFalse(held_in_library(item))
        self.assertEqual((item.message, item.swap_why), ("", ""))
        self.assertEqual(old.read_bytes(), b"video")
        self.assertEqual((self.aside / f"{FILM}.mkv").read_bytes(), b"in another language")
        self.assertEqual(len(swap.asked), 1)  # asked once
        self.assertFalse([line for line in logs.output if "Upgrade:" in line])  # the upgrade never looked

    async def test_a_reason_is_kept_with_the_held_download_and_is_its_message(self) -> None:
        old = self.library_copy()
        self.swapping(FakeSwap(yes="no_english"))
        await self.arrive()
        [item] = self.queue.items
        self.assertTrue(held_in_library(item))  # both buttons are still there
        self.assertEqual(item.swap_why, "no_english")
        self.assertEqual(item.message, swap_sentence("no_english"))
        self.assertEqual(
            item.message, "The one you picked has no English sound. The one you have does."
        )
        self.assertEqual(old.read_bytes(), b"in another language")
        self.assertFalse(self.aside.exists())

    async def test_an_unreadable_pick_says_so(self) -> None:
        self.library_copy()
        self.swapping(FakeSwap(yes="unreadable"))
        await self.arrive()
        [item] = self.queue.items
        self.assertEqual(item.swap_why, "unreadable")
        self.assertEqual(item.message, "The one you picked can't be read.")

    async def test_a_plain_no_keeps_the_words_of_before(self) -> None:
        self.library_copy()
        self.swapping(FakeSwap(yes=False))
        await self.arrive()
        [item] = self.queue.items
        self.assertEqual((item.swap_why, item.message), ("", t("Already in the library.")))

    async def test_a_word_nobody_knows_is_a_plain_no(self) -> None:
        old = self.library_copy()
        self.swapping(FakeSwap(yes="something_new"))  # type: ignore[arg-type]
        await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertEqual((item.swap_why, item.message), ("", t("Already in the library.")))
        self.assertEqual(old.read_bytes(), b"in another language")

    async def test_a_reason_is_never_overruled_by_the_upgrade(self) -> None:
        """The person picked it and its picture is better, so the upgrade would take the old copy
        elsewhere's place: not when the swap has said no with a reason (a loss: no English)."""
        old = self.library_copy()
        lookup = Lookup([OldCopy(old, self.folders.movies)], by_hand=True)
        picture = Picture({old.name: 480})  # a sorted file's name says nothing: its picture does
        self.swapping(FakeSwap(yes="no_english"))
        await self.arrive(lookup=lookup, picture=picture)
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertEqual(old.read_bytes(), b"in another language")
        self.assertEqual(picture.asked, [])  # not even looked at
        self.assertEqual(item.swap_why, "no_english")
        self.assertEqual(item.message, swap_sentence("no_english"))

    async def test_a_yes_that_could_not_move_is_not_tried_again_by_the_upgrade(self) -> None:
        """The swap said yes but the move failed (the download stays held): the upgrade, which
        would take it for a better picture, doesn't have a go at the same download."""
        old = self.library_copy()
        lookup = Lookup([OldCopy(old, self.folders.movies)], by_hand=True)
        self.swapping(FakeSwap(yes=True))
        replaced: list[list[int]] = []

        async def failing(_self: AutoRenamer, ids: list[int], **_kwargs: object) -> RunResult:
            replaced.append(list(ids))
            return RunResult()

        with mock.patch.object(AutoRenamer, "replace", failing):
            await self.arrive(lookup=lookup, picture=Picture({old.name: 480}))
        self.assertEqual(len(replaced), 1)  # the swap's try only

    async def test_without_a_reason_the_upgrade_goes_on_as_before(self) -> None:
        old = self.library_copy()
        lookup = Lookup([OldCopy(old, self.folders.movies)], by_hand=True)
        self.swapping(FakeSwap(yes=False))
        await self.arrive(lookup=lookup, picture=Picture({old.name: 480}))
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.DONE)  # the upgrade's rule: picked by hand, better picture
        self.assertEqual(old.read_bytes(), b"video")

    async def test_a_new_hold_for_another_reason_forgets_the_swaps(self) -> None:
        self.library_copy()
        self.swapping(FakeSwap(yes="unreadable"))
        await self.arrive()
        [item] = self.queue.items
        self.queue.hold(item.id, "Can't reach D:.")
        self.assertEqual((item.swap_why, item.message), ("", "Can't reach D:."))
        self.assertFalse(item.in_library)

    async def test_undo_puts_the_old_copy_back_also_when_it_had_another_path(self) -> None:
        """The old copy is another kind of video (.mp4) than the new one (.mkv): after a swap by
        itself, Undo brings it back where it was."""
        old = self.library_copy(f"{FILM}.mp4")
        self.swapping(FakeSwap(yes=True))
        await self.arrive()
        self.assertFalse(old.exists())
        new = old.with_suffix(".mkv")
        self.assertEqual(new.read_bytes(), b"video")
        [run] = await self.history.list_runs()
        [renamed] = [
            o
            for o in await self.history.operations(run.id)
            if o.kind is OpKind.RENAME and o.dst == str(new)
        ]
        result = await self.undo.undo_card(run.id, [renamed.id])
        self.assertEqual(result.skipped, [])
        self.assertEqual(old.read_bytes(), b"in another language")


class OwnReplaceTest(SwapCase):
    """The person's own "Use this one instead" (window or phone) tells the swap too, so the old
    video's flag is forgotten (or the new one's kept: the swap decides by the path)."""

    async def test_the_persons_own_replace_tells_the_swap_which_copies_moved_aside(self) -> None:
        old = self.library_copy()
        swap = FakeSwap(yes=False)  # held: the person didn't pick it, or it was a loss
        self.swapping(swap)
        await self.arrive()
        [item] = self.queue.items
        self.assertEqual(swap.done, [])
        result = await self.renamer(Clock()).replace([item.id], source=RunSource.APP)
        self.assertEqual(result.renamed, 1)
        self.assertIs(item.status, ItemStatus.DONE)
        self.assertEqual(swap.done, [(old,)])

    async def test_a_copy_of_another_kind_and_one_elsewhere_are_told_too(self) -> None:
        mp4 = self.library_copy(f"{FILM}.mp4")
        elsewhere = self.library_copy_elsewhere()
        swap = FakeSwap(yes=False)
        self.swapping(swap)
        await self.arrive(lookup=Lookup([OldCopy(elsewhere, self.folders.movies)], by_hand=False))
        [item] = self.queue.items
        await self.renamer(Clock()).replace([item.id], source=RunSource.APP)
        self.assertEqual(len(swap.done), 1)
        self.assertEqual(set(swap.done[0]), {mp4, elsewhere})

    async def test_a_swap_by_itself_tells_it_once(self) -> None:
        old = self.library_copy()
        swap = FakeSwap(yes=True)
        self.swapping(swap)
        await self.arrive()
        self.assertEqual(swap.done, [(old,)])

    async def test_a_replace_that_did_not_happen_tells_nothing(self) -> None:
        self.library_copy()
        swap = FakeSwap(yes=False)
        self.swapping(swap)
        await self.arrive()
        [item] = self.queue.items
        stop = asyncio.Event()
        stop.set()  # stopped before it began
        await self.renamer(Clock()).replace([item.id], source=RunSource.APP, cancel=stop)
        self.assertIsNot(item.status, ItemStatus.DONE)
        self.assertEqual(swap.done, [])

    async def test_without_a_swap_a_replace_is_as_before(self) -> None:
        old = self.library_copy()
        self.swapping(None)
        await self.arrive()
        [item] = self.queue.items
        result = await self.renamer(Clock()).replace([item.id], source=RunSource.APP)
        self.assertEqual(result.renamed, 1)
        self.assertEqual(old.read_bytes(), b"video")


class CopiesTest(unittest.TestCase):
    wanted = MOVIES / "Dune (2021)" / "Dune (2021).mkv"

    def test_a_held_run_names_the_library_files_that_hold_the_name(self) -> None:
        [run] = library_runs(
            [movie()], SETTINGS, DEFAULT_PRESETS, lambda p: p == self.wanted
        )
        self.assertEqual(run.in_library, frozenset({1}))
        self.assertEqual(run.copies, {1: (self.wanted,)})

    def test_another_kind_of_video_is_named_too(self) -> None:
        mp4 = self.wanted.with_suffix(".mp4")
        [run] = library_runs([movie()], SETTINGS, DEFAULT_PRESETS, lambda p: p == mp4)
        self.assertEqual(run.copies, {1: (mp4,)})

    def test_a_run_with_nothing_held_has_no_copies(self) -> None:
        [run] = library_runs([movie()], SETTINGS, DEFAULT_PRESETS, lambda p: False)
        self.assertEqual(run.copies, {})


if __name__ == "__main__":
    unittest.main()
