"""Where else a film or episode is in the library (app/services/old_copies.py): the lookup MediaForge
asks before it sorts a download that is already there (an upgrade replaces its old copy), with fakes
for Plex, ▶ Play's places and the folder library: never a real Plex, NAS or disk."""

from __future__ import annotations

import logging
import unittest
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.forge.models.media import MediaKind
from app.models import GrabTarget, MediaType, Show
from app.models.folder_library import FileKind, LibraryFile
from app.models.plex import LibraryKind, PlexCopy, PlexTitle
from app.services.by_hand import ByHand
from app.services.old_copies import OldCopyLookup, library_of
from app.services.playback import Located, PlayOutcome, PlayProblem
from app.services.plex import PlexError, PlexUnreachable

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
DOWNLOAD = Path("D:/Downloads/Aeon.Flux.2005.2160p/Aeon.Flux.2005.2160p.mkv")
FILM = GrabTarget(media_type=MediaType.MOVIE, media_id=8202)
SHOW = Show(id=44933, name="Severance")


class FakePlex:
    def __init__(self) -> None:
        self.connected = True
        self.films: dict[str, list[PlexCopy]] = {}
        self.episodes: dict[tuple[str, int, int], list[PlexCopy]] = {}
        self.trouble: Exception | None = None

    async def film_files(self, key: str) -> list[PlexCopy]:
        if self.trouble:
            raise self.trouble
        return list(self.films.get(key, []))

    async def episode_files(
        self, show: PlexTitle, season: int, numbers: Collection[int]
    ) -> list[PlexCopy]:
        if self.trouble:
            raise self.trouble
        found: list[PlexCopy] = []
        for number in numbers:
            found += self.episodes.get((show.key, season, number), [])
        return found


class FakeWhere:
    def __init__(self) -> None:
        self.titles: list[PlexTitle] = []
        self.here: dict[str, str] = {}  # the server's path -> this PC's
        self.asleep: set[str] = set()
        self.roots: dict[str, list[str]] = {"movie": [], "show": []}

    async def plex_titles(self) -> list[PlexTitle]:
        return list(self.titles)

    async def reach(self, kind: LibraryKind, server_file: str) -> Located | PlayOutcome:
        if server_file in self.asleep:
            return PlayOutcome("", kind, problem=PlayProblem.TIMED_OUT)
        if server_file in self.here:
            return Located("", kind, self.here[server_file])
        return PlayOutcome("", kind, problem=PlayProblem.NOT_FOUND)

    async def library_roots(self, kind: LibraryKind) -> list[str]:
        return list(self.roots[kind])


class FakeFolders:
    def __init__(self) -> None:
        self.on = True
        self.files: list[LibraryFile] = []

    async def files_of(
        self, kind: FileKind, tmdb_id: int, season: int | None = None,
        episodes: Collection[int] = (),
    ) -> list[LibraryFile]:
        return [f for f in self.files if f.kind == kind]


def lib_file(path: str, kind: FileKind = "movie", quality: str | None = None) -> LibraryFile:
    return LibraryFile(path=path, size=1, mtime=0.0, kind=kind, tmdb_id=8202, quality=quality,
                       recognised=True)


class LookupCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.plex = FakePlex()
        self.where = FakeWhere()
        self.folders = FakeFolders()
        self.marks = ByHand(None, now=lambda: NOW)
        self.shows = {SHOW.id: SHOW}
        self.tmdb = {SHOW.id: 95396}

        async def show(show_id: int) -> Show | None:
            return self.shows.get(show_id)

        async def tmdb_id(one: Show) -> int | None:
            return self.tmdb.get(one.id)

        self.lookup = OldCopyLookup(
            plex=self.plex, where=self.where, folders=self.folders, by_hand=self.marks,
            show=show, show_tmdb_id=tmdb_id,
        )
        self.where.titles = [PlexTitle(kind="movie", key="3001", title="Aeon Flux", tmdb_id=8202)]

    async def film(self) -> Any:
        return await self.lookup.copies(DOWNLOAD, MediaKind.MOVIE, 8202, None, ())

    def listed(self, answer: Any) -> list[tuple[str, str, str | None]]:
        return [
            (str(c.path).replace("\\", "/"), str(c.library).replace("\\", "/").rstrip("/"),
             getattr(c, "quality", None))
            for c in answer.files
        ]


