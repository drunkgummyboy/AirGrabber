"""Which files a title has for "Move to …" (app/services/move_files.py): the folder library's rows and
Plex's listing put together, kept to the library folders this PC knows, with what the asking person
watched. Fakes for Plex, ▶ Play's places and the folder library: never a real Plex, NAS or disk."""

from __future__ import annotations

import unittest

from app.models.folder_library import FileKind, LibraryFile
from app.models.plex import LibraryKind, PlexCopy, PlexFiles, PlexTitle
from app.services.move_files import Copy, FilesOf, What
from app.services.playback import Located, PlayOutcome, PlayProblem
from app.services.plex import PlexUnreachable

TMDB = 95396
DOWNLOADED = "\\\\nas\\Multimedia\\Downloaded and To See\\series"
LIBRARY = "\\\\nas\\Multimedia\\Series"
FILMS_DOWNLOADED = "\\\\nas\\Multimedia\\Downloaded and To See\\movies"
FILMS_LIBRARY = "\\\\nas\\Multimedia\\Movies"
SHOW = "Severance (2022)"


class FakePlex:
    def __init__(self) -> None:
        self.connected = True
        self.films: dict[str, PlexFiles] = {}
        self.shows: dict[str, list[PlexFiles]] = {}
        self.trouble: Exception | None = None

    async def film_copies(self, key: str) -> PlexFiles | None:
        if self.trouble:
            raise self.trouble
        return self.films.get(key)

    async def episode_copies(self, show: PlexTitle) -> list[PlexFiles]:
        if self.trouble:
            raise self.trouble
        return list(self.shows.get(show.key, []))


class FakeWhere:
    def __init__(self) -> None:
        self.titles: list[PlexTitle] = []
        self.here: dict[str, str] = {}  # the server's path -> this PC's
        self.asleep: set[str] = set()
        self.asked: list[str] = []  # the server files this PC was asked to find
        self.events: list[str] = []  # "reach" / "roots", in the order asked
        self.roots: dict[str, list[str]] = {
            "show": [DOWNLOADED, LIBRARY],
            "movie": [FILMS_DOWNLOADED, FILMS_LIBRARY],
        }

    async def plex_titles(self) -> list[PlexTitle]:
        return list(self.titles)

    async def reach(self, kind: LibraryKind, server_file: str) -> Located | PlayOutcome:
        self.asked.append(server_file)
        self.events.append("reach")
        if server_file in self.asleep:
            return PlayOutcome("", kind, problem=PlayProblem.TIMED_OUT)
        if server_file in self.here:
            return Located("", kind, self.here[server_file])
        return PlayOutcome("", kind, problem=PlayProblem.NOT_FOUND)

    async def library_roots(self, kind: LibraryKind) -> list[str]:
        self.events.append("roots")
        return list(self.roots[kind])


class FakeFolders:
    def __init__(self) -> None:
        self.on = True
        self.files: list[LibraryFile] = []
        self.watched: set[str] = set()
        self.asked_for: list[int] = []

    async def title_files(self, kind: FileKind, tmdb_id: int) -> list[LibraryFile]:
        return [f for f in self.files if f.kind == kind and f.tmdb_id == tmdb_id]

    async def watched_items(self, *, profile_id: int) -> set[str]:
        self.asked_for.append(profile_id)
        return set(self.watched)


def episode_file(path: str, season: int, episode: int, quality: str | None = None, end: int | None = None) -> LibraryFile:
    return LibraryFile(path=path, size=1, mtime=0.0, kind="episode", tmdb_id=TMDB, season=season,
                       episode=episode, episode_end=end, quality=quality, recognised=True)


def film_file(path: str, quality: str | None = None) -> LibraryFile:
    return LibraryFile(path=path, size=1, mtime=0.0, kind="movie", tmdb_id=603, quality=quality, recognised=True)


def plex_episode(key: str, season: int, episode: int, *files: tuple[str, str], watched: bool = False) -> PlexFiles:
    return PlexFiles(key=key, season=season, episode=episode, watched=watched,
                     copies=tuple(PlexCopy(file=f, quality=q) for q, f in files))


class FilesCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.plex = FakePlex()
        self.where = FakeWhere()
        self.folders = FakeFolders()
        self.files = FilesOf(self.folders, self.plex, self.where)
        self.where.titles = [PlexTitle(kind="show", key="77", title="Severance", tmdb_id=TMDB)]

    def path(self, *names: str, folder: str = DOWNLOADED) -> str:
        return "\\".join([folder, SHOW, *names])

    async def units(self, what: What, person: int = 1) -> list:  # type: ignore[type-arg]
        found = await self.files.units(what, person=person)
        assert found is not None
        return found


class FolderOnlyTests(FilesCase):
    async def test_a_season_gives_its_episodes_in_order_with_their_copies(self) -> None:
        self.folders.files = [
            episode_file(self.path("S01E02.mkv"), 1, 2, "1080p"),
            episode_file(self.path("S01E01.mkv"), 1, 1, "4K"),
            episode_file(self.path("S02E01.mkv"), 2, 1),
        ]
        units = await self.units(What("season", TMDB, season=1))
        self.assertEqual([(u.label, [c.quality for c in u.copies]) for u in units],
                         [("S01E01", ["4K"]), ("S01E02", ["1080p"])])

    async def test_a_show_gives_every_season_and_the_specials_last(self) -> None:
        self.folders.files = [
            episode_file(self.path("S00E01.mkv"), 0, 1),
            episode_file(self.path("S02E01.mkv"), 2, 1),
            episode_file(self.path("S01E01.mkv"), 1, 1),
        ]
        units = await self.units(What("show", TMDB))
        self.assertEqual([u.label for u in units], ["S01E01", "S02E01", "S00E01"])

    async def test_an_episode_is_only_itself_also_inside_a_double_episode_file(self) -> None:
        self.folders.files = [
            episode_file(self.path("S01E03-E04.mkv"), 1, 3, end=4),
            episode_file(self.path("S01E05.mkv"), 1, 5),
        ]
        units = await self.units(What("episode", TMDB, season=1, episode=4))
        self.assertEqual([u.label for u in units], ["S01E03-E04"])

    async def test_a_film_is_one_unit_with_every_copy_best_first(self) -> None:
        self.folders.files = [
            film_file(FILMS_DOWNLOADED + "\\The Matrix\\sd.mkv", "SD"),
            film_file(FILMS_DOWNLOADED + "\\The Matrix\\uhd.mkv", "4K"),
        ]
        (unit,) = await self.units(What("movie", 603))
        self.assertEqual(
            (unit.kind, unit.label, unit.season, [c.quality for c in unit.copies]),
            ("movie", "", None, ["4K", "SD"]),
        )

    async def test_a_file_outside_every_known_library_folder_is_left_out(self) -> None:
        self.folders.files = [
            episode_file("D:\\Elsewhere\\S01E01.mkv", 1, 1),
            episode_file(self.path("S01E02.mkv"), 1, 2),
            episode_file(DOWNLOADED + "2\\Show\\S01E03.mkv", 1, 3),  # a folder of another name
        ]
        units = await self.units(What("show", TMDB))
        self.assertEqual([u.label for u in units], ["S01E02"])

    async def test_each_copy_knows_the_library_folder_it_lies_in_the_deepest_one(self) -> None:
        self.where.roots["show"] = [DOWNLOADED, DOWNLOADED + "\\" + SHOW, LIBRARY]
        self.folders.files = [
            episode_file(self.path("S01E01.mkv"), 1, 1),
            episode_file(self.path("S01E01 (2).mkv", folder=LIBRARY), 1, 1),
        ]
        (unit,) = await self.units(What("episode", TMDB, season=1, episode=1))
        self.assertEqual(sorted(c.root for c in unit.copies), sorted([DOWNLOADED + "\\" + SHOW, LIBRARY]))

    async def test_the_folders_off_or_none_give_no_folder_files(self) -> None:
        self.folders.files = [episode_file(self.path("S01E01.mkv"), 1, 1)]
        self.folders.on = False
        self.assertEqual(await self.units(What("show", TMDB)), [])
        nobody = FilesOf(None, self.plex, self.where)
        self.assertEqual(await nobody.units(What("show", TMDB), person=1), [])


