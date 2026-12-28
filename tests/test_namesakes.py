"""Another show or film with a longer name ("Ghosts" / "Ghosts of Beirut"): the exact name ranks
first, a release with extra words is taken by itself only when it is known to be the same show
(app/services/search.py's `has_exact_name`, `is_same_show`, `names_the_title`; picking.py)."""

from __future__ import annotations

import asyncio
import contextlib
import unittest
from typing import Any
from unittest import mock

from app.models import (
    GrabTarget,
    MediaType,
    QuickDownloadResult,
    SearchKind,
    SearchRequest,
    SearchUpdate,
    Settings,
    TorrentRelease,
)
from app.services.picking import pick_best, rank_releases, recommend
from app.services.quick_download import QuickDownloadService
from app.services.search import (
    KnownNames,
    TorrentSearchService,
    has_exact_name,
    is_relevant,
    is_same_show,
    names_the_title,
)
from tests import test_quick_download as quick_tests
from tests import test_search as search_tests

DEFAULTS = Settings()
_counter = iter(range(1, 1_000_000))


def rel(title: str, *, seeders: int = 10, **fields: Any) -> TorrentRelease:
    return TorrentRelease(
        title=title,
        source="apibay",
        seeders=seeders,
        size_bytes=2 * 1024**3,
        info_hash=f"{next(_counter):040x}",
        **fields,
    )


def episode(title: str, year: int | None = None) -> SearchRequest:
    return SearchRequest(kind=SearchKind.EPISODE, title=title, year=year, season=1, episode=2)


def season(title: str, year: int | None = None) -> SearchRequest:
    return SearchRequest(kind=SearchKind.SEASON, title=title, year=year, season=1)


def film(title: str, year: int | None) -> SearchRequest:
    return SearchRequest(kind=SearchKind.MOVIE, title=title, year=year)


class ExactName(unittest.TestCase):
    def check(self, request: SearchRequest, title: str, expected: bool) -> None:
        release = rel(title)
        self.assertTrue(is_relevant(release, request), f"{title} should still be listed")
        self.assertEqual(has_exact_name(release, request), expected, title)

    def test_extra_words_in_the_series_part_are_not_exact(self) -> None:
        self.check(episode("Ghosts"), "Ghosts.of.Beirut.S01E02.1080p.WEB.h264-GRP", False)
        self.check(episode("The Office"), "The.Office.Australia.S01E02.1080p.WEB-GRP", False)

    def test_the_show_name_alone_is_exact(self) -> None:
        self.check(episode("Ghosts"), "Ghosts.S01E02.1080p.WEB.h264-GRP", True)
        self.check(episode("The Office"), "The.Office.S01E02.720p.HDTV.x264-GRP", True)
        self.check(episode("The Office"), "Office S01E02 720p", True)  # "the" never counts

    def test_a_year_of_its_own_is_part_of_the_name_another_year_is_not(self) -> None:
        self.check(episode("Ghosts", 2021), "Ghosts.2021.S01E02.1080p-GRP", True)
        self.check(episode("Ghosts", 2021), "Ghosts.2022.S01E02.1080p-GRP", True)  # years drift
        self.check(episode("Ghosts", 2021), "Ghosts.2019.S01E02.1080p-GRP", False)
        self.check(episode("Ghosts"), "Ghosts.2019.S01E02.1080p-GRP", True)  # no year asked

    def test_a_pack_named_with_a_year_range_that_starts_with_the_shows_year_is_exact(self) -> None:
        pack = season("Ghosts", 2023)
        self.check(pack, "Ghosts 2023-2025 [S01-S02] 1080p WEB-DL", True)
        self.check(pack, "Ghosts.2023-2025.S01-S02.1080p.WEB-DL-GRP", True)
        self.check(pack, "Ghosts.2024-2026.S01-S02.1080p.WEB-DL-GRP", True)  # years drift by one
        # A range that doesn't start with the show's year, or that runs backwards, stays another name.
        self.check(pack, "Ghosts.2019-2025.S01-S02.1080p-GRP", False)
        self.check(pack, "Ghosts.2023.2019.S01-S02.1080p-GRP", False)
        self.check(pack, "Ghosts.2023-2090.S01-S02.1080p-GRP", False)  # no range of a lifetime
        self.check(season("Ghosts"), "Ghosts.2019-2025.S01-S02.1080p-GRP", True)  # no year asked

    def test_a_shorter_or_abbreviated_name_of_the_same_show_is_exact(self) -> None:
        self.check(
            episode("Law & Order: Special Victims Unit"), "Law.and.Order.SVU.S01E02.1080p", True
        )
        self.check(
            episode("Marvel's Daredevil: Born Again"), "Daredevil.Born.Again.S01E02.1080p", True
        )
        self.check(episode("Spider-Man"), "Spiderman.S01E02.1080p", True)
        self.check(episode("Marvel's Agents of S.H.I.E.L.D."), "Agents.of.SHIELD.S01E02", True)

    def test_the_older_show_with_a_part_of_the_name_is_not_exact(self) -> None:
        self.check(episode("Law & Order: Special Victims Unit"), "Law.and.Order.S01E02.1080p", False)

    def test_two_languages_in_one_release_are_exact(self) -> None:
        self.check(episode("Ghosts"), "Ghosts / Призраки / S01E02 1080p WEB-DL", True)
        self.check(episode("Ghosts"), "Призраки / Ghosts S01E02 1080p", True)
        self.check(episode("Ghosts"), "Ghosts | Призраки S01E02 1080p", True)
        self.check(episode("Ghosts"), "[GRP] Ghosts S01E02 1080p", True)
        self.check(episode("Ghosts"), "Ghosts Призраки S01E02 1080p", True)  # one name, two scripts

    def test_a_film_with_more_words_before_the_year_is_not_exact(self) -> None:
        self.check(film("Heat", 1995), "Heat.Wave.1995.1080p.BluRay.x264-GRP", False)
        self.check(film("Heat", 1995), "Heat.1995.1080p.BluRay.x264-GRP", True)
        self.check(film("Dune: Part Two", 2024), "Dune.Part.Two.2024.1080p.WEB-GRP", True)
        self.check(film("Heat", 1995), "[YTS.MX] Heat (1995) 1080p", True)

    def test_a_film_without_a_known_year_stops_at_the_quality_tags(self) -> None:
        self.check(film("Heat", None), "Heat.1080p.BluRay.x264-GRP", True)
        self.check(film("Heat", None), "Heat.Wave.1080p.BluRay.x264-GRP", False)
        self.check(film("Heat", None), "Heat.1995.1080p.BluRay.x264-GRP", True)

    def test_a_number_title_keeps_its_own_rule(self) -> None:
        self.check(episode("24"), "24.S01E02.1080p", True)


