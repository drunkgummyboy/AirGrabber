"""The news band's feeds (app/services/news_feeds.py): the safe reader, the five sites only, no redirect off
them, the size cap, and logs that name no headline, link or feed address."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from pathlib import Path

import httpx

from app.services import news_feeds
from app.services.news_feeds import FEEDS, Feed, parse_feed, safe_link

FIXTURES = Path(__file__).parent / "fixtures" / "news"
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)


def read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class ParseTests(unittest.TestCase):
    def test_rss_items_with_plain_text_and_clean_links(self) -> None:
        items = parse_feed(read("rss_deadline.xml"), "Deadline", NOW)
        first = items[0]
        self.assertEqual(first.headline, "‘Severance’ Season 3 Starts Filming Next Week")
        self.assertEqual(first.summary, "The Apple TV+ series returns to the cameras. Read more")
        self.assertEqual(first.url, "https://deadline.com/2026/12/severance-season-3-filming-0001/")
        self.assertEqual(first.published, datetime(2026, 12, 18, 14, 50, 6, tzinfo=UTC))
        self.assertEqual(first.source, "Deadline")

    def test_only_https_on_the_five_sites(self) -> None:
        links = [item.url for item in parse_feed(read("rss_deadline.xml"), "Deadline", NOW)]
        self.assertFalse(any("evil.example.com" in link or link.startswith("http:") for link in links))
        self.assertEqual(len(links), 4)  # the wrong host and the plain-http item are left out

    def test_an_item_without_a_date_is_dated_when_read(self) -> None:
        items = parse_feed(read("rss_deadline.xml"), "Deadline", NOW)
        self.assertEqual(items[-1].published, NOW)

    def test_atom_takes_the_alternate_link_and_both_date_kinds(self) -> None:
        items = parse_feed(read("atom_variety.xml"), "Variety", NOW)
        self.assertEqual(items[0].url, "https://variety.com/2026/tv/news/you-final-season-date-0007/")
        self.assertEqual(items[0].headline, '"You" Final Season Gets A Release Date')
        self.assertEqual(items[0].summary, "The Netflix series sets its last season.")
        self.assertEqual(items[1].published, datetime(2026, 12, 17, 19, 0, tzinfo=UTC))

    def test_a_document_with_a_doctype_or_entities_is_refused_whole(self) -> None:
        self.assertEqual(parse_feed(read("evil_entity.xml"), "Deadline", NOW), [])

    def test_a_doctype_hidden_by_another_encoding_is_refused(self) -> None:
        bomb = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
        self.assertEqual(parse_feed(bomb.encode("utf-16"), "Deadline", NOW), [])
        self.assertEqual(parse_feed(bomb.encode("utf-16-le"), "Deadline", NOW), [])
        latin = b'<?xml version="1.0" encoding="ISO-8859-1"?><rss><channel><item><title>x</title></item></channel></rss>'
        self.assertEqual(parse_feed(latin, "Deadline", NOW), [])
        self.assertEqual(parse_feed(b"<rss>\x00</rss>", "Deadline", NOW), [])

    def test_a_utf8_feed_with_a_byte_order_mark_or_declaration_is_read(self) -> None:
        feed = (
            '<?xml version="1.0" encoding="UTF-8"?><rss><channel><item><title>Caf\u00e9 news</title>'
            "<link>https://deadline.com/2026/12/x/</link></item></channel></rss>"
        )
        items = parse_feed(b"\xef\xbb\xbf" + feed.encode("utf-8"), "Deadline", NOW)
        self.assertEqual([item.headline for item in items], ["Caf\u00e9 news"])

    def test_many_open_angle_brackets_are_cut_quickly(self) -> None:
        import time

        started = time.perf_counter()
        text = news_feeds.plain("<" * 200_000 + "a", 300)
        self.assertLess(time.perf_counter() - started, 1.0)
        self.assertLessEqual(len(text), 300)

    def test_what_is_not_xml_or_not_a_feed_gives_nothing(self) -> None:
        self.assertEqual(parse_feed(b"<html><body>Please sign in</body></html>", "Deadline", NOW), [])
        self.assertEqual(parse_feed(b"not xml at all", "Deadline", NOW), [])
        self.assertEqual(parse_feed(b"", "Deadline", NOW), [])

    def test_markup_spelled_with_entities_comes_out_as_plain_text(self) -> None:
        feed = (
            b'<rss><channel><item><title>A &amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt; B</title>'
            b"<link>https://deadline.com/a/</link>"
            b"<description>&amp;amp;lt;b&amp;amp;gt;bold&amp;amp;lt;/b&amp;amp;gt; &lt; 5 &gt;</description>"
            b"</item></channel></rss>"
        )
        item = parse_feed(feed, "Deadline", NOW)[0]
        for text in (item.headline, item.summary):
            self.assertNotIn("<", text)
            self.assertNotIn(">", text)
        self.assertEqual(item.headline, "A alert(1) B")

    def test_one_id_per_article(self) -> None:
        a, b = parse_feed(read("rss_deadline.xml"), "Deadline", NOW)[:2]
        self.assertNotEqual(a.id, b.id)
        self.assertEqual(a.id, parse_feed(read("rss_deadline.xml"), "Deadline", NOW)[0].id)

    def test_links(self) -> None:
        self.assertEqual(safe_link("https://www.tvline.com/a/b/?x=1#y"), "https://www.tvline.com/a/b/")
        self.assertEqual(safe_link("https://tvline.com/a/"), "https://tvline.com/a/")
        for bad in (
            None,
            "",
            "http://deadline.com/a/",
            "https://deadline.com.evil.example/a/",
            "https://user:pw@deadline.com/a/",
            "https://deadline.com:8443/a/",
            "https://notdeadline.com/a/",
            "javascript:alert(1)",
        ):
            self.assertIsNone(safe_link(bad), bad)


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def client(self, handler: httpx.MockTransport) -> httpx.AsyncClient:
        # As the app's: a client that follows redirects by itself (the reader must not let it).
        return httpx.AsyncClient(transport=handler, follow_redirects=True)

    async def test_a_feed_is_read(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=read("rss_deadline.xml"))

        async with self.client(httpx.MockTransport(handler)) as http:
            data = await news_feeds.fetch(http, Feed("Deadline", "https://deadline.com/feed/"))
        self.assertEqual(data, read("rss_deadline.xml"))
        self.assertEqual(len(seen), 1)

    async def test_a_redirect_on_the_same_sites_is_followed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "tvline.com":
                return httpx.Response(301, headers={"location": "https://www.tvline.com/feed/"})
            return httpx.Response(200, content=b"<rss/>")

        async with self.client(httpx.MockTransport(handler)) as http:
            data = await news_feeds.fetch(http, Feed("TVLine", "https://tvline.com/feed/"))
        self.assertEqual(data, b"<rss/>")

    async def test_a_redirect_off_the_sites_is_never_asked(self) -> None:
        hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.host)
            return httpx.Response(302, headers={"location": "https://evil.example.com/feed/"})

        async with self.client(httpx.MockTransport(handler)) as http:
            data = await news_feeds.fetch(http, Feed("Deadline", "https://deadline.com/feed/"))
        self.assertIsNone(data)
        self.assertEqual(hosts, ["deadline.com"])

    async def test_a_redirect_to_plain_http_is_never_asked(self) -> None:
        hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.scheme)
            return httpx.Response(302, headers={"location": "http://deadline.com/feed/"})

        async with self.client(httpx.MockTransport(handler)) as http:
            self.assertIsNone(await news_feeds.fetch(http, Feed("Deadline", "https://deadline.com/feed/")))
        self.assertEqual(hosts, ["https"])

    async def test_endless_redirects_stop(self) -> None:
        count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal count
            count += 1
            return httpx.Response(302, headers={"location": "https://deadline.com/feed/"})

        async with self.client(httpx.MockTransport(handler)) as http:
            self.assertIsNone(await news_feeds.fetch(http, Feed("Deadline", "https://deadline.com/feed/")))
        self.assertEqual(count, news_feeds.MAX_REDIRECTS + 1)

    async def test_too_big_or_not_ok_gives_nothing(self) -> None:
        big = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * (news_feeds.MAX_BYTES + 1)))
        async with self.client(big) as http:
            self.assertIsNone(await news_feeds.fetch(http, FEEDS[0]))
        down = httpx.MockTransport(lambda r: httpx.Response(503))
        async with self.client(down) as http:
            self.assertIsNone(await news_feeds.fetch(http, FEEDS[0]))

    async def test_a_dead_connection_gives_nothing(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no")

        async with self.client(httpx.MockTransport(handler)) as http:
            self.assertIsNone(await news_feeds.fetch(http, FEEDS[0]))

    async def test_a_feed_that_fails_leaves_the_others_and_the_log_names_nothing(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "variety.com":
                return httpx.Response(500)
            return httpx.Response(200, content=read("rss_deadline.xml"))

        async with self.client(httpx.MockTransport(handler)) as http:
            with self.assertLogs("app.services.news_feeds", "INFO") as logs:
                items = await news_feeds.read_all(http, NOW)
        self.assertEqual(len(items), 4 * 4)  # four feeds answered, four usable items each
        text = " ".join(logs.output)
        self.assertIn("1 of 5 feeds", text)
        for secret in ("Severance", "deadline.com", "variety.com", "http"):
            self.assertNotIn(secret, text)

    def test_the_five_sites(self) -> None:
        self.assertEqual(
            [feed.name for feed in FEEDS],
            ["Deadline", "Variety", "TVLine", "The Hollywood Reporter", "Collider"],
        )
        for feed in FEEDS:
            self.assertIsNotNone(safe_link(feed.url))


if __name__ == "__main__":
    unittest.main()
