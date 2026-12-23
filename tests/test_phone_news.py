"""`GET /v1/news` (app/services/phone/news.py): the band's wire shape, the person it answers for, and that
no link or picture leaves that isn't plain https on the five sites / TMDB."""

from __future__ import annotations

import unittest
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from app.models import PairedPhone, Show
from app.models.news import NewsBandItem
from app.services.news import Band
from app.services.notices import PAGE_EVENTS, Notices
from app.services.phone.news import PhoneNews
from app.services.phone.server import Request
from tests.test_news import NOW, TODAY, NewsTestCase, entry_for, make_movie, make_show, watch
from tests.test_news import item as feed_item


def phone(profile_id: int = 1) -> PairedPhone:
    return PairedPhone(id="dev1", name="Tablet", token_hash="h", profile_id=profile_id, paired_at=NOW, manager=False)


class FakeSpotlight:
    async def title_backdrop(self, *, show: Show | None = None, movie: Any = None, size: str) -> str | None:
        if movie is not None:
            return f"https://image.tmdb.org/t/p/{size}/film{movie.id}.jpg"
        return f"https://image.tmdb.org/t/p/{size}/show{show.id}.jpg" if show is not None else None


class RouteTests(NewsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.gone: set[int] = set()
        profiles = SimpleNamespace(get=lambda pid: None if pid in self.gone else object())

        async def tmdb_id_of(show: Show) -> int | None:
            return show.id * 10

        self.route = PhoneNews(
            self.service, FakeSpotlight(), profiles, tmdb_id_of  # type: ignore[arg-type]
        ).routes()[("GET", "/v1/news")]

    async def ask(self, profile_id: int = 1) -> Any:
        return await self.route(Request("GET", "/v1/news", {}, {}, phone(profile_id)))

    async def test_the_wire_shape(self) -> None:
        show, other = make_show(10, "Stranger Things"), make_show(20, "Slow Horses")
        self.shows.follows = {1: [show, other]}
        self.shows.calendar_entries = {1: [entry_for(show, 8, day=TODAY)]}
        from tests.test_news import make_episode

        self.shows.season_episodes = {10: [make_episode(10, n, day=TODAY) for n in range(1, 9)]}
        self.films.lists = {1: [watch(make_movie(501, "Dune Messiah"), theatrical=TODAY)]}
        self.feed = [feed_item("Slow Horses Season 6 Trailer", "https://deadline.com/b/?utm=1#x")]
        await self.service.refresh()
        reply = await self.ask()
        self.assertEqual(reply.status, 200)
        body = reply.body
        self.assertEqual(set(body), {"fallback", "updated", "items"})
        self.assertFalse(body["fallback"])
        kinds = [(i["kind"], i["tag"]["code"]) for i in body["items"]]
        self.assertEqual(kinds, [("season", "finale"), ("film", "cinema"), ("news", "news")])
        finale, film, news = body["items"]
        self.assertEqual(film["media"], "movie")
        self.assertEqual((film["tmdb_id"], film["show_id"]), (501, None))
        self.assertEqual(film["backdrop_url"], "https://image.tmdb.org/t/p/w1280/film501.jpg")
        self.assertEqual(finale["tag"]["season"], 1)
        self.assertEqual((finale["code"], finale["show_id"], finale["tmdb_id"]), ("S01E08", 10, 100))
        self.assertTrue(finale["airs_at"].startswith(TODAY.isoformat()))
        self.assertEqual(news["url"], "https://deadline.com/b/")  # no query or fragment
        self.assertEqual((news["source"], news["headline"]), ("Deadline", "Slow Horses Season 6 Trailer"))
        self.assertIsNone(news["code"])
        for entry in body["items"]:
            self.assertEqual(
                set(entry),
                {
                    "id", "kind", "tag", "title", "media", "tmdb_id", "show_id", "headline", "source", "url",
                    "published", "code", "episode_name", "air_day", "airs_at", "backdrop_url",
                },
            )

    async def test_nothing_new_gives_the_next_episodes(self) -> None:
        show = make_show(10, "Stranger Things")
        self.shows.follows = {1: [show]}
        self.shows.calendar_entries = {1: [entry_for(show, 2, day=TODAY + timedelta(days=2))]}
        body = (await self.ask()).body
        self.assertTrue(body["fallback"])
        self.assertEqual([(i["kind"], i["tag"]["code"], i["code"]) for i in body["items"]], [("next", "coming", "S01E02")])
        self.assertEqual(body["items"][0]["air_day"], (TODAY + timedelta(days=2)).isoformat())

    async def test_a_link_that_is_not_one_of_the_five_sites_never_leaves(self) -> None:
        band = Band(
            (
                NewsBandItem(
                    id="news:x", kind="news", code="news", title="Slow Horses", media="series",
                    headline="h", source="Deadline", url="https://evil.example.com/a/", published=NOW,
                ),
            ),
            fallback=False,
            updated=None,
        )
        body = await PhoneNews(self.service, FakeSpotlight(), SimpleNamespace(), None).body(band)  # type: ignore[arg-type]
        self.assertIsNone(body["items"][0]["url"])

    async def test_a_removed_person_gets_the_usual_answer(self) -> None:
        self.gone = {1}
        self.assertEqual((await self.ask()).status, 401)

    async def test_the_log_gives_counts_and_kinds_only(self) -> None:
        self.shows.follows = {1: [make_show(20, "Slow Horses")]}
        self.feed = [feed_item("Slow Horses Season 6 Trailer", "https://deadline.com/b/")]
        await self.service.refresh()
        with self.assertLogs("app.services.phone.news", "INFO") as logs:
            await self.ask()
        text = " ".join(logs.output)
        self.assertIn("1 items (news)", text)
        for secret in ("Slow", "deadline", "Trailer"):
            self.assertNotIn(secret, text)

    def test_the_notice_is_a_page_event(self) -> None:
        self.assertIn("news_changed", PAGE_EVENTS)
        notices = Notices()
        notices.post_news_changed()
        self.assertEqual([n.kind for n in notices.of_kind("news_changed")], ["news_changed"])


if __name__ == "__main__":
    unittest.main()