class WatchedTests(FilesCase):
    async def test_the_persons_own_mark_counts_and_only_for_that_person(self) -> None:
        self.folders.files = [
            episode_file(self.path("S01E01.mkv"), 1, 1),
            episode_file(self.path("S01E02.mkv"), 1, 2),
        ]
        self.folders.watched = {f"episode:{TMDB}:1:1"}
        units = await self.units(What("season", TMDB, season=1), person=7)
        self.assertEqual([(u.label, u.watched) for u in units], [("S01E01", True), ("S01E02", False)])
        self.assertEqual(self.folders.asked_for, [7])

    async def test_a_film_marked_in_the_folders(self) -> None:
        self.folders.files = [film_file(FILMS_DOWNLOADED + "\\The Matrix\\m.mkv")]
        self.folders.watched = {"movie:603"}
        (unit,) = await self.units(What("movie", 603))
        self.assertTrue(unit.watched)

    async def test_plexs_mark_counts_too(self) -> None:
        plex_path = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        self.where.here[plex_path] = self.path("S01E01.mkv", folder=LIBRARY)
        self.plex.shows["77"] = [plex_episode("501", 1, 1, ("1080p", plex_path), watched=True)]
        (unit,) = await self.units(What("show", TMDB))
        self.assertTrue(unit.watched)

    async def test_the_folder_mark_counts_for_an_episode_only_plex_has(self) -> None:
        plex_path = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        self.where.here[plex_path] = self.path("S01E01.mkv", folder=LIBRARY)
        self.plex.shows["77"] = [plex_episode("501", 1, 1, ("1080p", plex_path), watched=False)]
        self.folders.watched = {f"episode:{TMDB}:1:1"}
        (unit,) = await self.units(What("show", TMDB))
        self.assertTrue(unit.watched)


