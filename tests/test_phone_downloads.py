"""The phone's downloads: a tap (AirGrabber chooses), and holding it to choose by hand. Fake
sources and a fake DownloadService: nothing is searched for real or sent to a torrent program."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any, cast
from unittest import mock

from app.config import AppPaths
from app.indexers.base import BaseIndexer
from app.models import (
    CalendarEntry,
    DownloadEntry,
    DownloadRecord,
    DownloadsOverview,
    DownloadState,
    Episode,
    GivenUp,
    GrabOutcome,
    GrabResult,
    GrabTarget,
    MediaType,
    PairedPhone,
    SearchKind,
    SearchRequest,
    TorrentRelease,
)
from app.services import Services
from app.i18n import t
from app.services.downloads import PROGRAM_IN_TORRENT, GrabError, ProgramInTorrent
from app.services.phone.downloads import HIDDEN_LIMIT, RELEASE_TTL_S, PhoneDownloads
from app.services.phone.find import PhoneFind, search_again
from app.services.phone.server import Reply, Request
from app.services.phone.suggestions import Suggestions
from app.services.quick_download import SEARCH_TIMEOUT, QuickDownloadService
from app.services.remote import RemoteError
from app.services.search import TorrentSearchService
from tests.test_phone_coming_up import DUNE, NOW, SEVERANCE, TODAY, PhoneCase, episode, film, show
from tests.test_search import MIB, fake, release

SENT = GrabResult(outcome=GrabOutcome.SENT, message="Sent to qBittorrent")
EPISODE_BODY = {"kind": "episode", "id": SEVERANCE, "season": 2, "episode": 1}
MOVIE_BODY = {"kind": "movie", "id": DUNE, "season": None, "episode": None}
EPISODE_TARGET = GrabTarget(media_type=MediaType.TV, media_id=SEVERANCE, season=2, episode=1)
MOVIE_TARGET = GrabTarget(media_type=MediaType.MOVIE, media_id=DUNE)
GOOD = "Severance.S02E01.1080p.WEB.x264-GROUP"
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40 + "&tr=https://tracker.example/SECRET-PASSKEY"
LINK = "https://prowlarr.example/download?apikey=SECRET-KEY"


class DownloadsCase(PhoneCase):
    replacer: Any = None  # a DownloadReplacer, for the tests of "Choose another…" replacing a download

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.grabs.grab = mock.AsyncMock(return_value=SENT)
        self.grabs.grabbed_since = mock.AsyncMock(return_value=False)  # nothing made just now
        self.grabs.grabs_of = mock.AsyncMock(return_value=[])  # the history has nothing of the title
        self.suggestions: Any = mock.Mock(spec=Suggestions)  # nothing was suggested
        self.suggestions.film = mock.AsyncMock(return_value=None)
        self.suggestions.season_one = mock.AsyncMock(return_value=None)
        self.find: Any = mock.Mock(spec=PhoneFind)  # nothing was found
        self.find.film = mock.AsyncMock(return_value=None)
        self.find.series = mock.AsyncMock(return_value=search_again())
        self.use_sources(self.good())
        self.addAsyncCleanup(self.stop_searches)
        await self.follow(episode(1, TODAY))

    def page_entries(self) -> tuple[DownloadEntry, ...]:
        """What the Downloads page lists now (`self.status.latest`)."""
        latest = self.status.latest
        return tuple(latest.entries) if latest is not None else ()

    async def stop_searches(self) -> None:
        await self.service.aclose()

    @staticmethod
    def good(title: str = GOOD, **fields: Any) -> TorrentRelease:
        fields.setdefault("size", 1000 * MIB)
        return release(title, **fields)

    def use_sources(self, *results: TorrentRelease) -> None:
        self.use_indexers(fake("one", result=results))

    def use_indexers(
        self,
        *indexers: BaseIndexer,
        timeout: float = SEARCH_TIMEOUT,
        early_grace: float = 0.05,
        more_wait: float = 0.2,
    ) -> None:
        self.search = TorrentSearchService(indexers, self.settings)
        self.quick = QuickDownloadService(self.search, self.grabs, self.settings)
        self.quick.attach_page(cast(Any, self.status))  # as Services does
        self.service = PhoneDownloads(
            self.library,
            self.watchlist,
            self.search,
            self.grabs,
            self.quick,
            self.settings,
            self.profiles,
            self.films,
            self.suggestions,
            find=self.find,
            replacer=self.replacer,
            page=self.page_entries,
            timeout=timeout,
            early_grace=early_grace,
            more_wait=more_wait,
            clock=lambda: self.seconds,
            now=lambda: NOW,  # the fixtures' day: what is out is never today's real date's call
        )

    async def post(
        self, path: str, body: dict[str, Any], phone: PairedPhone | None = None
    ) -> Reply:
        request = Request("POST", path, {}, body, phone or self.phone)
        reply = await self.service.routes()[("POST", path)](request)
        json.dumps(reply.body)  # what the server sends
        return reply


class TapTests(DownloadsCase):
    async def test_a_tap_grabs_the_best_one_for_that_episode(self) -> None:
        reply = await self.post("/v1/download", EPISODE_BODY)
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(reply.body["outcome"], "grabbed")
        self.assertEqual(reply.body["message"], "Severance S02E01 · Sent to qBittorrent")
        self.grabs.grab.assert_awaited_once()
        self.assertEqual(self.grabs.grab.await_args.args[1], EPISODE_TARGET)

    async def test_a_tap_grabs_a_film_on_the_list(self) -> None:
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP"))
        await self.want(film(release_date=date(2021, 10, 22)), digital=date(2021, 10, 22))
        reply = await self.post("/v1/download", MOVIE_BODY)
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertEqual(self.grabs.grab.await_args.args[1], MOVIE_TARGET)

    async def test_tap_returns_already_when_grabbed_before(self) -> None:
        self.grabs.has_grabbed.return_value = True
        reply = await self.post("/v1/download", EPISODE_BODY)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["outcome"], "already")
        self.assertEqual(reply.body["message"], "Severance S02E01 was already downloaded")
        self.grabs.grab.assert_not_awaited()

    async def grabbed_film(self) -> None:
        """Dune was on the list and a phone asked about it; a grab really took it off, and the
        Downloads page has it."""
        await self.want(film(release_date=date(2021, 10, 22)), digital=date(2021, 10, 22))
        self.grabs.has_grabbed.return_value = True
        self.assertEqual((await self.post("/v1/download", MOVIE_BODY)).body["outcome"], "already")
        grab = DownloadRecord(media_type=MediaType.MOVIE, media_id=DUNE, release_title="Dune.2021")
        await self.db.history.add(grab)
        self.downloads_page((grab, DownloadState.DOWNLOADING), title="Dune (2021)")

    async def test_a_tap_goes_ahead_when_the_old_grab_left_the_page(self) -> None:
        """Tulsa King S01 (2026-12-19): the history still has an old grab, the Downloads page no
        longer lists it and it isn't new: the page says missing, so the tap downloads it."""
        self.grabs.has_grabbed.return_value = True
        self.status.latest = DownloadsOverview()
        reply = await self.post("/v1/download", EPISODE_BODY)
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.grabs.grab.assert_awaited_once()

    async def test_a_tap_on_a_film_just_grabbed_says_already_not_gone(self) -> None:
        await self.grabbed_film()
        reply = await self.post("/v1/download", MOVIE_BODY)
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual(reply.body["outcome"], "already")
        self.assertEqual(reply.body["message"], "Dune (2021) is already on the Downloads page")
        self.grabs.grab.assert_not_awaited()

    async def test_a_tap_before_the_downloads_page_has_it_says_already_too(self) -> None:
        await self.grabbed_film()
        self.status.latest = None
        reply = await self.post("/v1/download", MOVIE_BODY)
        self.assertEqual(reply.body["outcome"], "already")

    async def test_a_film_on_the_page_only_is_named_by_its_row(self) -> None:
        grab = DownloadRecord(media_type=MediaType.MOVIE, media_id=DUNE, release_title="Dune.2021")
        self.grabs.has_grabbed.return_value = True
        self.downloads_page((grab, DownloadState.READY), title="Dune (2021)")
        reply = await self.post("/v1/download", MOVIE_BODY)
        self.assertEqual(reply.body["message"], "Dune (2021) is already on the Downloads page")

    async def test_again_works_on_a_film_just_grabbed(self) -> None:
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP"))
        await self.grabbed_film()
        reply = await self.post("/v1/download", {**MOVIE_BODY, "again": True})
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertEqual(self.grabs.grab.await_args.args[1], MOVIE_TARGET)

    async def test_a_film_grabbed_long_ago_and_gone_from_the_page_is_no_longer_there(self) -> None:
        self.grabs.has_grabbed.return_value = True
        reply = await self.post("/v1/download", MOVIE_BODY)
        self.assertEqual(reply.status, 410)

    async def test_again_downloads_it_anyway(self) -> None:
        self.grabs.has_grabbed.return_value = True
        reply = await self.post("/v1/download", {**EPISODE_BODY, "again": True})
        self.assertEqual(reply.body["outcome"], "grabbed")
        self.grabs.grab.assert_awaited_once()

    async def test_nothing_found_has_a_plain_message(self) -> None:
        self.use_sources()
        reply = await self.post("/v1/download", EPISODE_BODY)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["outcome"], "nothing_found")
        self.assertEqual(
            reply.body["message"],
            "No good download found for Severance S02E01. Choose one yourself.",
        )

    async def test_grab_error_returns_its_user_text(self) -> None:
        for error in (GrabError("No torrent program is set up."), RemoteError("Can't reach it.")):
            with self.subTest(type(error).__name__):
                self.grabs.grab.side_effect = error
                reply = await self.post("/v1/download", EPISODE_BODY)
                self.assertEqual(reply.status, 502)
                self.assertEqual(reply.body, {"error": "failed", "message": str(error)})

    async def test_a_tap_goes_on_past_a_torrent_holding_a_program(self) -> None:
        self.use_sources(self.good(GOOD, seeders=900), self.good(GOOD + "2", h=2, seeders=40))
        tried: list[str] = []

        async def grab(chosen: TorrentRelease, target: GrabTarget) -> GrabResult:
            tried.append(chosen.title)
            if len(tried) == 1:
                raise ProgramInTorrent(t(PROGRAM_IN_TORRENT, suffix=".exe"))
            return SENT

        self.grabs.grab.side_effect = grab
        reply = await self.post("/v1/download", EPISODE_BODY)
        self.assertEqual(len(tried), 2)
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)

    async def test_a_tap_where_every_torrent_holds_a_program_starts_nothing(self) -> None:
        # The tap's own answer, as on the PC's button (QuickDownloadService keeps the reason to
        # itself); choosing by hand then tells which one and why.
        self.grabs.grab.side_effect = ProgramInTorrent(t(PROGRAM_IN_TORRENT, suffix=".exe"))
        reply = await self.post("/v1/download", EPISODE_BODY)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["outcome"], "nothing_found")
        self.assertEqual(
            reply.body["message"],
            "No good download found for Severance S02E01. Choose one yourself.",
        )

    async def test_what_isnt_out_yet_is_not_searched_for(self) -> None:
        await self.follow(episode(1, TODAY), episode(2, date(2099, 1, 1), number=2))
        await self.want(film(), digital=date(2099, 1, 1))
        for body, label in (
            ({**EPISODE_BODY, "episode": 2}, "Severance S02E02"),
            (MOVIE_BODY, "Dune"),
        ):
            with self.subTest(label):
                reply = await self.post("/v1/download", {**body, "again": True})
                self.assertEqual(reply.body["outcome"], "nothing_found")
                self.assertEqual(
                    reply.body["message"], f"{label} isn't out yet, so try again once it is."
                )
        self.grabs.grab.assert_not_awaited()

    async def test_what_isnt_on_the_persons_lists_is_no_longer_there(self) -> None:
        other = await self.profiles.add("Sam", self.profiles.current.colour)
        for body, phone in (
            ({**EPISODE_BODY, "episode": 9}, None),  # no such episode
            ({**EPISODE_BODY, "id": 1}, None),  # a show nobody follows
            (EPISODE_BODY, self.phone_of(other.id)),  # someone else's show
            (MOVIE_BODY, None),  # a film that left the list
        ):
            with self.subTest(body=body, phone=phone):
                reply = await self.post("/v1/download", body, phone)
                self.assertEqual(reply.status, 410)
                self.assertEqual(reply.body["error"], "no_longer_there")
        self.grabs.grab.assert_not_awaited()

    async def test_what_cant_be_read_is_a_bad_request(self) -> None:
        for body in (
            {},
            {"kind": "song", "id": 1},
            {"kind": "movie", "id": "1"},
            {"kind": "movie", "id": True},
            {"kind": "episode", "id": SEVERANCE, "season": 2},
            {"kind": "episode", "id": SEVERANCE, "season": "2", "episode": 1},
            {**EPISODE_BODY, "again": "yes"},
            {"kind": "season", "id": 1},
            {"kind": "season", "id": 1, "season": None},
            {"kind": "found_episode", "id": 1, "season": 1},
            {"kind": "found_episode", "id": 1, "season": 1, "episode": "1"},
        ):
            with self.subTest(body):
                reply = await self.post("/v1/download", body)
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.body["error"], "bad_request")

    async def test_a_deleted_person_gets_a_plain_answer_everywhere(self) -> None:
        gone = self.phone_of(12345)
        for path, body in (
            ("/v1/download", EPISODE_BODY),
            ("/v1/releases", EPISODE_BODY),
            ("/v1/grab", {"ref": "abc"}),
        ):
            with self.subTest(path):
                reply = await self.post(path, body, gone)
                self.assertEqual(reply.status, 401)
                self.assertEqual(reply.body["error"], "not_paired")
                self.assertIn("connect the phone again", reply.body["message"])


