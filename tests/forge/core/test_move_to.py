"""MediaForge's "Move to …" (owner 2026-12-28; docs/companion/2026-12-28-move-to-contract.md): a
film, show, season or episode goes from the downloaded folder to a place of the owner's in one
journaled run, named as the rule of that destination names it, subtitles along, Undo puts it all
back, a taken title is asked about and never overwritten.

On the renamer's real parts (tests/forge/core/test_auto_renamer.py's RenamerTestCase): a temporary
forge.db, the real executor and undo, a fake TMDB and a fake lookup of old copies, temporary folders
only: never a real NAS."""

from __future__ import annotations

import asyncio
import dataclasses
import errno
import os
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from app.forge.core import duplicates as duplicates_module
from app.forge.core import fsops
from app.forge.core.executor import Executor
from app.forge.core.matcher import Resolver
from app.forge.core.move_to import (
    MoveBusy,
    MoveItem,
    MoveLook,
    MoveProgress,
    MoveRequest,
    MoveResult,
    MoveTo,
    PlaceNotAnswering,
    Verdict,
)
from app.forge.core.upgrade import OldCopies, OldCopy
from app.forge.db.matches import MatchRepo
from app.forge.models.history import OpKind, RunSource
from app.forge.models.media import MediaKind, ResolvedMedia
from app.forge.models.rules import Rule, RuleTarget
from app.models.tmdb import TMDBSeason, TMDBSeasonEpisode, TMDBTitle
from tests.forge.core.journal_base import FakePosters
from tests.forge.core.test_auto_renamer import Clock, RenamerTestCase, Tmdb

DUNE = "Dune (2021)"
SHOW = "VisionQuest (2025)"
SEASON = f"{SHOW} - Season 01"


class KnownTmdb(Tmdb):
    """TMDB by id: Dune (8), VisionQuest (7), Heat (9); a name is never searched."""

    def __init__(self) -> None:
        super().__init__()
        self.searched = 0

    async def search_tv(self, query: str, year: int | None) -> list[TMDBTitle]:
        self.searched += 1
        return await super().search_tv(query, year)

    async def search_movie(self, query: str, year: int | None) -> list[TMDBTitle]:
        self.searched += 1
        return await super().search_movie(query, year)

    async def details(self, kind: MediaKind, tmdb_id: int) -> TMDBTitle | None:
        titles = {
            (MediaKind.MOVIE, 8): TMDBTitle(id=8, title="Dune", date="2021-09-15"),
            (MediaKind.MOVIE, 9): TMDBTitle(id=9, title="Heat", date="1995-12-15"),
            (MediaKind.EPISODE, 7): TMDBTitle(id=7, title="VisionQuest", date="2025-01-10"),
        }
        return titles.get((kind, tmdb_id))

    async def season(self, tv_id: int, number: int) -> TMDBSeason | None:
        names = {1: "No Strings", 2: "Theseus", 3: "Third Thing"}
        episodes = tuple(TMDBSeasonEpisode(episode_number=n, name=m) for n, m in names.items())
        return TMDBSeason(season_number=number, episodes=episodes)


class Lookup:
    """AirGrabber's lookup of old copies, faked (`upgrade.ElsewhereLike`)."""

    def __init__(self, files: Sequence[OldCopy] = ()) -> None:
        self.files = tuple(files)
        self.asked: list[tuple[MediaKind, int, int | None, tuple[int, ...]]] = []

    async def copies(
        self,
        download: Path,
        kind: MediaKind,
        tmdb_id: int,
        season: int | None,
        episodes: tuple[int, ...],
    ) -> OldCopies | None:
        self.asked.append((kind, tmdb_id, season, episodes))
        return OldCopies(self.files, False)


class Rules:
    def __init__(self, *rules: Rule) -> None:
        self.current = tuple(rules)
        self.generation: int | None = 1

    async def first_look_done(self, rule_ids: Any, *, generation: int | None = None) -> None:
        return None

    async def mark_fresh(self, rule_id: int) -> None:
        return None