class PlexTests(FilesCase):
    async def test_plexs_files_are_the_ones_this_pc_reaches_in_a_known_folder(self) -> None:
        inside = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        away = "/volume9/Other/Severance/S01E02.mkv"
        unseen = "/volume1/Multimedia/Series/Severance/S01E03.mkv"
        self.where.here[inside] = self.path("S01E01.mkv", folder=LIBRARY)
        self.where.here[away] = "D:\\Other\\S01E02.mkv"  # reached, but no known library folder
        self.plex.shows["77"] = [
            plex_episode("1", 1, 1, ("1080p", inside)),
            plex_episode("2", 1, 2, ("1080p", away)),
            plex_episode("3", 1, 3, ("1080p", unseen)),  # not there from this PC at all
        ]
        units = await self.units(What("show", TMDB))
        self.assertEqual([u.label for u in units], ["S01E01"])
        self.assertEqual(
            units[0].copies,
            (Copy(self.path("S01E01.mkv", folder=LIBRARY), "1080p", LIBRARY, frozenset({"plex"})),),
        )

    async def test_the_same_file_from_both_sources_is_one_copy_with_both_keys(self) -> None:
        plex_path = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        mine = self.path("S01E01.mkv", folder=LIBRARY)
        self.where.here[plex_path] = mine.upper()  # written another way: the same file
        self.folders.files = [episode_file(mine, 1, 1, "1080p")]
        self.plex.shows["77"] = [plex_episode("501", 1, 1, ("1080p", plex_path))]
        (unit,) = await self.units(What("show", TMDB))
        self.assertEqual(len(unit.copies), 1)
        self.assertEqual(unit.keys, {f"episode:{TMDB}:1:1", "plex:501", "501"})

    async def test_each_copy_says_which_shelves_list_it(self) -> None:
        both = self.path("S01E01.mkv", folder=LIBRARY)
        plex_both = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        plex_only = "/volume1/Multimedia/Series/Severance/S01E02.mkv"
        self.where.here[plex_both] = both
        self.where.here[plex_only] = self.path("S01E02.mkv", folder=LIBRARY)
        self.folders.files = [episode_file(both, 1, 1), episode_file(self.path("S01E03.mkv"), 1, 3)]
        self.plex.shows["77"] = [
            plex_episode("1", 1, 1, ("1080p", plex_both)),
            plex_episode("2", 1, 2, ("1080p", plex_only)),
        ]
        units = await self.units(What("show", TMDB))
        self.assertEqual(
            [(u.label, sorted(u.copies[0].sources)) for u in units],
            [("S01E01", ["downloaded", "plex"]), ("S01E02", ["plex"]), ("S01E03", ["downloaded"])],
        )

    async def test_plex_files_this_pc_cannot_reach_are_counted_not_listed(self) -> None:
        reached = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        away = "/volume9/Other/Severance/S01E02.mkv"
        self.where.here[reached] = self.path("S01E01.mkv", folder=LIBRARY)
        self.where.here[away] = "D:\\Other\\S01E02.mkv"  # reached, outside every library folder: left out, not "unreached"
        self.plex.shows["77"] = [
            plex_episode("1", 1, 1, ("1080p", reached)),
            plex_episode("2", 1, 2, ("1080p", away)),
            plex_episode("3", 1, 3, ("1080p", "/nowhere/a.mkv"), ("720p", "/nowhere/b.mkv")),  # no path pair: two files
        ]
        found = await self.files.units_and_unreached(What("show", TMDB), person=1)
        assert found is not None
        units, unreached = found
        self.assertEqual(([u.label for u in units], unreached), (["S01E01"], 2))

    async def test_nothing_in_a_deleted_folder_is_a_copy_of_anything(self) -> None:
        """Beside a library folder, and at the top of a library that is a share root."""
        aside = "\\\\nas\\Multimedia\\Deleted\\Series\\Severance (2022)\\S01E01.mkv"
        self.where.roots["show"] = [DOWNLOADED, LIBRARY, "\\\\nas\\Root"]
        self.folders.files = [
            episode_file(aside, 1, 1),
            episode_file("\\\\nas\\Root\\Deleted\\Severance\\S01E02.mkv", 1, 2),
            episode_file("\\\\nas\\Root\\Severance\\S01E03.mkv", 1, 3),
            episode_file(self.path("S01E04.mkv", folder=LIBRARY), 1, 4),
        ]
        units = await self.units(What("show", TMDB))
        self.assertEqual([u.label for u in units], ["S01E03", "S01E04"])

    async def test_the_downloaded_copy_and_plexs_are_two_copies_of_one_unit(self) -> None:
        plex_path = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        self.where.here[plex_path] = self.path("S01E01.mkv", folder=LIBRARY)
        self.folders.files = [episode_file(self.path("S01E01.mkv"), 1, 1, "4K")]
        self.plex.shows["77"] = [plex_episode("501", 1, 1, ("1080p", plex_path))]
        (unit,) = await self.units(What("episode", TMDB, season=1, episode=1))
        self.assertEqual([c.quality for c in unit.copies], ["4K", "1080p"])

    async def test_a_double_episode_file_plex_lists_twice_is_one_unit(self) -> None:
        plex_path = "/volume1/Multimedia/Series/Severance/S01E03-E04.mkv"
        self.where.here[plex_path] = self.path("S01E03-E04.mkv", folder=LIBRARY)
        self.plex.shows["77"] = [
            plex_episode("3", 1, 3, ("1080p", plex_path)),
            plex_episode("4", 1, 4, ("1080p", plex_path)),
        ]
        units = await self.units(What("season", TMDB, season=1))
        self.assertEqual([u.label for u in units], ["S01E03-E04"])

    async def _double_in_plex_only(self) -> str:
        """S01E03-E04.mkv listed by Plex twice (E03 and E04, the same file), S01E05 beside it; no folder library."""
        plex_path = "/volume1/Multimedia/Series/Severance/S01E03-E04.mkv"
        self.where.here[plex_path] = self.path("S01E03-E04.mkv", folder=LIBRARY)
        other = "/volume1/Multimedia/Series/Severance/S01E05.mkv"
        self.where.here[other] = self.path("S01E05.mkv", folder=LIBRARY)
        self.plex.shows["77"] = [
            plex_episode("3", 1, 3, ("1080p", plex_path)),
            plex_episode("4", 1, 4, ("1080p", plex_path)),
            plex_episode("5", 1, 5, ("1080p", other)),
        ]
        return plex_path

    async def test_a_double_episode_only_plex_lists_is_the_one_unit_whichever_of_its_episodes_is_asked_for(self) -> None:
        await self._double_in_plex_only()
        for number in (3, 4):
            with self.subTest(episode=number):
                (unit,) = await self.units(What("episode", TMDB, season=1, episode=number))
                self.assertEqual((unit.label, unit.episode, unit.episode_end), ("S01E03-E04", 3, 4))
                self.assertEqual(len(unit.copies), 1)

    async def test_the_other_episode_of_the_season_is_not_part_of_the_question(self) -> None:
        await self._double_in_plex_only()
        units = await self.units(What("episode", TMDB, season=1, episode=5))
        self.assertEqual([u.label for u in units], ["S01E05"])
        self.assertEqual(await self.units(What("episode", TMDB, season=1, episode=6)), [])

    async def test_only_the_files_of_the_question_are_looked_for_on_the_share(self) -> None:
        plex_path = await self._double_in_plex_only()
        await self.units(What("episode", TMDB, season=1, episode=4))
        self.assertEqual(set(self.where.asked), {plex_path})  # S01E05 is never looked for
        self.where.asked.clear()
        await self.units(What("episode", TMDB, season=2, episode=1))
        self.assertEqual(self.where.asked, [])  # another season: nothing

    async def test_a_double_episode_of_plex_beside_the_folders_copy_is_still_one_unit(self) -> None:
        plex_path = await self._double_in_plex_only()
        self.folders.files = [episode_file(self.path("S01E03-E04.mkv"), 1, 3, end=4)]
        (unit,) = await self.units(What("episode", TMDB, season=1, episode=4))
        self.assertEqual((unit.label, len(unit.copies)), ("S01E03-E04", 2))
        self.assertIn(plex_path, self.where.asked)

    async def test_the_library_folders_are_asked_after_plexs_files_were_looked_for(self) -> None:
        """A path pair that rests on a name alone names a library folder only once a file was found through it."""
        await self._double_in_plex_only()
        await self.units(What("episode", TMDB, season=1, episode=4))
        events = self.where.events
        self.assertIn("reach", events)
        self.assertGreater(events.index("roots"), max(i for i, e in enumerate(events) if e == "reach"))

    async def test_a_film_in_plex(self) -> None:
        plex_path = "/volume1/Multimedia/Movies/The Matrix (1999)/The Matrix.mkv"
        self.where.here[plex_path] = FILMS_LIBRARY + "\\The Matrix (1999)\\The Matrix.mkv"
        self.where.titles = [PlexTitle(kind="movie", key="3001", title="The Matrix", tmdb_id=603)]
        self.plex.films["3001"] = PlexFiles(
            key="3001", watched=True, copies=(PlexCopy(file=plex_path, quality="4K"),)
        )
        (unit,) = await self.units(What("movie", 603))
        self.assertEqual((unit.watched, unit.keys), (True, {"movie:603", "plex:3001", "3001"}))

    async def test_a_title_plex_does_not_have_asks_plex_nothing(self) -> None:
        self.where.titles = []
        self.plex.trouble = PlexUnreachable("asked anyway")
        self.folders.files = [episode_file(self.path("S01E01.mkv"), 1, 1)]
        self.assertEqual(len(await self.units(What("show", TMDB))), 1)

    async def test_a_share_that_does_not_answer_makes_the_whole_answer_none(self) -> None:
        plex_path = "/volume1/Multimedia/Series/Severance/S01E01.mkv"
        self.where.asleep.add(plex_path)
        self.plex.shows["77"] = [plex_episode("501", 1, 1, ("1080p", plex_path))]
        self.assertIsNone(await self.files.units(What("show", TMDB), person=1))

    async def test_plex_not_answering_is_raised_not_guessed_around(self) -> None:
        self.plex.trouble = PlexUnreachable("down")
        with self.assertRaises(PlexUnreachable):
            await self.files.units(What("show", TMDB), person=1)

    async def test_plex_not_connected_is_only_the_folders(self) -> None:
        self.plex.connected = False
        self.plex.trouble = PlexUnreachable("never asked")
        self.folders.files = [episode_file(self.path("S01E01.mkv"), 1, 1)]
        self.assertEqual(len(await self.units(What("show", TMDB))), 1)

    async def test_a_show_plex_keeps_as_two_titles_counts_both(self) -> None:
        self.where.titles = [
            PlexTitle(kind="show", key="77", title="Severance", tmdb_id=TMDB, tvdb_id=371980),
            PlexTitle(kind="show", key="78", title="Severance (2)", tvdb_id=371980),
        ]
        first, second = ("/v/S01E01.mkv", "/v/S01E02.mkv")
        self.where.here[first] = self.path("S01E01.mkv", folder=LIBRARY)
        self.where.here[second] = self.path("S01E02.mkv", folder=LIBRARY)
        self.plex.shows["77"] = [plex_episode("1", 1, 1, ("1080p", first))]
        self.plex.shows["78"] = [plex_episode("2", 1, 2, ("1080p", second))]
        units = await self.units(What("show", TMDB))
        self.assertEqual([u.label for u in units], ["S01E01", "S01E02"])


if __name__ == "__main__":
    unittest.main()
