"""An upgraded film takes the place of its old copy, also in another folder (owner 2026-12-25,
"Replace if I chose it"): on the renamer's real parts (tests/forge/core/test_replace.py's
ReplaceCase) with a fake lookup standing in for AirGrabber's (`upgrade.ElsewhereLike`).

The old copy moves to the Duplicates folder by itself only when the person picked the download
themselves and its picture is better; else the download is held as "already in the library" and
the owner is asked (Use this one instead / Keep the one I have, which work for such a copy too).
Never deleted; one journaled run, so Undo puts both back; the new file is in place before the old
one moves, and any failure leaves the old copy where it was."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from app.forge.core import duplicates as duplicates_module
from app.forge.core import fsops, upgrade
from app.forge.core.auto import AutoRenamer, held_in_library
from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.core.upgrade import OldCopies, OldCopy
from app.forge.models.history import OpKind, RunSource
from app.forge.models.media import MediaKind
from tests.forge.core.test_auto_renamer import Clock
from tests.forge.core.test_replace import FILM, ReplaceCase

RELEASE = "Dune.2021.2160p.WEB-DL.mkv"
OLD_NAME = "Dune.2021.DVDRip.avi"


class Lookup:
    """AirGrabber's lookup, faked: what it knows, or how it fails."""

    def __init__(
        self,
        files: Sequence[OldCopy] = (),
        *,
        by_hand: bool = True,
        fail: Exception | None = None,
        delay: float = 0.0,
        nothing: bool = False,
    ) -> None:
        self.files, self.by_hand, self.fail, self.delay, self.nothing = (
            tuple(files),
            by_hand,
            fail,
            delay,
            nothing,
        )
        self.asked: list[tuple[Path, MediaKind, int, int | None, tuple[int, ...]]] = []

    async def copies(
        self,
        download: Path,
        kind: MediaKind,
        tmdb_id: int,
        season: int | None,
        episodes: tuple[int, ...],
    ) -> OldCopies | None:
        self.asked.append((download, kind, tmdb_id, season, episodes))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail is not None:
            raise self.fail
        return None if self.nothing else OldCopies(self.files, self.by_hand)


class UpgradeCase(ReplaceCase):
    def elsewhere(
        self,
        *folders: str,
        name: str = OLD_NAME,
        library: Path | None = None,
        extras: bool = True,
    ) -> Path:
        """An old copy of the film in another folder of the library (default `Movies\\Low
        quality\\Dune (2021)`), with a subtitle, a poster and a trailer beside it."""
        root = library or self.folders.movies
        folder = root.joinpath(*(folders or ("Low quality", FILM)))
        folder.mkdir(parents=True, exist_ok=True)
        old = folder / name
        old.write_bytes(b"old dvd")
        if extras:
            (folder / f"{old.stem}.en.srt").write_bytes(b"old subtitle")
            (folder / "poster.jpg").write_bytes(b"old poster")
            (folder / f"{old.stem}-trailer.mp4").write_bytes(b"old trailer")
        return old

    def lookup_for(self, old: Path, library: Path | None = None, **kwargs: object) -> Lookup:
        return Lookup([OldCopy(old, library or self.folders.movies)], **kwargs)  # type: ignore[arg-type]

    async def sort(self, lookup: Lookup | None, release: str = RELEASE) -> AutoRenamer:
        await self.use()
        self.folders.download(release)
        clock = Clock()
        auto = self.renamer(clock)
        if lookup is not None:
            auto.use_elsewhere(lookup)
        await self.two_looks(auto, clock)
        return auto

    @property
    def new_place(self) -> Path:
        return self.folders.movies / FILM / f"{FILM}.mkv"

    @property
    def duplicates(self) -> Path:
        return self.folders.movies.parent / "Duplicates" / "Movies"