class SameShow(unittest.TestCase):
    def proved(self, request: SearchRequest, title: str, known: KnownNames) -> bool:
        return is_same_show(rel(title), request, known)

    def test_nothing_known_proves_nothing(self) -> None:
        self.assertFalse(
            self.proved(episode("Ghosts"), "Ghosts.of.Beirut.S01E02", KnownNames.of((), ()))
        )

    def test_a_name_the_lookups_know_is_the_same_show(self) -> None:
        known = KnownNames.of(["Kurt Wallander", "Wallander"], [])
        self.assertTrue(self.proved(episode("Wallander"), "Kurt.Wallander.S01E01", known))
        self.assertFalse(self.proved(episode("Wallander"), "Wallander.Sweden.S01E01", known))

    def test_a_country_tag_of_the_show_is_the_same_show(self) -> None:
        known = KnownNames.of([], ["US"])
        self.assertTrue(self.proved(episode("The Office"), "The.Office.US.S01E02", known))
        self.assertTrue(self.proved(episode("The Office"), "The.Office.USA.S01E02", known))
        self.assertFalse(self.proved(episode("The Office"), "The.Office.UK.S01E02", known))
        self.assertFalse(self.proved(episode("The Office"), "The.Office.Australia.S01E02", known))

    def test_a_country_tag_beside_other_extra_words_proves_nothing(self) -> None:
        known = KnownNames.of([], ["US"])
        self.assertFalse(self.proved(episode("Ghosts"), "Ghosts.of.Beirut.US.S01E02", known))

    def test_the_united_kingdom_is_uk_or_gb(self) -> None:
        known = KnownNames.of([], ["GB"])
        self.assertTrue(self.proved(episode("The Office"), "The.Office.UK.S01E02", known))

    def test_a_film_with_another_known_title(self) -> None:
        known = KnownNames.of(["Harry Potter and the Philosopher's Stone"], [])
        request = film("Harry Potter and the Sorcerer's Stone", 2001)
        self.assertTrue(
            self.proved(request, "Harry.Potter.and.the.Philosophers.Stone.2001.1080p", known)
        )
        self.assertFalse(self.proved(film("Heat", 1995), "Heat.Wave.1995.1080p", known))