class MoveCase(RenamerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.known = KnownTmdb()
        self.parts = dataclasses.replace(self.parts, tmdb=self.known)
        self.src = self.tmp / "Downloaded and To See"
        self.src_movies = self.src / "movies"
        self.src_series = self.src / "series"
        for folder in (self.src_movies, self.src_series):
            folder.mkdir(parents=True)
        await self.settings.update(
            series_folder=str(self.folders.series), movies_folder=str(self.folders.movies)
        )
        self.moves_to = self.mover()

    def mover(self) -> MoveTo:
        auto = self.renamer(Clock())
        return MoveTo(auto, Resolver(self.known, MatchRepo(self.db)))

    def film(self, name: str = "Dune.2021.2160p.WEB-DL.mkv", *, folder: bool = True) -> Path:
        release = self.src_movies / Path(name).stem if folder else self.src_movies
        release.mkdir(parents=True, exist_ok=True)
        file = release / name
        file.write_bytes(b"video")
        return file

    def episode(self, number: int, season: int = 1, show: str = "VisionQuest") -> Path:
        folder = self.src_series / show / f"Season {season:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / f"{show}.S{season:02d}E{number:02d}.1080p.WEB.mkv"
        file.write_bytes(b"episode")
        return file

    def movie_item(self, path: Path, tmdb_id: int = 8) -> MoveItem:
        return MoveItem(path, MediaKind.MOVIE, tmdb_id, root=self.src_movies)

    def episode_item(
        self, path: Path, number: int, season: int = 1, end: int | None = None
    ) -> MoveItem:
        return MoveItem(path, MediaKind.EPISODE, 7, season, number, end, root=self.src_series)

    def request(self, *items: MoveItem, taken: Any = "ask") -> MoveRequest:
        return MoveRequest(
            tuple(items), self.folders.series, self.folders.movies, taken
        )

    @property
    def dune(self) -> Path:
        return self.folders.movies / DUNE / f"{DUNE}.mkv"

    def verdicts(self, look: MoveLook) -> list[Verdict]:
        return [entry.verdict for entry in look.items]


class MovesTest(MoveCase):
    async def test_a_film_goes_to_the_place_named_as_the_rules_name_it(self) -> None:
        file = self.film()
        result = await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertEqual((result.moved, len(result.failed), result.cancelled), (1, 0, False))
        self.assertEqual(self.dune.read_bytes(), b"video")
        self.assertFalse(file.exists())
        self.assertTrue(self.src_movies.is_dir())  # the folder the files were found in stays
        self.assertFalse(file.parent.exists())  # its own, emptied folder is tidied

    async def test_it_is_one_journaled_run_of_the_app(self) -> None:
        files = [self.episode(n) for n in (1, 2)]
        request = self.request(*(self.episode_item(f, n) for n, f in enumerate(files, 1)))
        result = await self.moves_to.move(request)
        self.assertEqual(result.moved, 2)
        runs = await self.history.list_runs()
        self.assertEqual([r.id for r in runs], [result.run_id])
        self.assertEqual(runs[0].source, RunSource.APP)
        renames = [o for o in await self.history.operations(result.run_id or 0) if o.kind is OpKind.RENAME]
        self.assertEqual(len(renames), 2)

    async def test_episodes_get_their_season_folder_and_tmdb_names(self) -> None:
        files = [self.episode(1), self.episode(2)]
        await self.moves_to.move(
            self.request(*(self.episode_item(f, n) for n, f in enumerate(files, 1)))
        )
        season = self.folders.series / SHOW / SEASON
        self.assertTrue((season / f"{SHOW} - S01E01 - No Strings.mkv").exists())
        self.assertTrue((season / f"{SHOW} - S01E02 - Theseus.mkv").exists())

    async def test_the_title_is_known_so_the_files_own_name_is_never_searched(self) -> None:
        file = self.film("completely.wrong.name.mkv")
        await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertTrue(self.dune.exists())
        self.assertEqual(self.known.searched, 0)

    async def test_a_multi_episode_file_is_named_for_all_its_episodes(self) -> None:
        file = self.episode(1)
        await self.moves_to.move(self.request(self.episode_item(file, 1, end=2)))
        [moved] = (self.folders.series / SHOW / SEASON).iterdir()
        self.assertIn("E01", moved.name)
        self.assertIn("E02", moved.name)

    async def test_subtitles_go_along_with_their_new_names(self) -> None:
        file = self.film()
        (file.parent / "Dune.2021.2160p.WEB-DL.en.srt").write_bytes(b"sub")
        await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertEqual((self.dune.parent / f"{DUNE}.en.srt").read_bytes(), b"sub")
        self.assertFalse(file.parent.exists())

    async def test_the_place_wants_names_by_the_rule_whose_destination_it_is(self) -> None:
        flat = Rule(
            id=4,
            folder=str(self.src),
            films=RuleTarget(preset="Movie (Flat)", to="folder", folder=str(self.folders.movies)),
        )
        self.parts = dataclasses.replace(self.parts, rules=Rules(flat))
        mover = self.mover()
        file = self.film()
        await mover.move(self.request(self.movie_item(file)))
        flat_name = self.folders.movies / f"{DUNE}.mkv"
        self.assertTrue(flat_name.exists(), [str(p) for p in self.folders.movies.rglob("*")])

    async def test_the_source_folder_holding_another_video_stays(self) -> None:
        file = self.film("Dune.2021.mkv")
        other = file.parent / "Extras.mkv"
        other.write_bytes(b"other")
        await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertTrue(self.dune.exists())
        self.assertEqual(other.read_bytes(), b"other")
        self.assertTrue(file.parent.is_dir())

    async def test_a_show_folder_is_tidied_only_once_empty(self) -> None:
        first, second = self.episode(1), self.episode(2)
        await self.moves_to.move(self.request(self.episode_item(first, 1)))
        self.assertTrue(second.exists())
        self.assertTrue(second.parent.is_dir())  # the other episode keeps the folders
        await self.moves_to.move(self.request(self.episode_item(second, 2)))
        self.assertFalse((self.src_series / "VisionQuest").exists())
        self.assertTrue(self.src_series.is_dir())

    async def test_a_whole_show_is_one_run_with_progress_to_the_end(self) -> None:
        files = [self.episode(n) for n in range(1, 121)]
        request = self.request(*(self.episode_item(f, n) for n, f in enumerate(files, 1)))
        heard: list[MoveProgress] = []
        result = await self.moves_to.move(request, on_progress=heard.append)
        self.assertEqual(result.moved, 120)
        self.assertEqual(len(await self.history.list_runs()), 1)
        self.assertTrue(heard)
        self.assertEqual(heard[-1].total, 120)
        self.assertEqual(heard[-1].done, 120)
        self.assertEqual(heard[-1].fraction, 1.0)
        self.assertEqual([p.done for p in heard], sorted(p.done for p in heard))  # never back


class LookTest(MoveCase):
    async def test_every_verdict(self) -> None:
        go = self.film("Dune.2021.mkv")
        here = self.folders.movies / "Heat (1995)"
        here.mkdir()
        placed = here / "Heat (1995).mkv"
        placed.write_bytes(b"in place")
        gone = self.src_movies / "Gone.mkv"
        taken = self.film("Heat.1995.1080p.mkv")
        stray = self.src / "other" / "Odd.mkv"
        look = await self.moves_to.look(
            self.request(
                self.movie_item(go),
                self.movie_item(placed, 9),
                self.movie_item(gone, 9),
                self.movie_item(taken, 9),
                self.movie_item(stray, 10),
            )
        )
        self.assertEqual(
            self.verdicts(look),
            [Verdict.GO, Verdict.SAME_PLACE, Verdict.MISSING, Verdict.THERE_ALREADY, Verdict.MISSING],
        )
        self.assertEqual(look.items[0].name, f"{DUNE}.mkv")

    async def test_look_changes_nothing(self) -> None:
        file = self.film()
        await self.moves_to.look(self.request(self.movie_item(file)))
        self.assertTrue(file.exists())
        self.assertFalse(self.dune.exists())
        self.assertEqual(await self.history.list_runs(), [])

    async def test_no_folder_for_the_kind_or_one_that_is_not_there(self) -> None:
        file = self.film()
        none = MoveRequest((self.movie_item(file),), self.folders.series, None, "ask")
        away = MoveRequest(
            (self.movie_item(file),), self.folders.series, self.tmp / "gone", "ask"
        )
        for request in (none, away):
            look = await self.moves_to.look(request)
            self.assertEqual(self.verdicts(look), [Verdict.NO_FOLDER])
            result = await self.moves_to.move(request)
            self.assertEqual((result.moved, len(result.skipped)), (0, 1))
        self.assertTrue(file.exists())
        self.assertFalse((self.tmp / "gone").exists())  # nothing is created above the place

    async def test_other_when_the_title_cannot_be_named(self) -> None:
        file = self.film()
        unknown = self.movie_item(file, 999)  # TMDB doesn't know it
        no_season = MoveItem(
            self.episode(1), MediaKind.EPISODE, 7, None, 1, None, self.src_series
        )
        look = await self.moves_to.look(self.request(unknown, no_season))
        self.assertEqual(self.verdicts(look), [Verdict.OTHER, Verdict.OTHER])
        self.assertEqual([e.why for e in look.items], ["no_tmdb", "no_episode"])

    async def test_two_versions_of_a_film_in_the_source_the_better_one_goes(self) -> None:
        small = self.film("Dune.2021.720p.mkv")
        big = self.film("Dune.2021.2160p.mkv")
        look = await self.moves_to.look(self.request(self.movie_item(small), self.movie_item(big)))
        self.assertEqual(self.verdicts(look), [Verdict.DUPLICATE, Verdict.GO])
        result = await self.moves_to.move(self.request(self.movie_item(small), self.movie_item(big)))
        self.assertEqual(result.moved, 1)
        self.assertTrue(small.exists())  # the other stays where it was
        self.assertFalse(big.exists())
        self.assertEqual([e.verdict for e in result.skipped], [Verdict.DUPLICATE])

    async def test_a_name_taken_in_the_place_is_there_already(self) -> None:
        self.dune.parent.mkdir(parents=True)
        self.dune.write_bytes(b"bigger old file")
        file = self.film()
        look = await self.moves_to.look(self.request(self.movie_item(file)))
        entry = look.items[0]
        self.assertEqual(entry.verdict, Verdict.THERE_ALREADY)
        self.assertFalse(entry.identical)

    async def test_the_same_file_under_the_name_is_identical(self) -> None:
        self.dune.parent.mkdir(parents=True)
        self.dune.write_bytes(b"video")
        file = self.film()
        entry = (await self.moves_to.look(self.request(self.movie_item(file)))).items[0]
        self.assertEqual((entry.verdict, entry.identical), (Verdict.THERE_ALREADY, True))

    async def test_there_under_another_kind_of_video_is_there_already(self) -> None:
        old = self.folders.movies / DUNE / f"{DUNE}.mp4"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        file = self.film()
        look = await self.moves_to.look(self.request(self.movie_item(file)))
        self.assertEqual(self.verdicts(look), [Verdict.THERE_ALREADY])

    async def test_there_in_another_folder_of_the_place_is_found_by_the_lookup(self) -> None:
        old = self.folders.movies / "Low quality" / "Dune.2021.DVDRip.avi"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        lookup = Lookup([OldCopy(old, self.folders.movies, "480")])
        mover = self.mover()
        mover.auto.use_elsewhere(lookup)
        file = self.film()
        entry = (await mover.look(self.request(self.movie_item(file)))).items[0]
        self.assertEqual(entry.verdict, Verdict.THERE_ALREADY)
        self.assertEqual((entry.have, entry.new), ("480p", "4K"))
        self.assertEqual(lookup.asked, [(MediaKind.MOVIE, 8, None, ())])

    async def test_files_of_the_request_and_other_folders_are_not_old_copies(self) -> None:
        # The lookup knows every file of the title, the downloaded ones too.
        file = self.film("Dune.2021.2160p.mkv")
        twin = self.film("Dune.2021.720p.mkv")
        elsewhere = self.tmp / "Other library" / "Dune.mkv"
        elsewhere.parent.mkdir()
        elsewhere.write_bytes(b"x")
        lookup = Lookup(
            [
                OldCopy(file, self.src_movies),
                OldCopy(twin, self.src_movies),
                OldCopy(elsewhere, elsewhere.parent),
            ]
        )
        mover = self.mover()
        mover.auto.use_elsewhere(lookup)
        look = await mover.look(self.request(self.movie_item(file)))
        self.assertEqual(self.verdicts(look), [Verdict.GO])

    async def test_a_lookup_that_fails_knows_nothing(self) -> None:
        class Broken:
            async def copies(self, *args: Any) -> OldCopies | None:
                raise RuntimeError("boom")

        mover = self.mover()
        mover.auto.use_elsewhere(Broken())
        file = self.film()
        look = await mover.look(self.request(self.movie_item(file)))
        self.assertEqual(self.verdicts(look), [Verdict.GO])


class TakenTest(MoveCase):
    def old_copy(self, data: bytes = b"old copy") -> Path:
        old = self.folders.movies / DUNE / f"{DUNE}.mkv"
        old.parent.mkdir(parents=True)
        old.write_bytes(data)
        (old.parent / f"{DUNE}.en.srt").write_bytes(b"old subtitle")
        return old

    async def test_ask_moves_nothing_at_all_and_lists_the_taken(self) -> None:
        old = self.old_copy()
        taken, free = self.film("Dune.2021.mkv"), self.film("Heat.1995.mkv")
        result = await self.moves_to.move(
            self.request(self.movie_item(taken), self.movie_item(free, 9), taken="ask")
        )
        self.assertEqual(result.moved, 0)
        self.assertEqual([e.item.path for e in result.asked], [taken])
        self.assertTrue(taken.exists() and free.exists())
        self.assertEqual(old.read_bytes(), b"old copy")
        self.assertEqual(await self.history.list_runs(), [])

    async def test_skip_leaves_the_taken_and_moves_the_rest(self) -> None:
        old = self.old_copy()
        taken, free = self.film("Dune.2021.mkv"), self.film("Heat.1995.mkv")
        result = await self.moves_to.move(
            self.request(self.movie_item(taken), self.movie_item(free, 9), taken="skip")
        )
        self.assertEqual(result.moved, 1)
        self.assertEqual([e.verdict for e in result.skipped], [Verdict.THERE_ALREADY])
        self.assertTrue(taken.exists())
        self.assertEqual(old.read_bytes(), b"old copy")
        self.assertTrue((self.folders.movies / "Heat (1995)" / "Heat (1995).mkv").exists())

    async def test_replace_sends_the_old_copy_to_duplicates_in_the_same_run(self) -> None:
        old = self.old_copy()
        taken = self.film("Dune.2021.2160p.mkv")
        result = await self.moves_to.move(self.request(self.movie_item(taken), taken="replace"))
        self.assertEqual((result.moved, result.replaced), (1, 1))
        self.assertEqual(old.read_bytes(), b"video")
        aside = self.folders.movies.parent / "Duplicates" / "Movies" / DUNE
        self.assertEqual((aside / f"{DUNE}.mkv").read_bytes(), b"old copy")
        self.assertEqual((aside / f"{DUNE}.en.srt").read_bytes(), b"old subtitle")
        self.assertEqual(len(await self.history.list_runs()), 1)

    async def test_replace_takes_an_old_copy_in_another_folder_of_the_place_too(self) -> None:
        old = self.folders.movies / "Low quality" / DUNE / "Dune.2021.DVDRip.avi"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"dvd")
        mover = self.mover()
        mover.auto.use_elsewhere(Lookup([OldCopy(old, self.folders.movies)]))
        file = self.film()
        result = await mover.move(self.request(self.movie_item(file), taken="replace"))
        self.assertEqual((result.moved, result.replaced), (1, 1))
        self.assertEqual(self.dune.read_bytes(), b"video")
        self.assertFalse(old.exists())
        aside = self.folders.movies.parent / "Duplicates" / "Movies" / "Low quality" / DUNE
        self.assertEqual((aside / old.name).read_bytes(), b"dvd")

    async def test_undo_of_a_replace_puts_both_back(self) -> None:
        old = self.old_copy()
        taken = self.film("Dune.2021.2160p.mkv")
        result = await self.moves_to.move(self.request(self.movie_item(taken), taken="replace"))
        assert result.run_id is not None
        undone = await self.undo.undo_run(result.run_id)
        self.assertEqual(undone.skipped, [])
        self.assertEqual(old.read_bytes(), b"old copy")
        self.assertEqual(taken.read_bytes(), b"video")

    async def test_the_same_file_in_place_is_not_overwritten_by_skip(self) -> None:
        self.dune.parent.mkdir(parents=True)
        self.dune.write_bytes(b"video")
        file = self.film()
        result = await self.moves_to.move(self.request(self.movie_item(file), taken="skip"))
        self.assertEqual(result.moved, 0)
        self.assertTrue(file.exists())
        self.assertEqual(self.dune.read_bytes(), b"video")


