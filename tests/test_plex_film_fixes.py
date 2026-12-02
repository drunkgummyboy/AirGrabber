"""Plex films Plex got wrong, as the Library page shows them (app/services/plex_film_fixes.py; owner's findings
2026-12-02) and PlexLibraryService's Fix match: a fake Discovery and fake Plex; nothing reaches TMDB or Plex."""

from __future__ import annotations

import asyncio
import unittest
from datetime import date
from typing import Any, cast
from unittest import mock

from app.models import Movie
from app.models.plex import PlexTitle
from app.services.plex import poster_url
from app.services.plex_film_fixes import FilmFixes, looks_like_release, needs_look
from app.services.plex_library import PlexLibraryService
from app.services.tmdb import TMDBError, TMDBNotFound

RECKONING = PlexTitle(
    kind="movie", key="77575", title="The.Social.Reckoning.2026.2160P.AMZN.WEB-DL.DV.HDR10+[Ben The Men]",
    year=2026, thumb="/library/metadata/77575/thumb/1", tmdb_id=1281331, imdb_id="tt37510326",
)
NARNIA = PlexTitle(
    kind="movie", key="77384", title="The Chronicles of Narnia the Voyage of the Dawn T Trailerreader",
    year=2010, thumb="/library/metadata/77384/thumb/1",
)
BUREAU = PlexTitle(kind="movie", key="67324", title="The Adjustment Bureau 2011", thumb="/library/metadata/67324/thumb/1")
TENET = PlexTitle(kind="movie", key="73943", title="Tenet", year=2020)
DUNE = PlexTitle(kind="movie", key="3001", title="Dune: Part Two", year=2024, tmdb_id=693134, thumb="/t/1")


def movie(id: int, title: str, year: int | None, poster: str | None = "/p.jpg") -> Movie:
    return Movie(
        id=id, title=title, release_date=date(year, 1, 1) if year else None, poster_path=poster
    )


class FakeDiscovery:
    def __init__(self) -> None:
        self.has_tmdb_key = True
        self.films = {1281331: movie(1281331, "The Social Reckoning", 2026, "/reckoning.jpg")}
        self.searches: list[str] = []
        self.found: dict[str, list[Movie]] = {
            "The Chronicles Of Narnia The Voyage Of The Dawn": [
                movie(411, "The Lion, the Witch and the Wardrobe", 2005, "/lion.jpg"),
                movie(10140, "The Voyage of the Dawn Treader", 2010, "/dawn.jpg"),
            ],
            "The Adjustment Bureau": [movie(38050, "The Adjustment Bureau", 2011, "/bureau.jpg")],
            "Tenet": [movie(577922, "Tenet", 2020, "/tenet.jpg")],
        }
        self.search_error: Exception | None = None
        self.gate: asyncio.Event | None = None

    async def movie(self, movie_id: int) -> Movie:
        if movie_id not in self.films:
            raise TMDBNotFound("TMDB /movie/{id}: not found (HTTP 404)")
        return self.films[movie_id]

    async def search_movies(self, query: str, *, limit: int = 12) -> list[Movie]:
        self.searches.append(query)
        if self.gate is not None:
            await self.gate.wait()
        if self.search_error is not None:
            raise self.search_error
        return next((films for name, films in self.found.items() if name.casefold() == query.casefold()), [])


def read_name(name: str) -> tuple[str, int | None]:
    """The parser's answers for these names (MediaForge's own is tested in tests/forge)."""
    return {
        RECKONING.title: ("The Social Reckoning", 2026),
        NARNIA.title: ("The Chronicles Of Narnia The Voyage Of The Dawn T Trailerreader", None),
        BUREAU.title: ("The Adjustment Bureau", 2011),
    }.get(name, (name, None))