class Picking(unittest.TestCase):
    def test_the_exact_name_ranks_before_a_better_namesake(self) -> None:
        request = episode("Ghosts")
        namesake = rel("Ghosts.of.Beirut.S01E02.1080p.WEB.h264-GRP", seeders=900)
        exact = rel("Ghosts.S01E02.1080p.WEB.h264-GRP", seeders=3)
        self.assertEqual(rank_releases([namesake, exact], request, DEFAULTS), [exact])
        self.assertEqual(pick_best([namesake, exact], request, DEFAULTS), exact)

    def test_only_a_namesake_there_picks_nothing(self) -> None:
        request = episode("The Office")
        namesake = rel("The.Office.Australia.S01E02.1080p.WEB-GRP", seeders=50)
        self.assertIsNone(pick_best([namesake], request, DEFAULTS))
        self.assertIsNone(recommend([namesake], request, DEFAULTS))
        self.assertEqual(rank_releases([namesake], request, DEFAULTS), [])

    def test_a_proved_release_ranks_like_an_exact_one(self) -> None:
        request = episode("The Office")
        proved = rel("The.Office.US.S01E02.1080p.WEB-GRP", seeders=500, same_show=True)
        exact = rel("The.Office.S01E02.1080p.WEB-GRP", seeders=5)
        # Both are the show: what decides is what always does (here the seeders), not the name.
        self.assertEqual(rank_releases([exact, proved], request, DEFAULTS), [proved, exact])
        self.assertEqual(pick_best([proved], request, DEFAULTS), proved)

    def test_names_the_title_is_exact_or_proved(self) -> None:
        request = episode("The Office")
        self.assertTrue(names_the_title(rel("The.Office.S01E02.1080p"), request))
        self.assertFalse(names_the_title(rel("The.Office.Australia.S01E02.1080p"), request))
        self.assertTrue(
            names_the_title(rel("The.Office.Australia.S01E02.1080p", same_show=True), request)
        )

    def test_a_film_namesake_is_not_picked(self) -> None:
        request = film("Heat", 1995)
        self.assertIsNone(pick_best([rel("Heat.Wave.1995.1080p.BluRay.x264-GRP")], request, DEFAULTS))
        exact = rel("Heat.1995.1080p.BluRay.x264-GRP", seeders=1)
        self.assertEqual(
            pick_best([rel("Heat.Wave.1995.1080p.BluRay.x264-GRP", seeders=99), exact], request, DEFAULTS),
            exact,
        )


class Lookup:
    """What `ShowNames` is to the search service: answers with fixed names, or never."""

    def __init__(
        self, known: KnownNames | None = None, *, hang: bool = False, after: float = 0.0
    ) -> None:
        self.after = after
        self.known_names = known or KnownNames()
        self.hang = hang
        self.asked = 0

    async def known(self, request: SearchRequest) -> KnownNames:
        self.asked += 1
        if self.hang:
            await asyncio.Event().wait()
        await asyncio.sleep(self.after)
        return self.known_names


async def last_update(service: TorrentSearchService, request: SearchRequest) -> SearchUpdate:
    update = None
    async with contextlib.aclosing(service.search(request)) as updates:
        async for update in updates:
            pass
    assert update is not None
    return update


class SearchService(unittest.IsolatedAsyncioTestCase):
    REQUEST = SearchRequest(
        kind=SearchKind.EPISODE, title="The Office", season=1, episode=2, tmdb_id=2316
    )

    def indexer(self, *titles: str) -> object:
        return search_tests.fake(
            "a", result=[search_tests.release(t, h=n + 1) for n, t in enumerate(titles)]
        )

    async def test_the_names_prove_a_release_and_another_show_lists_last(self) -> None:
        lookup = Lookup(KnownNames.of([], ["US"]))
        service = TorrentSearchService(
            [self.indexer("The.Office.US.S01E02.1080p-GRP", "The.Office.S01E02.720p-GRP",
                          "The.Office.Australia.S01E02.1080p-GRP")],  # type: ignore[list-item]
            search_tests.settings_service(),
            names=lookup,
        )
        update = await last_update(service, self.REQUEST)
        self.assertEqual(
            [(r.title, r.same_show) for r in update.releases],
            [
                ("The.Office.US.S01E02.1080p-GRP", True),
                ("The.Office.S01E02.720p-GRP", False),
                ("The.Office.Australia.S01E02.1080p-GRP", False),
            ],
        )
        self.assertEqual(lookup.asked, 1)

    async def test_names_found_while_a_site_still_searches_are_told_at_once(self) -> None:
        slow = asyncio.Event()
        lookup = Lookup(KnownNames.of([], ["US"]), after=0.01)
        service = TorrentSearchService(
            [
                self.indexer("The.Office.US.S01E02.1080p-GRP"),  # type: ignore[list-item]
                search_tests.fake("b", gate=slow),
            ],
            search_tests.settings_service(),
            names=lookup,
        )
        async with asyncio.timeout(5), contextlib.aclosing(service.search(self.REQUEST)) as updates:
            async for update in updates:
                if any(release.same_show for release in update.releases):
                    break
        self.assertFalse(update.done)  # the slow site never had to answer

    async def test_nothing_is_asked_when_every_release_is_exact(self) -> None:
        lookup = Lookup()
        service = TorrentSearchService(
            [self.indexer("The.Office.S01E02.720p-GRP")],  # type: ignore[list-item]
            search_tests.settings_service(),
            names=lookup,
        )
        await last_update(service, self.REQUEST)
        self.assertEqual(lookup.asked, 0)

    async def test_a_lookup_that_never_answers_holds_the_last_update_only_briefly(self) -> None:
        lookup = Lookup(hang=True)
        service = TorrentSearchService(
            [self.indexer("The.Office.US.S01E02.1080p-GRP")],  # type: ignore[list-item]
            search_tests.settings_service(),
            names=lookup,
        )
        with mock.patch("app.services.search.NAMES_WAIT_S", 0.05):
            update = await asyncio.wait_for(last_update(service, self.REQUEST), timeout=5)
        self.assertTrue(update.done)
        self.assertFalse(update.releases[0].same_show)
        await asyncio.sleep(0)
        self.assertEqual([t for t in asyncio.all_tasks() if t.get_name() == "show names"], [])

    async def test_a_lookup_that_fails_knows_nothing(self) -> None:
        class Broken:
            async def known(self, request: SearchRequest) -> KnownNames:
                raise RuntimeError("down")

        service = TorrentSearchService(
            [self.indexer("The.Office.US.S01E02.1080p-GRP")],  # type: ignore[list-item]
            search_tests.settings_service(),
            names=Broken(),
        )
        update = await last_update(service, self.REQUEST)
        self.assertFalse(update.releases[0].same_show)

    async def test_without_a_lookup_nothing_changes(self) -> None:
        service = TorrentSearchService(
            [self.indexer("The.Office.US.S01E02.1080p-GRP")],  # type: ignore[list-item]
            search_tests.settings_service(),
        )
        update = await last_update(service, self.REQUEST)
        self.assertEqual(len(update.releases), 1)