class ReplaceAtARootTest(MoveCase):
    async def test_a_share_root_without_a_place_asks_instead_of_replacing(self) -> None:
        old = self.folders.movies / DUNE / f"{DUNE}.mkv"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        file = self.film()
        movies = self.folders.movies
        with mock.patch.object(duplicates_module, "is_root", lambda folder: folder == movies):
            result = await self.moves_to.move(self.request(self.movie_item(file), taken="replace"))
        self.assertEqual(result.moved, 0)
        self.assertEqual([e.verdict for e in result.skipped], [Verdict.THERE_ALREADY])
        self.assertEqual(old.read_bytes(), b"old")
        self.assertTrue(file.exists())

    async def test_with_the_owners_place_it_replaces(self) -> None:
        old = self.folders.movies / DUNE / f"{DUNE}.mkv"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        place = self.tmp / "Aside"
        mover = MoveTo(self.moves_to.auto, Resolver(self.known, MatchRepo(self.db)), aside_place=lambda: place)
        file = self.film()
        movies = self.folders.movies
        with mock.patch.object(duplicates_module, "is_root", lambda folder: folder == movies):
            result = await mover.move(self.request(self.movie_item(file), taken="replace"))
        self.assertEqual((result.moved, result.replaced), (1, 1))
        self.assertEqual(old.read_bytes(), b"video")
        self.assertEqual((place / movies.name / DUNE / f"{DUNE}.mkv").read_bytes(), b"old")


