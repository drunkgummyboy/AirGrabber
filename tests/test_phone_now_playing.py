"""What plays on a TV (app/services/phone/now_playing.py): the notes, their ends and the notices, with a fake
clock and a fake notice poster; no TV, no network."""

from __future__ import annotations

import json
import logging
import unittest
from datetime import UTC, datetime, timedelta

from app.models import PairedPhone
from app.services.phone.now_playing import GRACE_S, MAX_NOTES, TTL_S, NowPlaying
from app.services.phone.server import Reply, Request

NOW = datetime(2026, 12, 6, 20, 0, tzinfo=UTC)
FILM = "movie:603"
TV = "a1b2c3d4-0000-1111-2222-333344445555"
SECRET_NAME = "Living room TV"
SECRET_TITLE = "The Matrix Reloaded"


def device(manager: bool = False) -> PairedPhone:
    return PairedPhone(id="d1", name="Tablet", token_hash="0" * 64, profile_id=1, paired_at=NOW, manager=manager)


class NowPlayingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.now = NOW
        self.posted: list[int] = []
        self.playing = NowPlaying(self.posted.append, now=lambda: self.now)
        self.routes = self.playing.routes()

    def later(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    async def ask(
        self, method: str, path: str, body: dict[str, object] | None = None, **path_values: str
    ) -> Reply:
        request = Request(method, path, dict(path_values), body or {}, device())
        reply = await self.routes[(method, path)](request)
        assert isinstance(reply, Reply)
        json.dumps(reply.body)
        return reply

    async def put(self, **more: object) -> Reply:
        body: dict[str, object] = {
            "tv_id": TV,
            "tv_name": SECRET_NAME,
            "video": FILM,
            "title": SECRET_TITLE,
            "position_s": 12.5,
            "duration_s": 8160,
            "paused": False,
        }
        body.update(more)
        return await self.ask("PUT", "/v1/now-playing", body)

    async def listing(self) -> list[dict[str, object]]:
        reply = await self.ask("GET", "/v1/now-playing")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["now"], self.now.isoformat(timespec="seconds"))
        items = reply.body["items"]
        assert isinstance(items, list)
        return items

    async def test_videos_names_the_casts_that_are_alive(self) -> None:
        self.assertEqual(self.playing.videos(), frozenset())
        await self.put()
        self.assertEqual(self.playing.videos(), {FILM})
        self.later(TTL_S + 1)
        self.assertEqual(self.playing.videos(), frozenset())

    async def test_nothing_plays_at_first(self) -> None:
        self.assertEqual(await self.listing(), [])

    async def test_a_cast_is_reported_and_listed_for_any_device(self) -> None:
        reply = await self.put()
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            reply.body,
            {
                "tv_id": TV,
                "tv_name": SECRET_NAME,
                "video": FILM,
                "title": SECRET_TITLE,
                "started_at": "2026-12-06T20:00:00+00:00",
                "position_s": 12.5,
                "duration_s": 8160.0,
                "paused": False,
                "updated_at": "2026-12-06T20:00:00+00:00",
                "streaming": False,
                "expires_at": "2026-12-06T20:02:00+00:00",
            },
        )
        self.assertEqual(await self.listing(), [reply.body])
        self.assertEqual(self.posted, [1])

    async def test_a_put_replaces_the_tvs_note_and_keeps_when_it_started(self) -> None:
        await self.put()
        self.later(30)
        reply = await self.put(position_s=42, paused=True)
        self.assertEqual(reply.body["started_at"], "2026-12-06T20:00:00+00:00")
        self.assertEqual((reply.body["position_s"], reply.body["paused"]), (42.0, True))
        self.assertEqual(reply.body["updated_at"], "2026-12-06T20:00:30+00:00")
        self.assertEqual(len(await self.listing()), 1)
        self.later(30)
        reply = await self.put(video="movie:604", title="Another")  # a new film starts anew
        self.assertEqual(reply.body["started_at"], "2026-12-06T20:01:00+00:00")
        started = "2026-12-05T19:00:00Z"
        reply = await self.put(started_at=started)
        self.assertEqual(reply.body["started_at"], "2026-12-05T19:00:00+00:00")

    async def test_the_optional_parts_may_be_left_out(self) -> None:
        reply = await self.ask("PUT", "/v1/now-playing", {"tv_id": "tv-1", "video": "12345"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            (reply.body["tv_name"], reply.body["title"], reply.body["position_s"], reply.body["paused"]),
            ("", "", None, False),
        )

    async def test_what_makes_no_sense_is_a_bad_request(self) -> None:
        wrong: list[dict[str, object]] = [
            {},
            {"tv_id": TV},
            {"video": FILM},
            {"tv_id": "", "video": FILM},
            {"tv_id": "a/b", "video": FILM},
            {"tv_id": "x" * 129, "video": FILM},
            {"tv_id": 5, "video": FILM},
            {"tv_id": TV, "video": "  "},
            {"tv_id": TV, "video": 5},
            {"tv_id": TV, "video": "v" * 201},
            {"tv_id": TV, "video": FILM, "title": 5},
            {"tv_id": TV, "video": FILM, "tv_name": "n" * 201},
            {"tv_id": TV, "video": FILM, "paused": "yes"},
            {"tv_id": TV, "video": FILM, "position_s": -1},
            {"tv_id": TV, "video": FILM, "position_s": "5"},
            {"tv_id": TV, "video": FILM, "position_s": True},
            {"tv_id": TV, "video": FILM, "position_s": float("nan")},
            {"tv_id": TV, "video": FILM, "duration_s": 10**9},
            {"tv_id": TV, "video": FILM, "started_at": "yesterday"},
            {"tv_id": TV, "video": FILM, "started_at": 5},
        ]
        for body in wrong:
            with self.subTest(body=body):
                reply = await self.ask("PUT", "/v1/now-playing", body)
                self.assertEqual(reply.status, 400)
        self.assertEqual(await self.listing(), [])

    async def test_a_time_without_a_zone_is_utc(self) -> None:
        reply = await self.put(started_at="2026-12-06T18:30:00")
        self.assertEqual(reply.body["started_at"], "2026-12-06T18:30:00+00:00")

    async def test_two_tvs_are_two_notes_newest_first(self) -> None:
        await self.put(tv_id="tv-a")
        self.later(5)
        await self.put(tv_id="tv-b", video="movie:9")
        self.assertEqual([item["tv_id"] for item in await self.listing()], ["tv-b", "tv-a"])
        self.assertEqual(self.posted, [1, 2])

    async def test_a_stop_deletes_the_note(self) -> None:
        await self.put()
        reply = await self.ask("DELETE", "/v1/now-playing/{tv}", tv=TV)
        self.assertEqual((reply.status, reply.body), (204, {}))
        self.assertEqual(await self.listing(), [])
        self.assertEqual(self.posted, [1, 0])
        reply = await self.ask("DELETE", "/v1/now-playing/{tv}", tv=TV)  # none there: still fine
        self.assertEqual(reply.status, 204)
        self.assertEqual(self.posted, [1, 0])  # and nothing to hear

    async def test_a_note_nobody_refreshes_ends_after_two_minutes(self) -> None:
        await self.put()
        self.later(TTL_S - 1)
        self.assertEqual(len(await self.listing()), 1)
        self.later(2)
        self.assertEqual(await self.listing(), [])
        self.assertEqual(self.posted, [1, 0])

    async def test_a_refresh_lengthens_it(self) -> None:
        await self.put()
        self.later(100)
        await self.put(position_s=100)
        self.later(100)
        self.assertEqual(len(await self.listing()), 1)

    async def test_only_what_the_screen_shows_is_a_notice(self) -> None:
        await self.put()
        await self.put(position_s=20)  # the position alone only drifts
        await self.put(position_s=30, duration_s=9000)
        self.assertEqual(self.posted, [1])
        await self.put(paused=True)
        await self.put(paused=True, tv_name="Bedroom")
        await self.put(paused=True, tv_name="Bedroom", title="Else")
        await self.put(paused=True, tv_name="Bedroom", title="Else", video="movie:1")
        self.assertEqual(self.posted, [1, 1, 1, 1, 1])  # each one TV

    async def test_the_oldest_goes_beyond_the_most(self) -> None:
        for number in range(MAX_NOTES + 3):
            await self.put(tv_id=f"tv-{number}")
            self.later(1)
        items = await self.listing()
        self.assertEqual(len(items), MAX_NOTES)
        self.assertEqual(items[-1]["tv_id"], "tv-3")

    async def test_an_open_stream_keeps_the_note_alive(self) -> None:
        await self.put()
        self.playing.streaming(FILM, True)
        self.later(3600)  # nobody refreshes, the TV is still pulling the stream
        items = await self.listing()
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["streaming"], items[0]["expires_at"]), (True, None))

    async def test_the_last_stream_closing_ends_the_note_after_a_grace(self) -> None:
        await self.put()
        self.playing.streaming(FILM, True)
        self.playing.streaming(FILM, True)  # two connections at once
        self.playing.streaming(FILM, False)
        self.later(3600)
        self.assertEqual(len(await self.listing()), 1)  # one is still open
        self.playing.streaming(FILM, False)
        self.later(GRACE_S - 1)
        self.assertEqual(len(await self.listing()), 1)
        self.later(2)
        self.assertEqual(await self.listing(), [])
        self.assertEqual(self.posted, [1, 0])

    async def test_a_seek_keeps_it(self) -> None:
        await self.put()
        self.playing.streaming(FILM, True)
        self.playing.streaming(FILM, False)  # the old connection goes…
        self.later(1)
        self.playing.streaming(FILM, True)  # …the next one is there
        self.later(3600)
        self.assertEqual(len(await self.listing()), 1)

    async def test_a_refresh_after_the_stream_closed_keeps_it(self) -> None:
        await self.put()
        self.playing.streaming(FILM, True)
        self.playing.streaming(FILM, False)
        self.later(10)
        await self.put(position_s=50)
        self.later(GRACE_S + 5)
        self.assertEqual(len(await self.listing()), 1)

    async def test_a_note_put_while_a_stream_is_open_knows_it(self) -> None:
        self.playing.streaming(FILM, True)  # the stream came first
        reply = await self.put()
        self.assertEqual(reply.body["streaming"], True)
        self.playing.streaming(FILM, False)
        self.later(GRACE_S + 1)
        self.assertEqual(await self.listing(), [])

    async def test_another_videos_stream_changes_nothing(self) -> None:
        await self.put()
        self.playing.streaming("movie:1", True)
        self.playing.streaming("movie:1", False)
        self.later(30)
        self.assertEqual(len(await self.listing()), 1)

    async def test_a_note_that_ends_by_itself_tells_the_notices(self) -> None:
        await self.put()
        self.later(TTL_S + 1)
        self.playing._wake()  # the timer's wake-up
        self.assertEqual(self.posted, [1, 0])
        self.assertEqual(await self.listing(), [])
        self.assertEqual(self.posted, [1, 0])  # once

    async def test_forget_clears_it_quietly(self) -> None:
        await self.put()
        self.playing.forget()
        self.assertEqual(await self.listing(), [])
        self.assertEqual(self.posted, [1])

    async def test_nothing_private_reaches_the_log(self) -> None:
        with self.assertLogs("app.services.phone.now_playing", level=logging.DEBUG) as logs:
            await self.put()
            await self.put(paused=True)
            await self.ask("DELETE", "/v1/now-playing/{tv}", tv=TV)
        text = "\n".join(logs.output)
        for private in (SECRET_NAME, SECRET_TITLE, TV, FILM):
            self.assertNotIn(private, text)
        self.assertIn("Now playing: 1 TV", text)