class FilmTests(LookupCase):
    async def test_plex_versions_and_folder_files_each_once_with_their_library(self) -> None:
        self.plex.films["3001"] = [
            PlexCopy(file="/volume1/Movies/Aeon Flux (2005)/Aeon Flux (2005).mkv", quality="1080p"),
            PlexCopy(file="/volume1/Low/Aeon Flux (2005).mkv", quality="720p"),
        ]
        self.where.here = {
            "/volume1/Movies/Aeon Flux (2005)/Aeon Flux (2005).mkv":
                "//nas/Movies/Aeon Flux (2005)/Aeon Flux (2005).mkv",
            "/volume1/Low/Aeon Flux (2005).mkv": "//nas/Movies/Low quality/Aeon Flux (2005).mkv",
        }
        self.where.roots["movie"] = ["//nas/Movies", "//nas/Movies/Low quality", "E:/Other"]
        self.folders.files = [
            lib_file("//nas/Movies/Aeon Flux (2005)/Aeon Flux (2005).mkv", quality="1080p"),  # also Plex's
            lib_file("E:/Other/Aeon Flux.mkv", quality="SD"),
        ]
        answer = await self.film()
        expected = [
            ("//nas/Movies/Aeon Flux (2005)/Aeon Flux (2005).mkv", "//nas/Movies", "1080p"),
            ("//nas/Movies/Low quality/Aeon Flux (2005).mkv", "//nas/Movies/Low quality", "720p"),
            ("E:/Other/Aeon Flux.mkv", "E:/Other", "SD"),
        ]
        with_quality = [(p, lib, q) for p, lib, q in self.listed(answer)]
        if "quality" in type(answer.files[0])._fields:
            self.assertEqual(with_quality, expected)
        else:
            self.assertEqual([(p, lib) for p, lib, _q in with_quality], [(p, lib) for p, lib, _q in expected])

    async def test_never_the_download_itself(self) -> None:
        self.folders.files = [lib_file(str(DOWNLOAD)), lib_file("E:/Other/Aeon Flux.mkv")]
        answer = await self.film()
        self.assertEqual([p for p, _l, _q in self.listed(answer)], ["E:/Other/Aeon Flux.mkv"])

    async def test_a_file_not_there_from_this_pc_is_left_out(self) -> None:
        self.plex.films["3001"] = [PlexCopy(file="/volume1/gone.mkv", quality="1080p")]
        self.assertEqual((await self.film()).files, ())

    async def test_a_share_that_does_not_answer_means_nothing_is_known(self) -> None:
        self.plex.films["3001"] = [PlexCopy(file="/volume1/a.mkv"), PlexCopy(file="/volume1/b.mkv")]
        self.where.here = {"/volume1/a.mkv": "//nas/Movies/a.mkv"}
        self.where.asleep = {"/volume1/b.mkv"}
        self.assertIsNone(await self.film())

    async def test_plex_trouble_means_nothing_is_known(self) -> None:
        self.plex.trouble = PlexUnreachable("secret title")
        with self.assertLogs("app.services.old_copies", logging.INFO) as logged:
            self.assertIsNone(await self.film())
        self.assertNotIn("secret", "\n".join(logged.output))
        self.plex.trouble = PlexError("x")
        self.assertIsNone(await self.film())

    async def test_without_plex_the_folders_answer(self) -> None:
        self.plex.connected = False
        self.folders.files = [lib_file("E:/Other/Aeon Flux.mkv", quality="1080p")]
        answer = await self.film()
        self.assertEqual(len(answer.files), 1)

    async def test_folders_that_are_off_give_nothing(self) -> None:
        self.folders.on = False
        self.folders.files = [lib_file("E:/Other/Aeon Flux.mkv")]
        self.assertEqual((await self.film()).files, ())

    async def test_a_file_in_no_known_library_folder_is_its_own_folders(self) -> None:
        self.folders.files = [lib_file("E:/Somewhere/Aeon Flux.mkv")]
        self.assertEqual(self.listed(await self.film())[0][1], "E:/Somewhere")

    async def test_the_library_folder_is_the_longest_that_holds_it(self) -> None:
        roots = ["E:/Movies", "E:/Movies/Low quality"]
        self.assertEqual(library_of("E:/Movies/Low quality/x.mkv", roots), "E:/Movies/Low quality")
        self.assertEqual(library_of("E:/Movies/x.mkv", roots), "E:/Movies")
        self.assertEqual(library_of("E:/MoviesTwo/x.mkv", roots), str(Path("E:/MoviesTwo")))

    async def test_the_log_gives_counts_only(self) -> None:
        self.folders.files = [lib_file("E:/Secret Place/Aeon Flux.mkv")]
        with self.assertLogs("app.services.old_copies", logging.INFO) as logged:
            await self.film()
        text = "\n".join(logged.output)
        for word in ("Secret", "Aeon", "8202", "E:/"):
            self.assertNotIn(word, text)
        self.assertIn("0 from Plex, 1 from the folders", text)


