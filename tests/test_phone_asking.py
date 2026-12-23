"""Ask first over the real phone routes (design 2026-12-12): asked instead of done, and done on
approval as if the person had been allowed, after a restart too."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from unittest import mock

from app.models import (
    FAMILY,
    MANAGER,
    ApprovalRequest,
    GrabTarget,
    MediaType,
    MovieDetails,
    ProfileColour,
)
from app.services.approvals import Approvals
from app.services.phone.asking import Asking
from app.services.phone.server import Reply, Request, Route
from app.services.profiles import ProfileService
from tests.test_phone_downloads import EPISODE_BODY
from tests.test_phone_coming_up import TODAY
from tests.test_phone_find import ARRIVAL, ARRIVAL_RELEASE, FindCase
from tests.test_phone_suggestions import (
    PACK,
    TMDB_SEVERANCE,
    TVMAZE_SEVERANCE,
    film,
    tmdb_show,
    tvmaze_show,
)
from tests.test_phone_shows import ShowsCase


async def only_asks(profiles: ProfileService, person: int) -> None:
    """`person` has the Family preset; someone else is left who can manage."""
    boss = await profiles.add("Boss", ProfileColour.PINK)
    await profiles.set_rights(boss.id, MANAGER)
    await profiles.set_rights(person, FAMILY)


class AskFindCase(FindCase):
    """FindCase's person may only ask (the Family preset), through the guarded routes."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await only_asks(self.profiles, self.person)
        self.approvals = Approvals(self.db.requests, self.profiles, lambda kind, **values: None)
        self.build()

    def build(self) -> None:
        """The routes as a start makes them."""
        asking = Asking(self.approvals, self.profiles)
        self.routes: dict[tuple[str, str], Route] = {
            **asking.guard(self.find.routes(), self.find.asks()),
            **asking.guard(self.service.routes(), self.service.asks()),
        }

    def restart(self) -> None:
        super().restart()
        self.build()

    async def call(
        self, path: str, body: dict[str, Any], *, query: dict[str, str] | None = None
    ) -> Reply:
        request = Request("POST", path, query or {}, body, self.phone, rights=FAMILY)
        reply = await self.routes[("POST", path)](request)
        assert isinstance(reply, Reply)
        json.dumps(reply.body)
        return reply

    async def waiting(self) -> tuple[ApprovalRequest, ...]:
        return await self.approvals.waiting()

    async def approve(self) -> None:
        [one] = await self.waiting()
        answer = await self.approvals.approve(one.id)
        self.assertTrue(answer.done, answer.body)
        self.assertEqual(await self.waiting(), ())