class ReplacesByItselfTest(UpgradeCase):
    async def test_a_better_download_chosen_by_hand_takes_the_old_copys_place(self) -> None:
        old = self.elsewhere()
        lookup = self.lookup_for(old)
        await self.sort(lookup)
        self.assertEqual(self.new_place.read_bytes(), b"video")
        aside = self.duplicates / "Low quality" / FILM
        self.assertEqual((aside / OLD_NAME).read_bytes(), b"old dvd")
        self.assertFalse(old.exists())
        self.assertEqual(self.queue.items[0].status, ItemStatus.DONE)
        [(download, kind, tmdb_id, season, episodes)] = lookup.asked
        self.assertEqual((kind, tmdb_id, season, episodes), (MediaKind.MOVIE, 8, None, ()))
        self.assertEqual(download.name, RELEASE)

    async def test_what_belongs_to_the_old_video_goes_with_it(self) -> None:
        old = self.elsewhere()
        await self.sort(self.lookup_for(old))
        aside = self.duplicates / "Low quality" / FILM
        self.assertEqual((aside / "Dune.2021.DVDRip.en.srt").read_bytes(), b"old subtitle")
        self.assertEqual((aside / "poster.jpg").read_bytes(), b"old poster")
        self.assertEqual((aside / "Dune.2021.DVDRip-trailer.mp4").read_bytes(), b"old trailer")

    async def test_the_emptied_film_folder_is_tidied_but_never_the_library_folder(self) -> None:
        old = self.elsewhere()
        await self.sort(self.lookup_for(old))
        self.assertFalse((self.folders.movies / "Low quality" / FILM).exists())
        self.assertFalse((self.folders.movies / "Low quality").exists())
        self.assertTrue(self.folders.movies.is_dir())

    async def test_a_folder_that_holds_something_else_stays(self) -> None:
        old = self.elsewhere()
        (old.parent / "notes.txt").write_bytes(b"mine")
        await self.sort(self.lookup_for(old))
        self.assertEqual((old.parent / "notes.txt").read_bytes(), b"mine")
        self.assertFalse(old.exists())

    async def test_another_video_in_the_old_folder_keeps_its_pictures(self) -> None:
        old = self.elsewhere()
        (old.parent / "Other (1999).mkv").write_bytes(b"another film")
        await self.sort(self.lookup_for(old))
        self.assertEqual((old.parent / "poster.jpg").read_bytes(), b"old poster")
        self.assertEqual((old.parent / "Other (1999).mkv").read_bytes(), b"another film")
        self.assertFalse(old.exists())

    async def test_it_is_one_journaled_run_and_undo_puts_everything_back(self) -> None:
        old = self.elsewhere()
        await self.sort(self.lookup_for(old))
        download = self.folders.downloads / Path(RELEASE).stem / RELEASE
        [run] = [r for r in await self.history.list_runs()]
        undone = await self.undo.undo_run(run.id)
        self.assertEqual(undone.skipped, [])
        self.assertEqual(old.read_bytes(), b"old dvd")
        self.assertEqual((old.parent / "Dune.2021.DVDRip.en.srt").read_bytes(), b"old subtitle")
        self.assertEqual((old.parent / "poster.jpg").read_bytes(), b"old poster")
        self.assertEqual(download.read_bytes(), b"video")
        self.assertFalse(self.new_place.exists())
        self.assertFalse((self.folders.movies.parent / "Duplicates" / "Movies" / "Low quality" / FILM / OLD_NAME).exists())

    async def test_the_new_file_is_in_place_before_the_old_one_moves(self) -> None:
        old = self.elsewhere()
        order: list[str] = []
        real = fsops.move_file

        def move(src: Path, dst: Path, **kwargs: object) -> None:
            order.append("new" if dst == self.new_place else "old" if src == old else "other")
            real(src, dst, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(fsops, "move_file", move):
            await self.sort(self.lookup_for(old))
        self.assertLess(order.index("new"), order.index("old"))

    async def test_nothing_is_ever_deleted(self) -> None:
        old = self.elsewhere()
        with (
            mock.patch.object(fsops, "remove_file", side_effect=AssertionError("deleted")),
            mock.patch("os.remove", side_effect=AssertionError("deleted")),
            mock.patch("os.unlink", side_effect=AssertionError("deleted")),
        ):
            await self.sort(self.lookup_for(old))
        self.assertEqual(self.new_place.read_bytes(), b"video")

    async def test_a_name_in_duplicates_that_is_taken_gets_a_number(self) -> None:
        old = self.elsewhere(extras=False)
        taken = self.duplicates / "Low quality" / FILM
        taken.mkdir(parents=True)
        (taken / OLD_NAME).write_bytes(b"an earlier one")
        await self.sort(self.lookup_for(old))
        self.assertEqual((taken / OLD_NAME).read_bytes(), b"an earlier one")
        self.assertEqual((taken / "Dune.2021.DVDRip (1).avi").read_bytes(), b"old dvd")

    async def test_an_old_copy_with_another_name_in_the_same_destination(self) -> None:
        old = self.elsewhere(FILM)
        await self.sort(self.lookup_for(old))
        self.assertEqual(self.new_place.read_bytes(), b"video")
        self.assertEqual((self.duplicates / FILM / OLD_NAME).read_bytes(), b"old dvd")
        self.assertFalse(old.exists())
        self.assertTrue(self.new_place.parent.is_dir())  # the new file is in it

    async def test_an_old_copy_in_another_library_folder_goes_beside_that_folder(self) -> None:
        low = self.tmp / "Library" / "Low"
        old = self.elsewhere(FILM, library=low)
        await self.sort(self.lookup_for(old, library=low))
        self.assertEqual((low.parent / "Duplicates" / "Low" / FILM / OLD_NAME).read_bytes(), b"old dvd")
        self.assertEqual(self.new_place.read_bytes(), b"video")

    async def test_the_log_gives_kinds_and_counts_only(self) -> None:
        old = self.elsewhere()
        with self.assertLogs("app.forge.core.auto", logging.INFO) as logs:
            await self.sort(self.lookup_for(old))
        text = "\n".join(logs.output)
        self.assertNotIn("Dune", text)
        self.assertNotIn(str(self.tmp), text)
        self.assertIn("1 replaced by itself", text)


class AsksInsteadTest(UpgradeCase):
    async def assert_asks(self, old: Path) -> QueueItem:
        item = self.queue.items[0]
        self.assertEqual(item.status, ItemStatus.HELD)
        self.assertTrue(held_in_library(item))
        self.assertTrue(old.exists())
        self.assertFalse(self.new_place.exists())
        self.assertTrue(item.path.exists())
        return item

    async def test_without_the_persons_own_pick(self) -> None:
        old = self.elsewhere()
        await self.sort(self.lookup_for(old, by_hand=False))
        item = await self.assert_asks(old)
        self.assertEqual([c.path for c in item.old_copies], [old])  # the band can name it

    async def test_an_equal_picture(self) -> None:
        old = self.elsewhere(name="Dune.2021.2160p.BluRay.mkv")
        await self.sort(self.lookup_for(old))
        await self.assert_asks(old)

    async def test_an_old_copy_whose_quality_is_unknown(self) -> None:
        old = self.elsewhere(name="Dune (2021).mkv")
        await self.sort(self.lookup_for(old))
        await self.assert_asks(old)

    async def test_more_than_one_old_copy(self) -> None:
        one = self.elsewhere()
        two = self.elsewhere("Others", name="Dune.2021.XviD.avi", extras=False)
        lookup = Lookup([OldCopy(one, self.folders.movies), OldCopy(two, self.folders.movies)])
        await self.sort(lookup)
        await self.assert_asks(one)
        self.assertTrue(two.exists())

    async def test_a_different_edition(self) -> None:
        old = self.elsewhere(name="Dune.2021.Directors.Cut.DVDRip.avi")
        await self.sort(self.lookup_for(old))
        await self.assert_asks(old)

    async def test_a_file_in_use(self) -> None:
        old = self.elsewhere()
        with mock.patch.object(upgrade, "file_in_use", return_value=True):
            await self.sort(self.lookup_for(old))
        await self.assert_asks(old)

    async def test_a_library_folder_that_is_a_share_root_needs_the_owners_place(self) -> None:
        old = self.elsewhere()
        library = self.folders.movies

        def is_root(folder: Path) -> bool:
            return folder == library

        with mock.patch.object(duplicates_module, "is_root", is_root):
            await self.sort(self.lookup_for(old))
        await self.assert_asks(old)

    async def test_the_question_is_the_existing_one(self) -> None:
        old = self.elsewhere()
        await self.sort(self.lookup_for(old, by_hand=False))
        self.assertEqual(self.queue.items[0].message, "Already in the library.")


class NothingKnownTest(UpgradeCase):
    async def assert_sorted_as_before(self) -> None:
        self.assertEqual(self.new_place.read_bytes(), b"video")

    async def test_no_lookup_at_all(self) -> None:
        old = self.elsewhere()
        await self.sort(None)
        await self.assert_sorted_as_before()
        self.assertTrue(old.exists())

    async def test_the_lookup_knows_nothing(self) -> None:
        old = self.elsewhere()
        await self.sort(Lookup(nothing=True))
        await self.assert_sorted_as_before()
        self.assertTrue(old.exists())

    async def test_the_lookup_breaks(self) -> None:
        old = self.elsewhere()
        await self.sort(Lookup(fail=RuntimeError("the database is away")))
        await self.assert_sorted_as_before()
        self.assertTrue(old.exists())

    async def test_the_lookup_is_too_slow(self) -> None:
        old = self.elsewhere()
        with mock.patch.object(upgrade, "LOOKUP_TIMEOUT_S", 0.05):
            await self.sort(self.lookup_for(old, delay=5))
        await self.assert_sorted_as_before()
        self.assertTrue(old.exists())

    async def test_a_failure_says_its_kind_only(self) -> None:
        with self.assertLogs("app.forge.core.auto", logging.WARNING) as logs:
            await self.sort(Lookup(fail=RuntimeError("secret C:\\Users\\Somebody")))
        text = "\n".join(logs.output)
        self.assertIn("RuntimeError", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("Somebody", text)


class NeverTouchedTest(UpgradeCase):
    async def test_the_download_itself_is_never_an_old_copy(self) -> None:
        await self.use()
        release = self.folders.download(RELEASE)
        clock = Clock()
        auto = self.renamer(clock)
        auto.use_elsewhere(Lookup([OldCopy(release, self.folders.downloads)]))
        await self.two_looks(auto, clock)
        self.assertEqual(self.new_place.read_bytes(), b"video")  # sorted as before

    async def test_a_file_already_in_a_duplicates_folder_is_never_replaced(self) -> None:
        old = self.duplicates / "Low quality" / FILM / OLD_NAME
        old.parent.mkdir(parents=True)
        old.write_bytes(b"set aside before")
        await self.sort(Lookup([OldCopy(old, self.duplicates)]))
        self.assertEqual(old.read_bytes(), b"set aside before")
        self.assertEqual(self.new_place.read_bytes(), b"video")


class WhenTheOldCopyCannotMoveTest(UpgradeCase):
    async def test_the_new_file_stays_in_place_and_the_old_one_where_it_was(self) -> None:
        old = self.elsewhere()
        real = fsops.move_file

        def move(src: Path, dst: Path, **kwargs: object) -> None:
            if src == old:
                raise PermissionError(13, "Access is denied")
            real(src, dst, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(fsops, "move_file", move):
            await self.sort(self.lookup_for(old))
        self.assertEqual(old.read_bytes(), b"old dvd")
        self.assertEqual((old.parent / "poster.jpg").read_bytes(), b"old poster")
        self.assertEqual(self.new_place.read_bytes(), b"video")
        self.assertEqual(self.queue.items[0].status, ItemStatus.DONE)

    async def test_nothing_of_it_is_left_half_moved(self) -> None:
        old = self.elsewhere()
        real = fsops.move_file

        def move(src: Path, dst: Path, **kwargs: object) -> None:
            if src == old:
                raise PermissionError(13, "Access is denied")
            real(src, dst, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(fsops, "move_file", move):
            await self.sort(self.lookup_for(old))
        self.assertEqual(
            sorted(p.name for p in old.parent.iterdir()),
            ["Dune.2021.DVDRip-trailer.mp4", "Dune.2021.DVDRip.avi", "Dune.2021.DVDRip.en.srt", "poster.jpg"],
        )


class OwnersChoiceTest(UpgradeCase):
    """Held as already there: "Use this one instead" and "Keep the one I have" work for a copy in
    another folder too."""

    async def held_elsewhere(self) -> tuple[Path, QueueItem]:
        old = self.elsewhere()
        await self.sort(self.lookup_for(old, by_hand=False))
        item = self.queue.items[0]
        assert held_in_library(item)
        return old, item

    async def test_use_this_one_instead_moves_the_old_copy_aside(self) -> None:
        old, item = await self.held_elsewhere()
        auto = self.renamer(Clock())
        result = await auto.replace([item.id], source=RunSource.APP)
        self.assertEqual((result.renamed, result.failed, result.replaced), (1, 0, 1))
        self.assertEqual(self.new_place.read_bytes(), b"video")
        self.assertEqual((self.duplicates / "Low quality" / FILM / OLD_NAME).read_bytes(), b"old dvd")
        self.assertFalse(old.exists())

    async def test_use_this_one_instead_is_undone_with_everything(self) -> None:
        old, item = await self.held_elsewhere()
        auto = self.renamer(Clock())
        result = await auto.replace([item.id], source=RunSource.APP)
        assert result.run_id is not None
        await self.undo.undo_run(result.run_id)
        self.assertEqual(old.read_bytes(), b"old dvd")
        self.assertEqual((old.parent / "poster.jpg").read_bytes(), b"old poster")
        self.assertFalse(self.new_place.exists())

    async def test_a_failed_move_aside_keeps_the_download_held(self) -> None:
        old, item = await self.held_elsewhere()
        real = fsops.move_file

        def move(src: Path, dst: Path, **kwargs: object) -> None:
            if src == old:
                raise PermissionError(13, "Access is denied")
            real(src, dst, **kwargs)  # type: ignore[arg-type]

        auto = self.renamer(Clock())
        with mock.patch.object(fsops, "move_file", move):
            result = await auto.replace([item.id], source=RunSource.APP)
        self.assertEqual(result.renamed, 1)  # the new file is in place; the old one stays
        self.assertEqual(old.read_bytes(), b"old dvd")

    async def test_keep_the_one_i_have_moves_the_download_and_leaves_the_old_copy(self) -> None:
        old, item = await self.held_elsewhere()
        auto = self.renamer(Clock())
        result = await auto.keep_mine([item.id], source=RunSource.APP)
        self.assertEqual((result.moved, result.failed), (1, 0))
        self.assertTrue(old.exists())
        self.assertEqual((self.duplicates / FILM / RELEASE).read_bytes(), b"video")

    async def test_the_question_says_where_the_old_copy_is(self) -> None:
        from app.forge.core.replace_facts import replace_facts

        old, item = await self.held_elsewhere()
        facts = await replace_facts(item, self.new_place)
        self.assertEqual(facts.library_name, OLD_NAME)
        self.assertEqual(facts.library_where, "Movies › Low quality")
        self.assertEqual(facts.library_size, len(b"old dvd"))

    async def test_a_copy_at_the_target_name_names_no_other_folder(self) -> None:
        from app.forge.core.replace_facts import replace_facts

        self.library_copy()
        item = await self.held()
        facts = await replace_facts(item, self.new_place)
        self.assertIsNone(facts.library_where)


class Picture:
    """The video tools' ffprobe, faked: a picture height per file name (None: unreadable)."""

    def __init__(self, heights: dict[str, int | None], *, hang: bool = False, fail: bool = False) -> None:
        self.heights, self.hang, self.fail = heights, hang, fail
        self.asked: list[str] = []

    async def picture_height(self, video: Path) -> int | None:
        self.asked.append(video.name)
        if self.hang:
            await asyncio.sleep(30)
        if self.fail:
            raise RuntimeError("ffprobe is away")
        return self.heights.get(video.name)


class SortedFileUpgradeTest(UpgradeCase):
    """An old copy MediaForge sorted itself is named "Film (2021).mkv": no quality in its name. The
    lookup's quality, else the file's own picture, says how good it is."""

    PLAIN = "Dune.2021.mkv"  # a download whose name says nothing of its picture

    def sorted_old(self, quality: str | None = None) -> OldCopy:
        old = self.elsewhere("Low quality", FILM, name=f"{FILM}.mkv")
        return OldCopy(old, self.folders.movies, quality)

    async def go(self, old: OldCopy, picture: Picture | None, release: str = RELEASE) -> None:
        await self.use()
        self.folders.download(release)
        clock = Clock()
        auto = self.renamer(clock)
        auto.use_elsewhere(Lookup([old]))
        if picture is not None:
            auto.use_picture(picture)
        await self.two_looks(auto, clock)

    async def test_the_lookups_quality_makes_a_sorted_file_replaceable(self) -> None:
        old = self.sorted_old("720p")
        await self.go(old, None)
        self.assertFalse(old.path.exists())
        self.assertEqual(self.new_place.read_bytes(), b"video")

    async def test_the_file_itself_is_read_when_nothing_else_says(self) -> None:
        old = self.sorted_old()
        picture = Picture({old.path.name: 720, self.PLAIN: 1080})
        await self.go(old, picture, self.PLAIN)
        self.assertEqual(sorted(picture.asked), sorted([self.PLAIN, old.path.name]))
        self.assertFalse(old.path.exists())
        self.assertEqual(self.new_place.read_bytes(), b"video")

    async def test_only_the_old_copy_is_read_when_the_download_says_its_picture(self) -> None:
        old = self.sorted_old()
        picture = Picture({old.path.name: 480})
        await self.go(old, picture)
        self.assertEqual(picture.asked, [old.path.name])
        self.assertFalse(old.path.exists())

    async def test_equal_pictures_ask(self) -> None:
        old = self.sorted_old()
        await self.go(old, Picture({old.path.name: 1080, self.PLAIN: 1080}), self.PLAIN)
        self.assertTrue(old.path.exists())
        self.assertTrue(held_in_library(self.queue.items[0]))

    async def test_an_unreadable_file_asks(self) -> None:
        old = self.sorted_old()
        await self.go(old, Picture({self.PLAIN: 1080}), self.PLAIN)  # the old one: no answer
        self.assertTrue(old.path.exists())
        self.assertTrue(held_in_library(self.queue.items[0]))

    async def test_nothing_known_and_no_video_tools_asks(self) -> None:
        old = self.sorted_old()
        await self.go(old, None, self.PLAIN)
        self.assertTrue(old.path.exists())
        self.assertTrue(held_in_library(self.queue.items[0]))

    async def test_a_reader_that_breaks_asks_and_says_its_kind_only(self) -> None:
        old = self.sorted_old()
        with self.assertLogs("app.forge.core.auto", logging.WARNING) as logs:
            await self.go(old, Picture({}, fail=True), self.PLAIN)
        self.assertTrue(old.path.exists())
        text = "\n".join(logs.output)
        self.assertIn("RuntimeError", text)
        self.assertNotIn("ffprobe is away", text)

    async def test_a_reader_that_hangs_is_given_up_on(self) -> None:
        old = self.sorted_old()
        with mock.patch.object(upgrade, "PICTURE_TIMEOUT_S", 0.05):
            await self.go(old, Picture({}, hang=True), self.PLAIN)
        self.assertTrue(old.path.exists())
        self.assertTrue(held_in_library(self.queue.items[0]))

    async def test_a_wide_film_counts_by_its_width_through_the_file_check(self) -> None:
        from app.forge.core.file_check import FileCheck, Probe

        check = FileCheck(self.tmp / "tools", lambda: ())

        async def probe(video: Path) -> Probe | None:
            return Probe(height=1080, audio=())  # what read_probe makes of 1920×800

        check.probe = probe  # type: ignore[method-assign]
        self.assertEqual(await check.picture_height(self.tmp / "x.mkv"), 1080)


class EpisodesAndTapsTest(UpgradeCase):
    EPISODE = "VisionQuest.S01E02.Theseus.2160p.WEB.mkv"

    def old_episode(self, name: str = "VisionQuest - S01E02 DVDRip.avi") -> Path:
        folder = self.folders.series / "Old shows" / "VisionQuest"
        folder.mkdir(parents=True)
        old = folder / name
        old.write_bytes(b"old episode")
        return old

    @property
    def season(self) -> Path:
        return self.folders.series / "VisionQuest (2025)" / "VisionQuest (2025) - Season 01"

    async def test_an_episode_is_asked_about_by_its_show_season_and_episodes(self) -> None:
        old = self.old_episode()
        lookup = Lookup([OldCopy(old, self.folders.series)])
        await self.sort(lookup, self.EPISODE)
        [(download, kind, tmdb_id, season, episodes)] = lookup.asked
        self.assertEqual((kind, tmdb_id, season, episodes), (MediaKind.EPISODE, 7, 1, (2,)))

    async def test_a_better_episode_chosen_by_hand_replaces_the_old_one(self) -> None:
        old = self.old_episode()
        await self.sort(Lookup([OldCopy(old, self.folders.series)]), self.EPISODE)
        self.assertTrue((self.season / "VisionQuest (2025) - S01E02 - Theseus.mkv").exists())
        aside = self.folders.series.parent / "Duplicates" / "Series" / "Old shows" / "VisionQuest"
        self.assertEqual((aside / old.name).read_bytes(), b"old episode")
        self.assertFalse(old.exists())
        self.assertFalse((self.folders.series / "Old shows").exists())  # tidied

    async def test_an_old_file_holding_more_episodes_asks(self) -> None:
        old = self.old_episode("VisionQuest - S01E01-E02 DVDRip.avi")
        await self.sort(Lookup([OldCopy(old, self.folders.series)]), self.EPISODE)
        self.assertTrue(old.exists())
        [item] = self.queue.items
        self.assertTrue(held_in_library(item))

    async def test_the_phones_tap_holds_a_download_with_an_old_copy_but_never_replaces(self) -> None:
        old = self.elsewhere()
        await self.use(automatic="off")
        file = self.folders.download(RELEASE)
        [item_id] = await self.queue.add_watched([(file, self.folders.downloads)])
        await self.queue.wait_idle()
        auto = self.renamer(Clock())
        auto.use_elsewhere(self.lookup_for(old))
        await auto.rename([item_id], source=RunSource.APP, hold_taken=True)
        item = self.queue.get(item_id)
        assert item is not None
        self.assertTrue(held_in_library(item))
        self.assertTrue(old.exists())
        self.assertTrue(file.exists())

    async def test_the_owners_own_rename_asks_nothing_and_numbers_as_before(self) -> None:
        old = self.elsewhere()
        lookup = self.lookup_for(old)
        await self.use(automatic="off")
        file = self.folders.download(RELEASE)
        [item_id] = await self.queue.add_watched([(file, self.folders.downloads)])
        await self.queue.wait_idle()
        auto = self.renamer(Clock())
        auto.use_elsewhere(lookup)
        await auto.rename([item_id], source=RunSource.APP)
        self.assertEqual(lookup.asked, [])
        self.assertEqual(self.new_place.read_bytes(), b"video")
        self.assertTrue(old.exists())
