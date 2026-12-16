"""`GET /v1/downloads/journey` (app/services/phone/journey.py): the journey's titles as the apps
read them, and MediaForge's waiting files as the journey knows them."""

from __future__ import annotations

import logging
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.models.media import MediaKind, ParsedMedia
from app.models import (
    DownloadsOverview,
    PairedPhone,
    Profile,
    ProfileColour,
    Show,
)
from app.models.rights import MANAGER, Rights
from app.services.journey import Stuck, Title
from app.services.phone.journey import PhoneJourney, forge_sorting
from app.services.phone.server import Request

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
RUSH = Show(id=7, name="Gold Rush", poster_url="https://static.tvmaze.com/7.jpg")
SARAH = Profile(id=2, name="Sarah", colour=ProfileColour.GREEN, created_at=NOW)


def phone(profile_id: int = 2) -> PairedPhone:
    return PairedPhone(
        id="dev1", name="Tablet", token_hash="h", profile_id=profile_id, paired_at=NOW
    )


TITLE = Title(
    key="episode:7:17:8", kind="episode", title="Gold Rush S17E08", step="sorting",
    group="needs_you", at=NOW, show_id=7, show=RUSH, season=17, episode=8, people=(2, 99),
    stuck=Stuck("choose_match", "MediaForge isn't sure what this is.", "match"),
    row="grab:1", match=(4, "abc"),
)


class FakeJourney:
    def __init__(self) -> None:
        self.asked: list[int] = []
        self.title = TITLE

    async def titles(self, overview: DownloadsOverview, days: int) -> list[Title]:
        self.asked.append(days)
        return [self.title]


class Profiles:
    def get(self, profile_id: int) -> Profile | None:
        return SARAH if profile_id == 2 else None


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.journey = FakeJourney()

        async def overview() -> DownloadsOverview:
            return DownloadsOverview(program="Download Station", problem=None, synced=True)

        async def tmdb_ids(shows: Any) -> dict[int, int | None]:
            return {show.id: 4242 for show in shows if show is not None}

        self.route = PhoneJourney(
            self.journey,  # type: ignore[arg-type]
            overview,
            Profiles(),  # type: ignore[arg-type]
            tmdb_ids=tmdb_ids,
            now=lambda: NOW,
        ).routes()[("GET", "/v1/downloads/journey")]

    async def get(self, rights: Rights = MANAGER, **query: str) -> dict[str, Any]:
        reply = await self.route(
            Request("GET", "/v1/downloads/journey", query, {}, phone(), rights=rights)
        )
        self.assertEqual(reply.status, 200)
        return reply.body

    async def test_a_title_as_the_apps_read_it(self) -> None:
        body = await self.get()
        self.assertEqual((body["days"], body["program"], body["can_act"]),
                         (7, "Download Station", True))
        self.assertEqual(
            body["counts"], {"all": 1, "busy": 0, "needs_you": 1, "done_today": 0}
        )
        self.assertEqual(
            body["titles"],
            [{
                "key": "episode:7:17:8", "kind": "episode", "title": "Gold Rush S17E08",
                "step": "sorting", "group": "needs_you",
                "at": NOW.astimezone().isoformat(timespec="seconds"),
                "show_id": 7, "tmdb_id": 4242, "movie_id": None, "season": 17, "episode": 8,
                "poster_url": "https://static.tvmaze.com/7.jpg",
                "people": [{"id": 2, "name": "Sarah", "colour": "green"}],  # 99 is gone
                "stuck": {"code": "choose_match",
                          "text": "MediaForge isn't sure what this is.", "action": "match"},
                "progress": None, "time_left_s": None, "next_try": None, "in_library": False,
                "row": "grab:1", "given_up": None, "match": {"id": 4, "path_key": "abc"},
            }],
        )

    async def test_the_days_asked_for_are_kept_within_bounds(self) -> None:
        for query, days in (("3", 3), ("0", 1), ("400", 30), ("x", 7)):
            body = await self.get(days=query)
            self.assertEqual((body["days"], self.journey.asked[-1]), (days, days))

    async def test_without_the_rights_no_actions_and_no_mediaforge_reference(self) -> None:
        body = await self.get(rights=Rights())
        self.assertFalse(body["can_act"])
        self.assertIsNone(body["titles"][0]["match"])

    async def test_mediaforges_own_reason_is_for_who_may_use_mediaforge(self) -> None:
        """It can name files and folders, as MediaForge's own page does."""
        self.journey.title = replace(
            TITLE, stuck=Stuck("sort_on_pc", "Home.Video.mkv exists already."), match=(4, "abc")
        )
        seen = (await self.get())["titles"][0]["stuck"]
        self.assertEqual(seen["text"], "Home.Video.mkv exists already.")
        hidden = (await self.get(rights=Rights()))["titles"][0]["stuck"]
        self.assertEqual((hidden["code"], hidden["text"]), ("sort_on_pc", "Sort it out in MediaForge."))

    async def test_the_log_has_counts_only(self) -> None:
        with self.assertLogs("app", logging.DEBUG) as logs:
            await self.get()
        self.assertNotIn("Gold Rush", " ".join(logs.output))

    async def test_a_removed_persons_device_is_told_to_connect_again(self) -> None:
        reply = await self.route(
            Request("GET", "/v1/downloads/journey", {}, {}, phone(profile_id=5))
        )
        self.assertEqual(reply.status, 401)


class StalledRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await RouteTests.asyncSetUp(self)  # type: ignore[arg-type]

    async def get(self) -> dict[str, Any]:
        return await RouteTests.get(self)  # type: ignore[arg-type]

    journey: FakeJourney
    route: Any

    async def test_a_stalled_download(self) -> None:
        self.journey.title = replace(
            TITLE, step="downloading", group="busy", stuck=None, watched=True,
            still_since=NOW - timedelta(hours=1), swap_at=NOW + timedelta(hours=5), swaps_done=1,
        )
        [title] = (await self.get())["titles"]
        self.assertEqual(
            (title["still_since"], title["swap_at"], title["swap_never"], title["swaps_done"]),
            (
                (NOW - timedelta(hours=1)).astimezone().isoformat(timespec="seconds"),
                (NOW + timedelta(hours=5)).astimezone().isoformat(timespec="seconds"),
                None,
                1,
            ),
        )

    async def test_other_titles_have_none_of_these_keys(self) -> None:
        [title] = (await self.get())["titles"]
        for key in ("still_since", "swap_at", "swap_never", "swaps_done"):
            self.assertNotIn(key, title)


class SortingTests(unittest.TestCase):
    def item(self, number: int, status: ItemStatus, *, watched: bool = True,
             problem: bool = False, message: str = "") -> QueueItem:
        folder = Path("C:/downloads")
        parsed = ParsedMedia(
            source_name=f"show.s01e0{number}.mkv", kind=MediaKind.EPISODE, title="Show",
            season=1, episode=number,
        )
        return QueueItem(
            id=number, path=folder / "Show.S01.Release" / f"show.s01e0{number}.mkv",
            dropped_folder=None, parsed=parsed, status=status, message=message,
            watched=folder if watched else None, match_problem=problem,
        )

    def test_what_the_queue_waits_for(self) -> None:
        items = [
            self.item(1, ItemStatus.NEEDS_CHOICE),
            self.item(2, ItemStatus.HELD, message="The name is taken."),
            self.item(3, ItemStatus.WORKING),
            self.item(4, ItemStatus.DONE),
            self.item(5, ItemStatus.NEEDS_CHOICE, watched=False),  # added by hand
        ]
        runtime = SimpleNamespace(services=SimpleNamespace(queue=SimpleNamespace(items=items)))
        found = forge_sorting(runtime)()  # type: ignore[arg-type]
        self.assertEqual(
            [(one.item_id, one.needs, one.message) for one in found],
            [(1, "match", ""), (2, "pc", "The name is taken."), (3, "working", "")],
        )
        self.assertEqual(
            (found[0].title, found[0].season, found[0].episode), ("Show", 1, 1)
        )
        self.assertEqual(found[0].names, ("show.s01e01", "Show.S01.Release"))
        self.assertEqual(len(found[0].path_key), 32)

    def test_nothing_while_mediaforge_is_off(self) -> None:
        self.assertEqual(
            forge_sorting(SimpleNamespace(services=None))(),  # type: ignore[arg-type]
            (),
        )


if __name__ == "__main__":
    unittest.main()