class FoundTests(DownloadsCase):
    async def test_what_the_search_never_found_is_no_longer_there(self) -> None:
        # The phone's person follows TVMaze show SEVERANCE: a found_episode's id is a TMDB id
        # and never names it.
        for path in ("/v1/download", "/v1/releases"):
            for body in (
                {"kind": "season", "id": SEVERANCE, "season": 2},
                {"kind": "found_episode", "id": SEVERANCE, "season": 2, "episode": 1},
            ):
                with self.subTest(path=path, body=body):
                    reply = await self.post(path, body)
                    self.assertEqual(reply.status, 410)
                    self.assertEqual(reply.body["error"], "no_longer_there")
        self.find.series.assert_awaited_with(SEVERANCE, self.person)
        self.grabs.grab.assert_not_awaited()


class GivenUpTests(DownloadsCase):
    """The Downloads page's "Couldn't find automatically" Choose… (2026-11-30): whoever's list it is on."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        other_show = show(id=777, name="Gold Rush")
        aired = Episode(id=501, show_id=777, season=17, number=1, air_date=date(2026, 11, 1))
        items = (
            GivenUp(label="Gold Rush S17E01", episode=CalendarEntry(show=other_show, episode=aired, is_tracked=True)),
            GivenUp(label="Dune (2021)", movie=film()),
        )

        async def listing() -> tuple[GivenUp, ...]:
            return items

        self.listing = listing
        self.use_sources(self.good("Gold.Rush.S17E01.1080p.WEB.x264-GROUP", h=1))

    def use_indexers(self, *indexers: BaseIndexer, **options: Any) -> None:
        super().use_indexers(*indexers, **options)
        if hasattr(self, "listing"):
            self.service._given_up = self.listing

    async def test_choose_lists_the_titles_releases(self) -> None:
        reply = await self.post("/v1/releases", {"kind": "given_up", "key": "episode:501"})
        self.assertEqual(reply.status, 200, reply.body)
        self.assertEqual([item["title"] for item in reply.body["releases"]],
                         ["Gold.Rush.S17E01.1080p.WEB.x264-GROUP"])
        ref = reply.body["releases"][0]["ref"]
        grabbed = await self.post("/v1/grab", {"kind": "given_up", "key": "episode:501", "ref": ref})
        self.assertEqual(grabbed.status, 200, grabbed.body)
        self.assertEqual(
            self.grabs.grab.await_args.args[1],
            GrabTarget(media_type=MediaType.TV, media_id=777, season=17, episode=1),
        )

    async def test_a_film_and_a_key_thats_gone(self) -> None:
        self.use_sources(self.good("Dune.2021.1080p.BluRay.x264-GROUP", h=2))
        film_reply = await self.post("/v1/releases", {"kind": "given_up", "key": f"movie:{DUNE}"})
        self.assertEqual(film_reply.status, 200, film_reply.body)
        gone = await self.post("/v1/releases", {"kind": "given_up", "key": "episode:999"})
        self.assertEqual((gone.status, gone.body["error"]), (410, "no_longer_there"))
        self.assertEqual((await self.post("/v1/releases", {"kind": "given_up", "key": 5})).status, 400)


class ChoosingTests(DownloadsCase):
    async def choose(self) -> list[dict[str, Any]]:
        reply = await self.post("/v1/releases", EPISODE_BODY)
        self.assertEqual(reply.status, 200, reply.body)
        return cast(list[dict[str, Any]], reply.body["releases"])

    async def test_releases_never_carry_magnet_or_download_url(self) -> None:
        self.use_sources(
            self.good(h=None, download_url=LINK, source="prowlarr", info_url=LINK),
            self.good(GOOD + "2", h=2, magnet_uri=MAGNET),
        )
        reply = await self.post("/v1/releases", EPISODE_BODY)
        self.assertEqual(len(reply.body["releases"]), 2)
        text = json.dumps(reply.body)
        for secret in ("SECRET", "magnet", "btih", "a" * 40):
            self.assertNotIn(secret, text)
        # A site's own search page is the only address (`web_url`): never a release's.
        self.assertNotIn("http", json.dumps([reply.body["releases"], reply.body["hidden"]]))
        for item in reply.body["releases"]:
            self.assertEqual(
                set(item) - {"reason"},  # the ★ one also says why (2026-12-01)
                {
                    "ref", "title", "source", "size_bytes", "seeders", "leechers", "published_at",
                    "recommended",
                    "site", "version", "speed", "tags", "warnings",  # 2026-12-29 (release_facts)
                    "had",  # 2026-12-29 (release_had)
                },
            )

    async def test_they_come_in_pick_best_order_best_first(self) -> None:
        best = self.good(h=1, seeders=5)
        most_seeders_but_720p = self.good("Severance.S02E01.720p.WEB.x264-GROUP", h=2, seeders=900)
        better_seeded = self.good("Severance.S02E01.1080p.BluRay.x264-OTHER", h=3, seeders=50)
        self.use_sources(best, most_seeders_but_720p, better_seeded)
        items = await self.choose()
        self.assertEqual(
            [item["title"] for item in items],
            [better_seeded.title, best.title, most_seeders_but_720p.title],
        )
        self.assertEqual(items[0]["seeders"], 50)
        self.assertEqual(items[0]["size_bytes"], 1000 * MIB)
        self.assertEqual(items[0]["source"], "apibay")

    async def test_what_a_tap_wouldnt_take_is_listed_after_the_rest_but_never_a_fake(self) -> None:
        # "Choose one yourself" must lead somewhere, also when nothing was good enough.
        self.use_sources(
            self.good(h=1, seeders=5),
            self.good("Severance.S02E01-E02.1080p.WEB.x264-PACK", h=3, seeders=99, size=4000 * MIB),
            self.good("Severance.S02E01.1080p.exe", h=2, seeders=500),
        )
        self.assertEqual(
            [item["title"] for item in await self.choose()],
            [GOOD, "Severance.S02E01-E02.1080p.WEB.x264-PACK"],
        )

    async def test_the_windows_star_and_site_chips(self) -> None:
        """2026-11-30 (hello's `title_more`): ★ on what a tap would take; each source's chip."""
        best = self.good(h=1, seeders=50, leechers=7)
        self.use_sources(best, self.good("Severance.S02E01.720p.WEB.x264-GROUP", h=2, seeders=900))
        reply = await self.post("/v1/releases", EPISODE_BODY)
        first, second = reply.body["releases"]
        self.assertEqual((first["recommended"], first["leechers"]), (True, 7))
        self.assertEqual(first["reason"], "1080p, lots of seeders, normal size")  # the window's words
        self.assertFalse(second["recommended"])
        self.assertNotIn("reason", second)
        (site,) = reply.body["sites"]
        self.assertEqual((site["name"], site["state"], site["count"]), ("one", "found", 2))

    async def test_what_the_window_hides_comes_beside_the_rest_and_can_be_grabbed(self) -> None:
        """2026-12-07 (hello's `releases_hidden`): the window's "Show hidden": another title or
        episode by its name, or filtered out by Settings; never a likely fake."""
        other = self.good("Silo.S01E01.1080p.WEB.x264-GROUP", h=2, seeders=90)
        cam = self.good("Severance.S02E01.HDCAM.x264-GROUP", h=3, seeders=400, magnet_uri=MAGNET)
        fake_one = self.good("Silo.S01E01.1080p.exe", h=4, seeders=999)
        self.use_sources(self.good(h=1, seeders=5), other, cam, fake_one)
        reply = await self.post("/v1/releases", EPISODE_BODY)
        self.assertEqual([item["title"] for item in reply.body["releases"]], [GOOD])
        hidden = reply.body["hidden"]
        self.assertEqual([item["title"] for item in hidden], [cam.title, other.title])
        self.assertEqual([item["recommended"] for item in hidden], [False, False])
        self.assertEqual(set(hidden[0]), set(reply.body["releases"][0]) - {"reason"})
        self.assertNotIn("SECRET", json.dumps(reply.body))
        grabbed = await self.post("/v1/grab", {"ref": hidden[1]["ref"]})
        self.assertEqual(grabbed.body["outcome"], "grabbed", grabbed.body)
        self.assertEqual(self.grabs.grab.await_args.args[0].title, other.title)

    async def test_only_hidden_ones_still_say_nothing_was_found(self) -> None:
        self.use_sources(self.good("Silo.S01E01.1080p.WEB.x264-GROUP", h=2))
        reply = await self.post("/v1/releases", EPISODE_BODY)
        self.assertEqual(reply.body["releases"], [])
        self.assertIn("No downloads found", reply.body["message"])
        self.assertEqual(len(reply.body["hidden"]), 1)

    async def test_nothing_hidden_is_an_empty_list(self) -> None:
        self.assertEqual((await self.post("/v1/releases", EPISODE_BODY)).body["hidden"], [])

    async def test_at_most_so_many_hidden_ones_the_best_seeded_first(self) -> None:
        self.use_sources(
            *(
                self.good(f"Silo.S01E01.1080p.WEB.x264-G{number}", h=number, seeders=number)
                for number in range(1, HIDDEN_LIMIT + 4)
            )
        )
        hidden = (await self.post("/v1/releases", EPISODE_BODY)).body["hidden"]
        self.assertEqual(len(hidden), HIDDEN_LIMIT)
        self.assertEqual(hidden[0]["seeders"], HIDDEN_LIMIT + 3)

    async def sites_with(self, url: str | None, peer: str = "192.168.1.20") -> str | None:
        source = fake("one", result=[self.good()])
        source.web_search_url = lambda query: url  # type: ignore[method-assign]
        self.use_indexers(source)
        request = Request("POST", "/v1/releases", {}, EPISODE_BODY, self.phone, peer_address=peer)
        reply = await self.service.routes()[("POST", "/v1/releases")](request)
        assert isinstance(reply, Reply)
        (site,) = reply.body["sites"]
        return cast("str | None", site["web_url"])

    async def test_each_site_says_where_its_own_search_page_is(self) -> None:
        url = "https://thepiratebay.example/search.php?q=Severance+S02E01"
        self.assertEqual(await self.sites_with(url), url)
        self.assertEqual(await self.sites_with("http://192.168.1.5:9696/search"),
                         "http://192.168.1.5:9696/search")
        self.assertIsNone(await self.sites_with(None))

    async def test_a_search_page_that_could_hold_a_secret_isnt_given(self) -> None:
        await self.settings.update(prowlarr_api_key="0123456789abcdef")
        for url in (
            "http://user:password@192.168.1.5:9696/search",
            "http://user@192.168.1.5:9696/search",
            "http://192.168.1.5:9696/search?apikey=abc",
            "http://192.168.1.5:9696/search?passkey=abc&q=x",
            "http://192.168.1.5:9696/0123456789ABCDEF/search",
            "http://192.168.1.5:9696/search#token",
            "magnet:?xt=urn:btih:aaaa",
            "file:///C:/secret",
            "http://",
            "http://[broken",
        ):
            with self.subTest(url=url):
                self.assertIsNone(await self.sites_with(url))

    async def test_this_pcs_own_address_only_helps_a_program_on_this_pc(self) -> None:
        for url in ("http://localhost:9696/search", "http://127.0.0.1:9696/search"):
            with self.subTest(url=url):
                self.assertIsNone(await self.sites_with(url, peer="192.168.1.20"))
                self.assertEqual(await self.sites_with(url, peer="127.0.0.1"), url)

    async def test_nothing_found_says_so(self) -> None:
        self.use_sources()
        reply = await self.post("/v1/releases", EPISODE_BODY)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["releases"], [])
        self.assertEqual(
            reply.body["message"],
            "No downloads found for Severance S02E01, so try again later.",
        )

    async def test_it_collects_until_the_time_limit_and_answers_with_what_arrived(self) -> None:
        arrived = self.good(h=1)
        self.use_indexers(
            fake("quick", result=[arrived]), fake("slow", gate=asyncio.Event()), timeout=0.05
        )
        items = await self.choose()
        self.assertEqual([item["title"] for item in items], [GOOD])

    async def test_an_early_answer_does_not_wait_for_a_slow_source(self) -> None:
        # LimeTorrents answers a search ~20 s after the others: the list must not wait for it.
        gate = asyncio.Event()
        slow_hit = self.good("Severance.S02E01.1080p.BluRay.x264-SLOW", h=2)
        self.use_indexers(
            fake("quick", result=[self.good(h=1)]),
            fake("slow", result=[slow_hit], gate=gate),
        )
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        self.assertEqual([item["title"] for item in reply.body["releases"]], [GOOD])
        self.assertIs(reply.body["searching"], True)
        search_id = reply.body["search_id"]
        self.assertIsInstance(search_id, str)
        states = {site["name"]: site["state"] for site in reply.body["sites"]}
        self.assertEqual(states, {"quick": "found", "slow": "searching"})
        # The rest is asked for with the id: the same search, not a new one.
        gate.set()
        more = await self.post("/v1/releases", {**EPISODE_BODY, "search_id": search_id})
        self.assertIs(more.body["searching"], False)
        self.assertNotIn("search_id", more.body)
        self.assertEqual({item["title"] for item in more.body["releases"]}, {GOOD, slow_hit.title})
        self.assertEqual({site["state"] for site in more.body["sites"]}, {"found"})
        self.assertEqual(len(self.search._indexers[0].requests), 1)
        self.assertEqual(self.service._running, {})  # nothing is kept for a finished search

    async def test_a_ref_from_the_early_answer_still_grabs(self) -> None:
        gate = asyncio.Event()
        self.use_indexers(
            fake("quick", result=[self.good(h=1)]), fake("slow", gate=gate)
        )
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        grab = await self.post("/v1/grab", {"ref": reply.body["releases"][0]["ref"]})
        self.assertEqual(grab.body["outcome"], "grabbed")

    async def test_an_early_search_that_finishes_in_time_is_a_whole_answer(self) -> None:
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        self.assertIs(reply.body["searching"], False)
        self.assertNotIn("search_id", reply.body)
        self.assertEqual(len(reply.body["releases"]), 1)

    async def test_without_early_the_answer_is_the_old_one(self) -> None:
        reply = await self.post("/v1/releases", EPISODE_BODY)
        self.assertNotIn("searching", reply.body)
        self.assertNotIn("search_id", reply.body)

    async def test_early_waits_on_while_nothing_has_been_found(self) -> None:
        # An empty list "still searching" says nothing: it waits as the old answer does.
        self.use_indexers(
            fake("quick"), fake("slow", gate=asyncio.Event()), timeout=0.1, early_grace=0.01
        )
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        self.assertEqual(reply.body["releases"], [])
        self.assertIs(reply.body["searching"], False)
        self.assertIn("No downloads found", reply.body["message"])

    async def test_asking_for_the_rest_waits_a_while_and_then_says_it_is_still_going(self) -> None:
        self.use_indexers(
            fake("quick", result=[self.good(h=1)]), fake("slow", gate=asyncio.Event())
        )
        first = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        again = await self.post(
            "/v1/releases", {**EPISODE_BODY, "search_id": first.body["search_id"]}
        )
        self.assertIs(again.body["searching"], True)
        self.assertEqual(again.body["search_id"], first.body["search_id"])
        self.assertEqual(len(again.body["releases"]), 1)

    async def test_a_search_id_is_good_for_its_phone_and_its_title_only(self) -> None:
        self.use_indexers(
            fake("quick", result=[self.good(h=1)]), fake("slow", gate=asyncio.Event())
        )
        first = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        mine = first.body["search_id"]
        other_phone = PairedPhone(
            id="dev2", name="Other", token_hash="h", profile_id=self.phone.profile_id,
            paired_at=NOW,
        )
        elsewhere = await self.post(
            "/v1/releases", {**EPISODE_BODY, "search_id": mine}, phone=other_phone
        )
        self.assertNotEqual(elsewhere.body["search_id"], mine)  # a search of its own
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "search_id": "nope"})
        self.assertEqual(reply.status, 200)
        self.assertNotEqual(reply.body.get("search_id"), mine)

    async def test_early_and_search_id_must_be_what_they_say(self) -> None:
        for body in ({"early": "yes"}, {"search_id": 7}, {"early": 1}):
            reply = await self.post("/v1/releases", {**EPISODE_BODY, **body})
            self.assertEqual(reply.status, 400, body)

    async def test_what_isnt_out_yet_has_nothing_to_choose(self) -> None:
        await self.follow(episode(1, TODAY), episode(2, date(2099, 1, 1), number=2))
        reply = await self.post("/v1/releases", {**EPISODE_BODY, "episode": 2})
        self.assertEqual(reply.body["releases"], [])
        self.assertEqual(reply.body["hidden"], [])
        self.assertIn("isn't out yet", reply.body["message"])

    async def test_what_isnt_on_the_list_is_no_longer_there(self) -> None:
        reply = await self.post("/v1/releases", MOVIE_BODY)
        self.assertEqual(reply.status, 410)
        self.assertEqual(reply.body["error"], "no_longer_there")

    async def test_grab_takes_exactly_the_one_chosen_for_its_title(self) -> None:
        self.use_sources(self.good(h=1, seeders=5), self.good(GOOD + "-B", h=2, seeders=50))
        items = await self.choose()
        chosen = next(item for item in items if item["title"] == GOOD)
        reply = await self.post("/v1/grab", {"ref": chosen["ref"]})
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["outcome"], "grabbed")
        self.assertEqual(reply.body["message"], "Severance S02E01 · Sent to qBittorrent")
        grabbed, target = self.grabs.grab.await_args.args
        self.assertEqual(grabbed.title, GOOD)
        self.assertEqual(target, EPISODE_TARGET)
        self.grabs.picked.assert_called_once_with(EPISODE_TARGET)  # a chosen release: by hand

    async def test_refs_are_short_random_and_different(self) -> None:
        self.use_sources(self.good(h=1), self.good(GOOD + "-B", h=2))
        refs = [item["ref"] for item in await self.choose()]
        self.assertEqual(len(set(refs)), 2)
        self.assertTrue(all(8 <= len(ref) <= 16 for ref in refs))
        self.assertNotIn(GOOD, refs)

    async def test_unknown_ref_returns_no_longer_there(self) -> None:
        reply = await self.post("/v1/grab", {"ref": "nope"})
        self.assertEqual(reply.status, 410)
        self.assertEqual(reply.body["error"], "no_longer_there")
        self.assertEqual(
            reply.body["message"],
            "That download isn't available any more, so look for downloads again.",
        )
        self.grabs.grab.assert_not_awaited()

    async def test_a_ref_that_isnt_text_is_a_bad_request(self) -> None:
        for body in ({}, {"ref": 1}):
            reply = await self.post("/v1/grab", body)
            self.assertEqual(reply.status, 400)

    async def test_a_ref_lasts_ten_minutes(self) -> None:
        self.assertEqual(RELEASE_TTL_S, 600.0)
        ref = (await self.choose())[0]["ref"]
        self.seconds += RELEASE_TTL_S + 1
        reply = await self.post("/v1/grab", {"ref": ref})
        self.assertEqual(reply.body["error"], "no_longer_there")
        self.grabs.grab.assert_not_awaited()

    async def test_expired_releases_are_let_go_of(self) -> None:
        first = (await self.choose())[0]["ref"]
        self.assertEqual(list(self.service._kept), [first])
        self.seconds += RELEASE_TTL_S + 1
        second = (await self.choose())[0]["ref"]
        self.assertEqual(list(self.service._kept), [second])

    async def test_a_double_tap_grabs_once(self) -> None:
        ref = (await self.choose())[0]["ref"]
        first, second = await asyncio.gather(
            self.post("/v1/grab", {"ref": ref}), self.post("/v1/grab", {"ref": ref})
        )
        self.assertEqual(first.body["outcome"], "grabbed")
        self.assertEqual(second.body["error"], "no_longer_there")
        self.grabs.grab.assert_awaited_once()

    async def test_a_failed_grab_says_why_and_can_be_tried_again(self) -> None:
        ref = (await self.choose())[0]["ref"]
        self.grabs.grab.side_effect = GrabError("The folder is full.")
        reply = await self.post("/v1/grab", {"ref": ref})
        self.assertEqual(reply.status, 502)
        self.assertEqual(reply.body, {"error": "failed", "message": "The folder is full."})
        self.grabs.grab.side_effect = None
        again = await self.post("/v1/grab", {"ref": ref})
        self.assertEqual(again.body["outcome"], "grabbed")

    async def test_a_chosen_torrent_holding_a_program_says_so(self) -> None:
        ref = (await self.choose())[0]["ref"]
        message = t(PROGRAM_IN_TORRENT, suffix=".exe")
        self.grabs.grab.side_effect = ProgramInTorrent(message)
        reply = await self.post("/v1/grab", {"ref": ref})
        self.assertEqual(reply.status, 502)
        self.assertEqual(reply.body, {"error": "failed", "message": message})
        self.assertIn(".exe", reply.body["message"])

    async def test_the_log_never_holds_a_release_or_its_link(self) -> None:
        self.use_sources(self.good(h=None, download_url=LINK))
        with self.assertLogs("app.services.phone.downloads", "DEBUG") as logs:
            ref = (await self.choose())[0]["ref"]
            await self.post("/v1/grab", {"ref": ref})
        text = "\n".join(logs.output)
        self.assertNotIn("SECRET", text)
        self.assertNotIn(GOOD, text)
        self.assertIn("Severance S02E01", text)


class ReleaseFactsTests(DownloadsCase):
    """2026-12-29 (hello's `release_facts`): each release says its site, version, speed, tags and
    warnings, only from its name; today's fields stay what they were."""

    ITALIAN = "Severance.S02E01.1080p.WEB.ITA.x264-ITAGRP"
    DOLBY = "Severance.S02E01.2160p.WEB-DL.DV.HDR10.DDP5.1.Atmos.H265-GROUP"

    async def test_a_listed_release_carries_its_facts(self) -> None:
        self.use_sources(
            self.good(self.DOLBY, h=1, seeders=40, source="prowlarr:LimeTorrents"),
            self.good(self.ITALIAN, h=2, seeders=3, source="apibay"),
        )
        reply = await self.post("/v1/releases", EPISODE_BODY)
        by_title = {item["title"]: item for item in reply.body["releases"]}
        dolby, italian = by_title[self.DOLBY], by_title[self.ITALIAN]
        self.assertEqual(
            {key: dolby[key] for key in ("site", "version", "speed", "tags", "warnings")},
            {
                "site": "LimeTorrents",
                "version": "4K",
                "speed": "fast",
                "tags": ["dolby_vision", "hdr", "atmos", "x265"],
                "warnings": [],
            },
        )
        self.assertEqual(
            {key: italian[key] for key in ("site", "version", "speed", "tags", "warnings")},
            {
                "site": "The Pirate Bay",
                "version": "1080p",
                "speed": "slower",
                "tags": [],
                "warnings": [{"kind": "other_audio", "language": "Italian"}],
            },
        )

    async def test_todays_fields_keep_their_values(self) -> None:
        self.use_sources(self.good(h=1, seeders=50, leechers=7, source="prowlarr:LimeTorrents"))
        (item,) = (await self.post("/v1/releases", EPISODE_BODY)).body["releases"]
        self.assertEqual(item["source"], "prowlarr:LimeTorrents")  # `site` is beside it, not instead
        self.assertEqual((item["recommended"], item["leechers"]), (True, 7))
        self.assertEqual(item["reason"], "1080p, lots of seeders")
        self.assertNotIn("quality", item)

    async def test_a_hidden_release_carries_them_too(self) -> None:
        cam = self.good("Severance.S02E01.HDCAM.HC.x264-GROUP", h=3, seeders=400)
        self.use_sources(self.good(h=1), cam)
        reply = await self.post("/v1/releases", EPISODE_BODY)
        (hidden,) = reply.body["hidden"]
        self.assertEqual(hidden["title"], cam.title)
        self.assertEqual(
            hidden["warnings"], [{"kind": "burned_subtitles"}, {"kind": "cinema_copy"}]
        )
        self.assertEqual(hidden["site"], "The Pirate Bay")

    async def test_an_early_answer_and_the_rest_of_the_search_carry_them_alike(self) -> None:
        gate = asyncio.Event()
        slow = self.good(self.ITALIAN, h=2, source="prowlarr:LimeTorrents")
        self.use_indexers(fake("quick", result=[self.good(h=1)]), fake("slow", result=[slow], gate=gate))
        early = await self.post("/v1/releases", {**EPISODE_BODY, "early": True})
        (first,) = early.body["releases"]
        self.assertEqual((first["site"], first["version"], first["warnings"]), ("The Pirate Bay", "1080p", []))
        gate.set()
        more = await self.post(
            "/v1/releases", {**EPISODE_BODY, "search_id": early.body["search_id"]}
        )
        by_title = {item["title"]: item for item in more.body["releases"]}
        self.assertEqual(set(by_title[GOOD]), set(first))
        self.assertEqual(by_title[GOOD]["site"], "The Pirate Bay")
        self.assertEqual(by_title[slow.title]["site"], "LimeTorrents")
        self.assertEqual(
            by_title[slow.title]["warnings"], [{"kind": "other_audio", "language": "Italian"}]
        )

    async def test_things_to_avoid_are_recommended_last_and_say_why(self) -> None:
        # Owner, 2026-12-29: DUAL, MULTi, HC and a dub sink below clean releases whatever their quality.
        hc = "Severance.S02E01.HC.2160p.WEB-DL.H265-DUDU"
        multi = "Severance.S02E01.MULTi.VF2.1080p.WEB.H264-GRP"
        dual = "Severance.S02E01.1080p.WEB-DL.DUAL.H264-GRP"
        clean = "Severance.S02E01.480p.WEB.h264-GRP"
        self.use_sources(
            self.good(hc, h=1, seeders=2045), self.good(multi, h=2, seeders=300),
            self.good(dual, h=3, seeders=200), self.good(clean, h=4, seeders=30),
        )
        reply = await self.post("/v1/releases", EPISODE_BODY)
        by_title = {item["title"]: item for item in reply.body["releases"]}
        self.assertEqual(
            [item["title"] for item in reply.body["releases"] if item.get("recommended")], [clean]
        )
        self.assertEqual(by_title[clean]["warnings"], [])
        self.assertEqual(by_title[hc]["warnings"], [{"kind": "burned_subtitles"}])
        self.assertEqual(by_title[multi]["warnings"], [{"kind": "other_audio", "language": "French"}])
        self.assertEqual(by_title[dual]["warnings"], [{"kind": "several_languages"}])
        self.assertFalse(by_title[hc]["recommended"])

    async def test_when_only_avoided_releases_exist_the_best_is_still_recommended(self) -> None:
        hc = "Severance.S02E01.HC.1080p.WEB-DL.H264-DUDU"
        hindi = "Severance.S02E01.1080p.WEB-DL.Hindi.Dubbed.H264-GRP"
        self.use_sources(self.good(hindi, h=1, seeders=900), self.good(hc, h=2, seeders=20))
        reply = await self.post("/v1/releases", EPISODE_BODY)
        (chosen,) = [item for item in reply.body["releases"] if item.get("recommended")]
        self.assertEqual(chosen["title"], hc)
        self.assertEqual(chosen["warnings"], [{"kind": "burned_subtitles"}])  # the reason's words aren't all

    async def test_a_site_chip_names_the_site_as_its_releases_do(self) -> None:
        reply = await self.post("/v1/releases", EPISODE_BODY)
        (site,) = reply.body["sites"]
        self.assertEqual(site["site"], "one")  # a source we do not know keeps its own name


class RequestShapeTests(DownloadsCase):
    async def test_it_searches_for_the_right_title(self) -> None:
        requests: list[SearchRequest] = []
        real = self.search.search

        def spy(request: SearchRequest) -> Any:
            requests.append(request)
            return real(request)

        with mock.patch.object(self.search, "search", side_effect=spy):
            await self.post("/v1/releases", EPISODE_BODY)
        self.assertEqual(requests[0].kind, SearchKind.EPISODE)
        self.assertEqual((requests[0].season, requests[0].episode), (2, 1))
        self.assertEqual(requests[0].title, "Severance")

    async def test_a_film_searches_with_its_imdb_id_from_the_list(self) -> None:
        self.use_sources()
        await self.want(film(), digital=date(2021, 10, 22))
        await self.db.watchlist.set_release_dates(
            DUNE, imdb_id="tt1160419", digital=date(2021, 10, 22), theatrical=None, when=NOW
        )
        requests: list[SearchRequest] = []
        real = self.search.search

        def spy(request: SearchRequest) -> Any:
            requests.append(request)
            return real(request)

        with mock.patch.object(self.search, "search", side_effect=spy):
            await self.post("/v1/releases", MOVIE_BODY)
        self.assertEqual(requests[0].kind, SearchKind.MOVIE)
        self.assertEqual(requests[0].imdb_id, "tt1160419")


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_phone_connection_offers_these_routes(self) -> None:
        asyncio.get_running_loop().slow_callback_duration = 1.0  # httpx loads its CA bundle
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            services = await Services.create(AppPaths(Path(folder)))
            try:
                routes = services.phone._routes_factory()
                free = services.phone._library_free_routes()
            finally:
                await services.aclose()
        self.assertLessEqual(  # without a library too (2026-12-11)
            {
                ("GET", "/v1/coming-up"),
                ("POST", "/v1/download"),
                ("POST", "/v1/releases"),
                ("POST", "/v1/grab"),
                ("GET", "/v1/find"),
                ("GET", "/v1/find/series/{id}"),
                ("POST", "/v1/shows/{id}/fix-match"),
            },
            set(free),
        )
        self.assertLessEqual(
            {
                ("GET", "/v1/suggestions"),
                ("GET", "/v1/shortlist"),
                ("PUT", "/v1/shortlist/{key}"),
                ("DELETE", "/v1/shortlist/{key}"),
                ("DELETE", "/v1/shortlist"),
            },
            set(routes),
        )
        self.assertIn(("POST", "/v1/follow"), free)  # the first start follows without a library