class RecordsAndExtrasTest(MoveCase):
    async def test_the_move_record_hears_the_title_so_plex_scans_the_new_folder(self) -> None:
        heard: list[ResolvedMedia | None] = []

        class Notes:
            def note(self, planned: Any, media: ResolvedMedia | None) -> None:
                heard.append(media)

        executor = Executor(self.history, FakePosters(), None, moves=Notes())
        self.parts = dataclasses.replace(self.parts, executor=executor)
        mover = self.mover()
        await mover.move(self.request(self.movie_item(self.film())))
        self.assertEqual([m.tmdb_id for m in heard if m], [8])

    async def test_the_extras_of_the_destinations_rule_are_made_too(self) -> None:
        rule = Rule(
            id=4,
            folder=str(self.src),
            films=RuleTarget(
                preset="Movie (Folder)", extras={"nfo": True}, to="folder", folder=str(self.folders.movies)
            ),
        )
        self.parts = dataclasses.replace(self.parts, rules=Rules(rule))
        mover = self.mover()
        await mover.move(self.request(self.movie_item(self.film())))
        self.assertTrue(self.dune.with_suffix(".nfo").exists())

    async def test_without_such_a_rule_the_plain_preset_makes_no_extras(self) -> None:
        await self.moves_to.move(self.request(self.movie_item(self.film())))
        self.assertFalse(self.dune.with_suffix(".nfo").exists())


