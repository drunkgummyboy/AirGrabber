"""A download held as "Already in the library" may take that copy's place by itself when AirGrabber's
`swap` says so (owner's OK 2026-12-21, app/services/english_swap.py: the library copy starts in
another language and the person asked for another one). The copy moves aside the way "Use this one
instead" does it (`AutoRenamer.replace`: journaled, Undo puts both back); without a yes, or without
a swap, a held download waits as before.

On the renamer's real parts (tests/forge/core/test_auto_renamer.py's RenamerTestCase): a temporary
forge.db, the real queue, executor and undo, temporary folders only."""

from __future__ import annotations

import dataclasses
import unittest
from collections.abc import Sequence
from pathlib import Path

from app.forge.core.auto import RenamerParts, library_runs
from app.forge.core.queue import ItemStatus
from app.forge.models.history import OpKind
from app.forge.models.preset import DEFAULT_PRESETS
from tests.forge.core.test_auto_decide import MOVIES, SETTINGS, movie
from tests.forge.core.test_auto_renamer import Clock, RenamerTestCase

FILM = "Dune (2021)"


class FakeSwap:
    """AirGrabber's English swap as the renamer asks it."""

    def __init__(self, yes: bool) -> None:
        self.yes = yes
        self.asked: list[tuple[Path, tuple[Path, ...]]] = []
        self.done: list[tuple[Path, ...]] = []

    async def wanted(self, download: Path, copies: Sequence[Path]) -> bool:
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

    async def arrive(self, release: str = "Dune.2021.2160p.WEB-DL.mkv") -> None:
        await self.use()
        self.folders.download(release)
        clock = Clock()
        await self.two_looks(self.renamer(clock), clock)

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
            async def wanted(self, download: Path, copies: Sequence[Path]) -> bool:
                raise RuntimeError("boom")

        self.swapping(Broken(yes=True))
        with self.assertLogs("app.forge.core.auto", "WARNING"):
            await self.arrive()
        [item] = self.queue.items
        self.assertIs(item.status, ItemStatus.HELD)
        self.assertEqual(old.read_bytes(), b"in another language")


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