class AskFollowTests(AskFindCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.shows_found(tmdb_show())
        await self.found()

    async def followed(self) -> frozenset[int]:
        return await self.library.tracked_ids(profile_id=self.person)

    async def test_a_follow_waits_and_is_done_on_approval_after_a_restart(self) -> None:
        await self.settings.update(auto_download_new_shows=True)
        reply = await self.call("/v1/follow", {"id": TMDB_SEVERANCE})
        self.assertEqual((reply.status, reply.body["outcome"]), (202, "waiting"), reply.body)
        asked = reply.body["request"]
        self.assertEqual(
            (asked["kind"], asked["tmdb_id"], asked["show_id"], asked["mine"]),
            ("follow", TMDB_SEVERANCE, TVMAZE_SEVERANCE, True),
        )
        self.assertNotIn(TVMAZE_SEVERANCE, await self.followed())
        self.restart()
        await self.approve()
        self.assertIn(TVMAZE_SEVERANCE, await self.followed())
        entries = await self.library.tracked(profile_id=self.person)
        [entry] = [one for one in entries if one.show.id == TVMAZE_SEVERANCE]
        self.assertFalse(entry.auto_download)  # downloading is asked for separately

    async def test_a_fix_of_a_show_not_followed_names_the_show_it_would_follow(self) -> None:
        other = tvmaze_show().model_copy(update={"id": 999, "name": "Another Show"})
        self.tvmaze.get_show = mock.AsyncMock(return_value=other)
        await self.call("/v1/follow", {"id": TMDB_SEVERANCE})
        reply = await self.call(
            "/v1/shows/{id}/fix-match", {"tvmaze_id": 999}, query={"id": str(TMDB_SEVERANCE)}
        )
        self.assertEqual(reply.status, 202, reply.body)
        first, second = await self.waiting()  # the open follow keeps what it would do
        self.assertEqual((first.show_id, second.show_id), (TVMAZE_SEVERANCE, 999))
        self.assertEqual(second.label, "Another Show")

    async def test_swapping_a_followed_show_for_another_is_asked_too(self) -> None:
        own = tvmaze_show()
        other = own.model_copy(update={"id": 999, "name": "Another Show"})
        await self.call("/v1/follow", {"id": TMDB_SEVERANCE})
        await self.approve()
        self.tvmaze.get_show = mock.AsyncMock(return_value=other)
        self.tvmaze.get_show_with_episodes.return_value = (other, [])
        self.tmdb.find_tv = mock.AsyncMock(return_value=None)  # TMDB doesn't know the new one
        where = {"id": str(TMDB_SEVERANCE)}
        path = "/v1/shows/{id}/fix-match"
        same = await self.call(path, {"tvmaze_id": TVMAZE_SEVERANCE}, query=where)
        self.assertEqual((same.status, await self.waiting()), (200, ()), same.body)
        reply = await self.call(path, {"tvmaze_id": 999}, query=where)
        self.assertEqual(reply.status, 202, reply.body)
        before = await self.followed()  # nothing changes until it is approved
        self.assertIn(TVMAZE_SEVERANCE, before)
        self.assertNotIn(999, before)
        [one] = await self.waiting()  # the manager reads that it takes the place of one
        self.assertEqual((one.label, one.show_id), (f"Another Show instead of {own.name}", 999))
        self.restart()
        await self.approve()
        self.assertEqual(await self.followed(), before - {TVMAZE_SEVERANCE} | {999})

    async def test_a_show_followed_already_asks_nobody(self) -> None:
        await self.library.track(TVMAZE_SEVERANCE, profile_id=self.person)
        reply = await self.call("/v1/follow", {"id": TMDB_SEVERANCE})
        self.assertEqual((reply.status, reply.body["outcome"]), (200, "already"), reply.body)
        self.assertEqual(await self.waiting(), ())


class AskDownloadTests(AskFindCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use_sources(self.good(ARRIVAL_RELEASE))
        self.build()
        self.films_found(film(ARRIVAL, "Arrival"))
        await self.found()
        self.body = {"kind": "movie", "id": ARRIVAL, "found": True}
        self.target = GrabTarget(media_type=MediaType.MOVIE, media_id=ARRIVAL)

    async def listed(self) -> list[tuple[int, bool]]:
        entries = await self.watchlist.by_release_of(self.person)
        return [(entry.movie_id, entry.auto_download) for entry in entries]

    async def test_a_download_waits_and_runs_on_approval_after_a_restart(self) -> None:
        reply = await self.call("/v1/download", self.body)
        self.assertEqual((reply.status, reply.body["outcome"]), (202, "waiting"), reply.body)
        self.assertEqual((await self.listed(), self.grabs.grab.await_count), ([], 0))
        self.restart()
        self.use_sources(self.good(ARRIVAL_RELEASE))
        self.build()
        await self.approve()
        self.assertEqual(self.grabs.grab.await_args.args[1], self.target)
        self.assertEqual(await self.listed(), [])  # approved and fetched, never followed

    async def test_nothing_found_keeps_it_waiting(self) -> None:
        await self.call("/v1/download", self.body)
        self.use_sources()
        self.build()
        [one] = await self.waiting()
        answer = await self.approvals.approve(one.id)
        self.assertFalse(answer.done)
        self.assertEqual(len(await self.waiting()), 1)

    async def test_a_film_not_out_yet_asks_nobody_and_never_downloads_by_itself(self) -> None:
        await self.settings.update(auto_download_new_films=True)
        self.tmdb.movie_details.side_effect = lambda id: MovieDetails(
            id=id, digital_release=TODAY + timedelta(days=5)
        )
        self.discovery.clear_cache()
        reply = await self.call("/v1/download", self.body)
        self.assertEqual((reply.status, reply.body["outcome"]), (200, "nothing_found"), reply.body)
        self.assertEqual((await self.waiting(), await self.listed()), ((), [(ARRIVAL, False)]))

    async def test_a_chosen_release_is_taken_if_it_is_still_there(self) -> None:
        better = self.good(ARRIVAL_RELEASE.replace("1080p", "2160p"), size=2000 * 1024**2)
        self.use_sources(self.good(ARRIVAL_RELEASE), better)
        self.build()
        plain = self.service.routes()[("POST", "/v1/releases")]
        shown = await plain(Request("POST", "/v1/releases", {}, self.body, self.phone))
        assert isinstance(shown, Reply)
        by_title = {item["title"]: item["ref"] for item in shown.body["releases"]}
        chosen = next(title for title in by_title if "1080p" in title)
        reply = await self.call("/v1/grab", {"ref": by_title[chosen]})
        self.assertEqual((reply.status, reply.body["request"]["tmdb_id"]), (202, ARRIVAL))
        await self.approve()
        self.assertEqual(self.grabs.grab.await_args.args[0].title, chosen)

    async def test_a_tap_and_a_choice_for_one_film_are_one_request(self) -> None:
        plain = self.service.routes()[("POST", "/v1/releases")]
        shown = await plain(Request("POST", "/v1/releases", {}, self.body, self.phone))
        assert isinstance(shown, Reply)
        await self.call("/v1/download", self.body)
        await self.call("/v1/grab", {"ref": shown.body["releases"][0]["ref"]})
        self.assertEqual(len(await self.waiting()), 1)

    async def test_who_may_download_is_not_asked(self) -> None:
        request = Request("POST", "/v1/download", {}, self.body, self.phone, rights=MANAGER)
        reply = await self.routes[("POST", "/v1/download")](request)
        assert isinstance(reply, Reply)
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)


class AskSwitchTests(ShowsCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.follow_severance()
        await only_asks(self.profiles, self.person)
        self.approvals = Approvals(self.db.requests, self.profiles, lambda kind, **values: None)
        asking = Asking(self.approvals, self.profiles)
        self.guarded = asking.guard(self.shows.routes(), self.shows.asks())

    async def turn(self, on: bool) -> Reply:
        request = Request(
            "PATCH", "/v1/shows/{id}", {"id": str(TMDB_SEVERANCE)}, {"auto_download": on},
            self.phone_of(self.person), rights=FAMILY,
        )
        reply = await self.guarded[("PATCH", "/v1/shows/{id}")](request)
        assert isinstance(reply, Reply)
        return reply

    async def switch_is(self) -> bool:
        [entry] = await self.library.tracked(profile_id=self.person)
        return entry.auto_download

    async def test_on_is_approved_once_and_off_is_free(self) -> None:
        reply = await self.turn(True)
        self.assertEqual((reply.status, reply.body["request"]["kind"]), (202, "auto_download"))
        self.assertFalse(await self.switch_is())
        [one] = await self.approvals.waiting()
        self.assertTrue((await self.approvals.approve(one.id)).done)
        self.assertTrue(await self.switch_is())
        self.assertEqual((await self.turn(True)).status, 200)  # on already: nothing to ask
        self.assertEqual((await self.turn(False)).status, 200)
        self.assertFalse(await self.switch_is())
        self.assertEqual(await self.approvals.waiting(), ())