class UndoTest(MoveCase):
    async def test_undo_puts_the_files_and_subtitles_back_where_they_were(self) -> None:
        file = self.film()
        subtitle = file.parent / "Dune.2021.2160p.WEB-DL.en.srt"
        subtitle.write_bytes(b"sub")
        result = await self.moves_to.move(self.request(self.movie_item(file)))
        assert result.run_id is not None
        undone = await self.undo.undo_run(result.run_id)
        self.assertEqual(undone.skipped, [])
        self.assertEqual(file.read_bytes(), b"video")
        self.assertEqual(subtitle.read_bytes(), b"sub")
        self.assertFalse(self.dune.exists())

    async def test_undo_when_something_already_moved_the_new_file_on(self) -> None:
        files = [self.episode(1), self.episode(2)]
        result = await self.moves_to.move(
            self.request(*(self.episode_item(f, n) for n, f in enumerate(files, 1)))
        )
        assert result.run_id is not None
        season = self.folders.series / SHOW / SEASON
        gone = season / f"{SHOW} - S01E01 - No Strings.mkv"
        away = self.tmp / "taken away.mkv"
        gone.rename(away)  # Plex, a rule or the owner handled it meanwhile
        undone = await self.undo.undo_run(result.run_id)
        self.assertEqual(len(undone.skipped), 1)
        self.assertTrue(away.exists())  # never chased
        self.assertTrue(files[1].exists())  # the other one is back
        self.assertFalse(files[0].exists())