class ByHandTests(LookupCase):
    async def test_a_film_the_person_picked(self) -> None:
        self.assertFalse((await self.film()).by_hand)
        self.marks.mark(FILM)
        self.assertTrue((await self.film()).by_hand)

    async def test_an_unknown_one_is_not(self) -> None:
        self.marks.mark(GrabTarget(media_type=MediaType.MOVIE, media_id=1))
        self.assertFalse((await self.film()).by_hand)

    async def episodes(self, *numbers: int) -> Any:
        return await self.lookup.copies(DOWNLOAD, MediaKind.EPISODE, 95396, 2, tuple(numbers))

    async def test_an_episode_the_person_picked_is_found_by_the_shows_tmdb_id(self) -> None:
        self.marks.mark(GrabTarget(media_type=MediaType.TV, media_id=SHOW.id, season=2, episode=4))
        self.assertTrue((await self.episodes(4)).by_hand)
        self.assertFalse((await self.episodes(5)).by_hand)

    async def test_a_double_episode_needs_each_one_picked_or_the_whole_season(self) -> None:
        self.marks.mark(GrabTarget(media_type=MediaType.TV, media_id=SHOW.id, season=2, episode=4))
        self.assertFalse((await self.episodes(4, 5)).by_hand)
        self.marks.mark(GrabTarget(media_type=MediaType.TV, media_id=SHOW.id, season=2, episode=5))
        self.assertTrue((await self.episodes(4, 5)).by_hand)

    async def test_a_season_pack_the_person_picked_covers_its_episodes(self) -> None:
        self.marks.mark(GrabTarget(media_type=MediaType.TV, media_id=SHOW.id, season=2))
        self.assertTrue((await self.episodes(7)).by_hand)

    async def test_another_show_or_season_does_not_count(self) -> None:
        self.shows[9] = Show(id=9, name="Other")
        self.tmdb[9] = 1
        self.marks.mark(GrabTarget(media_type=MediaType.TV, media_id=9, season=2, episode=4))
        self.marks.mark(GrabTarget(media_type=MediaType.TV, media_id=SHOW.id, season=1, episode=4))
        self.assertFalse((await self.episodes(4)).by_hand)


class EpisodeTests(LookupCase):
    async def test_a_show_plex_keeps_as_two_titles_gives_both(self) -> None:
        one = PlexTitle(kind="show", key="1", title="Severance", tmdb_id=95396, tvdb_id=371980)
        two = PlexTitle(kind="show", key="2", title="Severance", tvdb_id=371980)  # no TMDB id
        self.where.titles = [one, two]
        self.plex.episodes[("1", 2, 4)] = [PlexCopy(file="/tv/a.mkv", quality="1080p")]
        self.plex.episodes[("2", 2, 4)] = [PlexCopy(file="/tv2/b.mkv", quality="720p")]
        self.where.here = {"/tv/a.mkv": "//nas/TV/a.mkv", "/tv2/b.mkv": "//nas/TV2/b.mkv"}
        answer = await self.lookup.copies(DOWNLOAD, MediaKind.EPISODE, 95396, 2, (4,))
        assert answer is not None
        self.assertEqual(len(answer.files), 2)

    async def test_the_folder_library_gives_files_holding_the_episode(self) -> None:
        self.where.titles = []
        self.folders.files = [lib_file("E:/TV/Severance S02E04.mkv", "episode", "1080p")]
        answer = await self.lookup.copies(DOWNLOAD, MediaKind.EPISODE, 95396, 2, (4,))
        assert answer is not None
        self.assertEqual(len(answer.files), 1)

    async def test_an_episode_without_a_season_or_numbers_says_nothing(self) -> None:
        self.assertIsNone(await self.lookup.copies(DOWNLOAD, MediaKind.EPISODE, 95396, None, (4,)))
        self.assertIsNone(await self.lookup.copies(DOWNLOAD, MediaKind.EPISODE, 95396, 2, ()))


if __name__ == "__main__":
    unittest.main()