class LooksTests(unittest.TestCase):
    def test_a_release_name_or_not(self) -> None:
        for title in (RECKONING.title, "Pan.2015.1080p.BluRay.H264.AAC-RARBG", "Some Film 2160p",
                      "District.9.2009.1080p.BluRay"):
            self.assertTrue(looks_like_release(title), title)
        for title in ("R.I.P.D.", "S.W.A.T.: Firefight", "Dune: Part Two", "Mr. & Mrs. Smith", "Tenet"):
            self.assertFalse(looks_like_release(title), title)

    def test_which_films_get_a_look(self) -> None:
        self.assertTrue(needs_look(RECKONING) and needs_look(NARNIA) and needs_look(TENET))
        self.assertFalse(needs_look(DUNE))
        self.assertFalse(needs_look(PlexTitle(kind="show", key="1", title="A.Show.S01.1080p")))

    def test_the_poster_shown(self) -> None:
        shown = DUNE.model_copy(update={"poster_path": "/abc.jpg"})
        self.assertEqual(poster_url(shown), "https://image.tmdb.org/t/p/w342/abc.jpg")
        self.assertEqual(poster_url(DUNE), "plex:/t/1")
        odd = DUNE.model_copy(update={"poster_path": "https://elsewhere.example/x.jpg"})
        self.assertEqual(poster_url(odd), "plex:/t/1")


class FilmFixesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.discovery = FakeDiscovery()
        self.fixes = FilmFixes(cast(Any, self.discovery), read_name=read_name)

    async def shown(self, *films: PlexTitle) -> dict[str, PlexTitle]:
        return {film.key: film for film in await self.fixes.shown(films)}

    async def test_a_matched_release_name_gets_tmdbs_title_and_poster(self) -> None:
        shown = (await self.shown(RECKONING))[RECKONING.key]
        self.assertEqual((shown.title, shown.year, shown.poster_path), ("The Social Reckoning", 2026, "/reckoning.jpg"))
        self.assertFalse(shown.needs_fix)
        self.assertIsNone(shown.guess_tmdb_id)
        self.assertEqual((shown.key, shown.tmdb_id, shown.thumb), (RECKONING.key, RECKONING.tmdb_id, RECKONING.thumb))
        self.assertEqual(self.discovery.searches, [])

    async def test_an_unmatched_film_gets_its_name_read_and_a_poster_searched(self) -> None:
        shown = await self.shown(NARNIA, BUREAU, TENET, DUNE)
        narnia = shown[NARNIA.key]
        # Nothing for the whole name; two words fewer finds it, the film of its year first.
        self.assertEqual(narnia.poster_path, "/dawn.jpg")
        self.assertEqual(narnia.year, 2010)
        self.assertTrue(narnia.needs_fix)
        self.assertEqual((narnia.guess_tmdb_id, narnia.tmdb_id), (10140, None))  # a guess, never Plex's id
        self.assertEqual((shown[BUREAU.key].title, shown[BUREAU.key].year), ("The Adjustment Bureau", 2011))
        self.assertEqual(shown[BUREAU.key].poster_path, "/bureau.jpg")
        self.assertEqual((shown[TENET.key].title, shown[TENET.key].poster_path), ("Tenet", "/tenet.jpg"))
        self.assertIs(shown[DUNE.key], DUNE)  # Plex got it right: as it is
        self.assertEqual(list(shown), [NARNIA.key, BUREAU.key, TENET.key, DUNE.key])  # in their order

    async def test_kept_for_the_run_and_looked_at_again_after_a_new_name(self) -> None:
        await self.shown(BUREAU)
        await self.shown(BUREAU)
        self.assertEqual(self.discovery.searches, ["The Adjustment Bureau"])
        renamed = BUREAU.model_copy(update={"title": "The Adjustment Bureau"})
        await self.shown(renamed)
        self.assertEqual(len(self.discovery.searches), 2)

    async def test_without_a_tmdb_key_only_the_name_is_read(self) -> None:
        self.discovery.has_tmdb_key = False
        shown = await self.shown(BUREAU, RECKONING)
        self.assertEqual((shown[BUREAU.key].title, shown[BUREAU.key].poster_path), ("The Adjustment Bureau", None))
        self.assertIsNone(shown[BUREAU.key].guess_tmdb_id)
        self.assertTrue(shown[BUREAU.key].needs_fix)
        self.assertEqual(shown[RECKONING.key].title, "The Social Reckoning")
        self.assertEqual(self.discovery.searches, [])

    async def test_tmdb_out_of_reach_is_tried_again_at_the_next_read(self) -> None:
        self.discovery.search_error = TMDBError("down")
        first = (await self.shown(BUREAU))[BUREAU.key]
        self.assertEqual(first.title, BUREAU.title)  # as Plex has it, Fix match offered
        self.assertTrue(first.needs_fix)
        self.discovery.search_error = None
        again = (await self.shown(BUREAU))[BUREAU.key]
        self.assertEqual(again.poster_path, "/bureau.jpg")

    async def test_a_tmdb_id_tmdb_deleted_is_read_from_the_name(self) -> None:
        gone = RECKONING.model_copy(update={"tmdb_id": 1})
        shown = (await self.shown(gone))[gone.key]
        self.assertEqual((shown.title, shown.poster_path), ("The Social Reckoning", None))

    async def test_late_looks_land_for_the_next_read_and_say_so_once(self) -> None:
        self.discovery.gate = asyncio.Event()
        fixes = FilmFixes(cast(Any, self.discovery), read_name=read_name, wait_s=0.01)
        told: list[None] = []
        fixes.on_ready(lambda: told.append(None))
        first = await fixes.shown((BUREAU, TENET))
        self.assertEqual([film.title for film in first], [BUREAU.title, "Tenet"])
        self.discovery.gate.set()
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertEqual(told, [None])
        second = await fixes.shown((BUREAU, TENET))
        self.assertEqual([film.poster_path for film in second], ["/bureau.jpg", "/tenet.jpg"])
        self.assertEqual(told, [None])

    async def test_the_log_never_names_a_film(self) -> None:
        self.discovery.gate = asyncio.Event()
        fixes = FilmFixes(cast(Any, self.discovery), read_name=read_name, wait_s=0.01)
        with self.assertLogs("app", "INFO") as logs:
            await fixes.shown((BUREAU, NARNIA))
        self.discovery.gate.set()
        text = "\n".join(logs.output)
        for secret in ("Adjustment", "Narnia", BUREAU.key, NARNIA.key):
            self.assertNotIn(secret, text)


class LibraryFixMatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.discovery = FakeDiscovery()
        self.discovery.films[10140] = movie(10140, "The Voyage of the Dawn Treader", 2010)
        self.plex: Any = mock.Mock()
        self.plex.connected = True
        self.plex.titles = mock.AsyncMock(return_value=[RECKONING, NARNIA, DUNE])
        self.plex.checked_at = mock.AsyncMock(return_value=None)
        self.plex.fix_match = mock.AsyncMock(return_value=True)
        self.plex.check = mock.AsyncMock()
        library = mock.Mock()
        library.tracked_ids = mock.AsyncMock(return_value=frozenset())
        library.gaps = mock.AsyncMock(return_value=[])
        library.cached_shows = mock.AsyncMock(return_value={})
        self.service = PlexLibraryService(
            cast(Any, self.plex), library,
            fixes=FilmFixes(cast(Any, self.discovery), read_name=read_name), check_after_s=0,
        )
        self.told: list[None] = []
        self.service.on_page_change(lambda: self.told.append(None))

    async def test_plexs_films_are_shown_fixed_and_plexs_rows_stay(self) -> None:
        films = (await self.service.contents(profile_id=1, shelf="plex")).films
        self.assertEqual([film.title for film in films],
                         ["The Social Reckoning", NARNIA.title,
                          "Dune: Part Two"])
        self.assertEqual(self.plex.titles.return_value[0], RECKONING)

    async def test_fix_match_then_plex_is_checked_again_and_the_page_told(self) -> None:
        self.assertTrue(await self.service.fix_match(NARNIA, 10140))
        self.plex.fix_match.assert_awaited_once_with(
            NARNIA.key, 10140, name="The Voyage of the Dawn Treader", year=2010
        )
        for _ in range(5):
            await asyncio.sleep(0)
        self.plex.check.assert_awaited_once_with(again=True)
        self.assertEqual(self.told, [None])

    async def test_nothing_matched_checks_nothing(self) -> None:
        self.plex.fix_match.return_value = False
        self.assertFalse(await self.service.fix_match(NARNIA, 10140))
        await asyncio.sleep(0)
        self.plex.check.assert_not_awaited()

    async def test_tmdbs_unknown_film_is_raised(self) -> None:
        with self.assertRaises(TMDBNotFound):
            await self.service.fix_match(NARNIA, 999)
        self.plex.fix_match.assert_not_awaited()

    async def test_a_folder_title_or_a_show_is_never_matched(self) -> None:
        folder = PlexTitle(kind="movie", key="folder:movie:949", title="Heat")
        show = PlexTitle(kind="show", key="10", title="Severance")
        self.assertFalse(await self.service.fix_match(folder, 949))
        self.assertFalse(await self.service.fix_match(show, 95396))
        self.plex.fix_match.assert_not_awaited()