class SafetyTest(MoveCase):
    async def test_a_run_already_busy_is_refused_at_once(self) -> None:
        file = self.film()
        async with self.run_lock:
            with self.assertRaises(MoveBusy):
                await asyncio.wait_for(self.moves_to.move(self.request(self.movie_item(file))), 2)
        self.assertTrue(file.exists())

    async def test_a_place_asleep_stops_it_before_anything_is_touched(self) -> None:
        file = self.film()
        release = threading.Event()
        real = fsops.is_dir

        def asleep(path: Path) -> bool:
            if path == self.folders.movies:
                release.wait(5)
            return real(path)

        self.moves_to.STEP_TIMEOUT_S = 0.1
        self.addCleanup(release.set)
        with mock.patch.object(fsops, "is_dir", asleep):
            with self.assertRaises(PlaceNotAnswering):
                await self.moves_to.move(self.request(self.movie_item(file)))
            with self.assertRaises(PlaceNotAnswering):
                await self.moves_to.look(self.request(self.movie_item(file)))
        release.set()
        self.assertTrue(file.exists())
        self.assertEqual(await self.history.list_runs(), [])

    async def test_cancel_between_files_keeps_what_moved_as_one_run(self) -> None:
        files = [self.episode(n) for n in range(1, 4)]
        cancel = asyncio.Event()

        def stop_after_first(progress: MoveProgress) -> None:
            if progress.done >= 1:
                cancel.set()

        result = await self.moves_to.move(
            self.request(*(self.episode_item(f, n) for n, f in enumerate(files, 1))),
            on_progress=stop_after_first,
            cancel=cancel,
        )
        self.assertTrue(result.cancelled)
        self.assertEqual(result.moved, 1)
        self.assertEqual([f.exists() for f in files], [False, True, True])
        self.assertEqual(len(await self.history.list_runs()), 1)

    async def test_between_drives_a_file_is_copied_checked_and_removed(self) -> None:
        file = self.film()
        real = os.rename

        def other_drive(src: Any, dst: Any) -> None:
            if str(src).endswith(file.name):  # only the move itself; the copy's own last step is a rename
                raise OSError(errno.EXDEV, "cross-device")
            real(src, dst)

        with mock.patch("os.rename", other_drive):
            result = await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertEqual(result.moved, 1)
        self.assertEqual(self.dune.read_bytes(), b"video")
        self.assertFalse(file.exists())

    async def test_a_copy_that_fails_leaves_the_file_whole_in_the_source(self) -> None:
        file = self.film()

        def other_drive(src: Any, dst: Any) -> None:
            raise OSError(errno.EXDEV, "cross-device")

        def broken(src: Path, dst: Path, *args: Any, **kwargs: Any) -> None:
            raise OSError(errno.EIO, "the NAS went away")

        with (
            mock.patch("os.rename", other_drive),
            mock.patch.object(fsops, "_copy_then_delete", broken),
        ):
            result = await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertEqual((result.moved, len(result.failed)), (0, 1))
        self.assertEqual(file.read_bytes(), b"video")
        self.assertFalse(self.dune.exists())
        self.assertNotIn(str(file), result.failed[0].reason)  # one sentence, never a path

    async def test_nothing_is_ever_deleted(self) -> None:
        old = self.folders.movies / DUNE / f"{DUNE}.mkv"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        file = self.film()
        await self.moves_to.move(self.request(self.movie_item(file), taken="replace"))
        kinds = {
            o.kind
            for run in await self.history.list_runs()
            for o in await self.history.operations(run.id)
        }
        self.assertNotIn(OpKind.DELETE_FILE, kinds)

    async def test_the_logs_hold_counts_never_names(self) -> None:
        file = self.film("Dune.2021.SECRETNAME.mkv")
        with self.assertLogs("app.forge.core.move_to", level="INFO") as logs:
            await self.moves_to.move(self.request(self.movie_item(file)))
        text = "\n".join(logs.output)
        self.assertNotIn("SECRETNAME", text)
        self.assertNotIn(str(self.tmp), text)
        self.assertNotIn("Dune", text)


class HelpersTest(MoveCase):
    async def test_a_cleared_download_folder_follows_the_cleanup_setting(self) -> None:
        await self.settings.update(clean_downloads=True)
        file = self.film()
        junk = file.parent / "info.txt"
        junk.write_bytes(b"junk")
        os.utime(junk, (1_000_000_000, 1_000_000_000))  # a leftover of an old download, not a fresh one
        await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertFalse(file.parent.exists())

    async def test_result_type_is_the_published_shape(self) -> None:
        file = self.film()
        result = await self.moves_to.move(self.request(self.movie_item(file)))
        self.assertIsInstance(result, MoveResult)
        self.assertEqual(result.asked, ())
        self.assertEqual(result.skipped, ())