class OneClick(unittest.IsolatedAsyncioTestCase):
    REQUEST = SearchRequest(
        kind=SearchKind.EPISODE, title="Ghosts", season=1, episode=2, queries=("Ghosts S01E02",)
    )
    TARGET = GrabTarget(media_type=MediaType.TV, media_id=7, season=1, episode=2)

    def make(self, *titles: str) -> tuple[QuickDownloadService, mock.Mock]:
        grabber = quick_tests.downloads()
        prefs = search_tests.settings_service()
        search = TorrentSearchService(
            [
                search_tests.fake(
                    "a", result=[search_tests.release(t, h=n + 1) for n, t in enumerate(titles)]
                )
            ],
            prefs,
            names=Lookup(),
        )
        return QuickDownloadService(search, grabber, prefs, timeout=2.0, grace=0.01), grabber

    async def test_a_namesake_is_not_downloaded_and_leaves_no_history_row(self) -> None:
        service, grabber = self.make("Ghosts.of.Beirut.S01E02.1080p.WEB.h264-GRP")
        result = await service.download(self.REQUEST, self.TARGET)
        self.assertEqual(result, QuickDownloadResult(found=False))
        grabber.grab.assert_not_awaited()  # a grab is what writes the history row

    async def test_the_right_one_is_fetched_when_it_turns_up_later(self) -> None:
        only_namesake, grabber = self.make("Ghosts.of.Beirut.S01E02.1080p.WEB.h264-GRP")
        self.assertFalse((await only_namesake.download(self.REQUEST, self.TARGET)).found)
        both, grabber = self.make(
            "Ghosts.of.Beirut.S01E02.1080p.WEB.h264-GRP", "Ghosts.S01E02.1080p.WEB.h264-GRP"
        )
        result = await both.download(self.REQUEST, self.TARGET)
        self.assertTrue(result.found)
        self.assertEqual(result.release_title, "Ghosts.S01E02.1080p.WEB.h264-GRP")

    async def test_a_proved_one_is_fetched_while_a_slow_site_still_searches(self) -> None:
        grabber, prefs = quick_tests.downloads(), search_tests.settings_service()
        title = "Harry.Potter.and.the.Philosophers.Stone.S01E02.1080p.WEB.H264-GRP"
        search = TorrentSearchService(
            [
                search_tests.fake("a", result=[search_tests.release(title, h=1)]),
                search_tests.fake("b", gate=asyncio.Event()),
            ],
            prefs,
            names=Lookup(
                KnownNames.of(["Harry Potter and the Philosopher's Stone"], []), after=0.01
            ),
        )
        service = QuickDownloadService(search, grabber, prefs, timeout=1.0, grace=0.01)
        request = SearchRequest(
            kind=SearchKind.EPISODE,
            title="Harry Potter",
            season=1,
            episode=2,
            tvmaze_id=1,
            queries=("Harry Potter S01E02",),
        )
        result = await service.download(request, self.TARGET)
        self.assertEqual(result.release_title, title)


if __name__ == "__main__":
    unittest.main()
