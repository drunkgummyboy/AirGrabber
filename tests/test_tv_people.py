"""One TV, several people (docs/companion/2026-12-27-tv-people-and-cards-contract.md): a device the PC
knows as a TV may name the person it asks for, per request (`X-Companion-Person`); everything
personal follows that person, and a TV never gets more than the person's rights without Settings,
MediaForge and the Downloads page. Over the real phone server in a temporary data folder."""

from __future__ import annotations

import json
import unittest
from collections.abc import Sequence
from typing import Any
from unittest import mock

from datetime import UTC, datetime

from app.models import FAMILY, MANAGER, VIEWER_BEFORE, Allow, PairedPhone, ProfileColour
from app.models.rights import tv_rights
from app.services.approvals import Answer, Approvals, Ask
from app.services.notices import Notices
from app.services.phone.devices import DeviceStore, LastManager, _token_hash, rights_of
from app.services.phone.people import PhonePeople
from app.services.phone.requests_api import PhoneRequests
from app.services.phone.shortlist import Shortlist
from app.services.phone.suggestions import Suggestions
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    download_only,
    downloads_only,
    follow_only,
    forge_only,
    manager_only,
)
from app.services.profiles import can_manage
from tests.test_phone_service import ServiceCase

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
PERSON = "X-Companion-Person"
KIND = "X-Companion-Kind"


async def _me(request: Request) -> Reply:
    assert request.phone is not None
    return Reply(
        200,
        {
            "person": request.phone.profile_id,
            "manager": request.phone.manager,
            "rights": request.allowed.model_dump(mode="json"),
        },
    )


async def _done(request: Request) -> Reply:
    return Reply(200, {})


class TvCase(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.notices = Notices()
        self.approvals = Approvals(self.db.requests, self.profiles, self.notices.post)
        self.approvals.doer = self.do
        routes: dict[tuple[str, str], Handler] = {
            ("GET", "/v1/test/me"): _me,
            ("POST", "/v1/test/settings"): manager_only(_done),
            ("POST", "/v1/test/downloads"): downloads_only(_done),
            ("POST", "/v1/test/forge"): forge_only(_done),
            ("POST", "/v1/test/download"): download_only(_done),
            ("POST", "/v1/test/follow"): follow_only(_done),
            **PhoneRequests(self.approvals).routes(),
            **PhonePeople(self.profiles).routes(),
            **self.notices.routes(),
        }
        suggestions = mock.Mock(spec=Suggestions)
        suggestions.offered = mock.AsyncMock(return_value=True)
        routes.update(Shortlist(self.settings, self.profiles, suggestions).routes())
        self.service = self.make_service(routes)
        await self.service.set_on(True)
        self.boss = self.profiles.current_id
        await self.profiles.set_rights(self.boss, MANAGER)
        self.kim = (await self.profiles.add("Kim", ProfileColour.GREEN)).id  # may only ask
        self.sam = (await self.profiles.add("Sam", ProfileColour.PINK)).id
        await self.profiles.set_rights(self.sam, VIEWER_BEFORE)
        self.boss_phone = await self.pair_as(self.boss, kind="phone")
        self.kims_phone = await self.pair_as(self.kim, kind="phone")
        self.tv = await self.pair_as(self.boss, kind="tv")

    async def do(self, person: int, call: Any) -> Answer:
        return Answer(True, 200, {})

    async def pair_as(self, person: int | None, *, kind: str | None) -> str:
        """A device paired for `person`, saying it is a `kind` at pairing: its token."""
        code = json.loads(self.service.new_pairing_payload(person))["code"]
        body: dict[str, Any] = {"code": code, "name": "A device"}
        if kind is not None:
            body["kind"] = kind
        status, answer = await self.ask("POST", "/v1/pair", body)
        self.assertEqual(status, 200, answer)
        return str(answer["token"])

    async def me(self, token: str, person: object = None) -> tuple[int, dict[str, Any]]:
        headers = None if person is None else {PERSON: str(person)}
        return await self.ask("GET", "/v1/test/me", token=token, headers=headers)

    def kind_of(self, token: str) -> str | None:
        return next(
            one.kind for one in self.service.phones() if one.token_hash == _token_hash(token)
        )


class CapTests(unittest.TestCase):
    def test_a_tv_never_has_settings_mediaforge_or_the_downloads_page(self) -> None:
        capped = tv_rights(MANAGER)
        self.assertEqual(
            (capped.download, capped.follow, capped.tonight_add, capped.tonight_remove),
            (MANAGER.download, MANAGER.follow, MANAGER.tonight_add, MANAGER.tonight_remove),
        )
        self.assertEqual((capped.downloads, capped.forge, capped.settings), (False, False, False))
        self.assertEqual(tv_rights(FAMILY), FAMILY)  # nothing to take away


class NamingTests(TvCase):
    async def test_a_tv_names_the_person_it_asks_for(self) -> None:
        status, body = await self.me(self.tv, self.kim)
        self.assertEqual((status, body["person"]), (200, self.kim))
        status, body = await self.me(self.tv, self.sam)
        self.assertEqual((status, body["person"]), (200, self.sam))

    async def test_its_rights_are_the_named_persons_capped(self) -> None:
        _, kim = await self.me(self.tv, self.kim)
        self.assertEqual(kim["rights"], FAMILY.model_dump(mode="json"))
        self.assertFalse(kim["manager"])
        _, boss = await self.me(self.tv, self.boss)
        self.assertEqual(boss["rights"], tv_rights(MANAGER).model_dump(mode="json"))
        self.assertEqual(boss["rights"]["download"], "yes")
        self.assertEqual(
            (boss["manager"], boss["rights"]["settings"], boss["rights"]["forge"]),
            (False, False, False),
        )

    async def test_without_the_header_it_is_its_own_person_and_still_capped(self) -> None:
        _, body = await self.me(self.tv)
        self.assertEqual(body["person"], self.boss)
        self.assertEqual(body["rights"], tv_rights(MANAGER).model_dump(mode="json"))

    async def test_naming_its_own_person_is_capped_too(self) -> None:
        _, body = await self.me(self.tv, self.boss)
        self.assertEqual(body["rights"], tv_rights(MANAGER).model_dump(mode="json"))

    async def test_each_route_refuses_what_a_tv_never_does_whoever_is_picked(self) -> None:
        for person in (None, self.boss, self.kim, self.sam):
            headers = None if person is None else {PERSON: str(person)}
            for name, refusal in (
                ("settings", "not_manager"),
                ("downloads", "not_allowed"),
                ("forge", "not_allowed"),
            ):
                with self.subTest(person=person, route=name):
                    status, body = await self.ask(
                        "POST", f"/v1/test/{name}", {}, token=self.tv, headers=headers
                    )
                    self.assertEqual((status, body["error"]), (403, refusal))
        status, _ = await self.ask(
            "POST", "/v1/test/download", {}, token=self.tv, headers={PERSON: str(self.boss)}
        )
        self.assertEqual(status, 200)  # the picked person's Download is kept
        status, body = await self.ask(
            "POST", "/v1/test/download", {}, token=self.tv, headers={PERSON: str(self.kim)}
        )
        self.assertEqual((status, body["error"]), (403, "not_allowed"))  # Kim only asks

    async def test_an_empty_header_names_nobody(self) -> None:
        status, body = await self.ask(
            "GET", "/v1/test/me", token=self.tv, headers={PERSON: "  "}
        )
        self.assertEqual((status, body["person"]), (200, self.boss))

    async def test_any_other_device_ignores_the_header(self) -> None:
        for token, own in ((self.kims_phone, self.kim), (self.boss_phone, self.boss)):
            status, body = await self.me(token, self.sam)
            self.assertEqual((status, body["person"]), (200, own))
        status, body = await self.me(self.kims_phone, self.boss)
        self.assertEqual(body["rights"], FAMILY.model_dump(mode="json"))  # no more than its own
        unknown = await self.pair_as(self.kim, kind=None)  # nothing said, like an older app
        status, body = await self.me(unknown, self.boss)
        self.assertEqual((body["person"], body["rights"]), (self.kim, FAMILY.model_dump(mode="json")))


class UnknownPersonTests(TvCase):
    async def test_a_person_who_is_not_there_gets_a_clear_answer_never_somebody_else(self) -> None:
        for bad in ("99999", "0", "-1", "abc", "1.5", "1e3", "٣", "9" * 30, "1 2", "kim"):
            with self.subTest(person=bad):
                status, body = await self.me(self.tv, bad)
                self.assertEqual((status, body["error"]), (409, "unknown_person"))
                self.assertIn("message", body)

    async def test_a_removed_person_too(self) -> None:
        lena = (await self.profiles.add("Lena", ProfileColour.BLUE)).id
        self.assertEqual((await self.me(self.tv, lena))[0], 200)
        await self.profiles.remove(lena)
        status, body = await self.me(self.tv, lena)
        self.assertEqual((status, body["error"]), (409, "unknown_person"))
        status, body = await self.ask(
            "GET", "/v1/hello", token=self.tv, headers={PERSON: str(lena)}
        )
        self.assertEqual((status, body["error"]), (409, "unknown_person"))

    async def test_the_list_of_people_still_answers_so_the_tv_can_ask_who_is_watching(self) -> None:
        status, body = await self.ask(
            "GET", "/v1/people", token=self.tv, headers={PERSON: "99999"}
        )
        self.assertEqual(status, 200)
        self.assertEqual({one["id"] for one in body["people"]}, {self.boss, self.kim, self.sam})

    async def test_what_the_tv_reads_goes_by_the_named_person_after_the_answer_too(self) -> None:
        _, body = await self.me(self.tv)  # no header again: its own person
        self.assertEqual(body["person"], self.boss)


class HelloTests(TvCase):
    async def hello(self, token: str, person: object = None) -> dict[str, Any]:
        headers = None if person is None else {PERSON: str(person)}
        status, body = await self.ask("GET", "/v1/hello", token=token, headers=headers)
        self.assertEqual(status, 200, body)
        return body

    async def test_hello_says_a_tv_may_name_a_person(self) -> None:
        for token in (self.tv, self.kims_phone):
            self.assertIs((await self.hello(token))["tv_people"], True)

    async def test_a_tv_gets_the_rights_that_hold_for_the_named_person(self) -> None:
        kim = await self.hello(self.tv, self.kim)
        self.assertEqual(kim["rights"], FAMILY.model_dump(mode="json"))  # Ask, not Download
        self.assertEqual(kim["rights"]["download"], Allow.ASK.value)
        self.assertIs(kim["manager"], False)
        sam = await self.hello(self.tv, self.sam)
        self.assertEqual(sam["rights"], tv_rights(VIEWER_BEFORE).model_dump(mode="json"))
        boss = await self.hello(self.tv, self.boss)
        self.assertEqual(boss["rights"], tv_rights(MANAGER).model_dump(mode="json"))
        self.assertIs(boss["manager"], False)

    async def test_it_says_which_person_the_pc_answered_for(self) -> None:
        asked = await self.hello(self.tv, self.kim)
        self.assertEqual(asked["tv_person"], {"id": self.kim, "name": "Kim", "asked": True})
        own = await self.hello(self.tv)
        self.assertEqual(own["tv_person"], {"id": self.boss, "name": own["tv_person"]["name"], "asked": False})

    async def test_another_device_sees_no_tv_person(self) -> None:
        self.assertNotIn("tv_person", await self.hello(self.kims_phone, self.boss))

    async def test_a_phone_sees_its_own_rights_as_before(self) -> None:
        body = await self.hello(self.boss_phone)
        self.assertEqual(body["rights"], MANAGER.model_dump(mode="json"))
        self.assertIs(body["manager"], True)


class WhoIsATvTests(TvCase):
    """Kind is only what a device says about itself, so saying it counts only where it gains
    nothing: the header is for a device the PC already holds as a tv."""

    async def hello_as(self, token: str, kind: str) -> None:
        status, _ = await self.ask("GET", "/v1/hello", token=token, headers={KIND: kind})
        self.assertEqual(status, 200)

    async def test_a_phone_that_asks_first_cannot_call_itself_a_tv_at_pairing(self) -> None:
        sneaky = await self.pair_as(self.kim, kind="tv")
        self.assertIsNone(self.kind_of(sneaky))
        _, body = await self.me(sneaky, self.boss)
        self.assertEqual((body["person"], body["rights"]), (self.kim, FAMILY.model_dump(mode="json")))

    async def test_nor_at_hello(self) -> None:
        for token in (self.kims_phone, await self.pair_as(self.kim, kind=None)):
            await self.hello_as(token, "tv")
            self.assertNotEqual(self.kind_of(token), "tv")
            _, body = await self.me(token, self.boss)
            self.assertEqual(body["person"], self.kim)
            status, body = await self.ask(
                "POST", "/v1/test/download", {}, token=token, headers={PERSON: str(self.boss)}
            )
            self.assertEqual((status, body["error"]), (403, "not_allowed"))

    async def test_a_device_known_as_something_else_never_becomes_one_that_way(self) -> None:
        for known in ("phone", "tablet", "foldable"):
            with self.subTest(known=known):
                token = await self.pair_as(self.boss, kind=known)  # even a manager's own
                await self.hello_as(token, "tv")
                self.assertEqual(self.kind_of(token), known)

    async def test_an_unpicked_device_cannot_become_one(self) -> None:
        token = await self.pair_as(None, kind="tv")  # nobody picked a person: a viewer's at most
        self.assertIsNone(self.kind_of(token))
        await self.hello_as(token, "tv")
        self.assertIsNone(self.kind_of(token))

    async def test_a_device_with_no_kind_of_a_manager_becomes_one_when_it_says_so(self) -> None:
        """Huiskamer was paired before the kind was read: its next hello says it, and nothing
        is gained (a tv has less than its person), so it needs no new pairing."""
        huiskamer = await self.pair_as(self.boss, kind=None)
        self.assertIsNone(self.kind_of(huiskamer))
        await self.hello_as(huiskamer, "tv")
        self.assertEqual(self.kind_of(huiskamer), "tv")
        _, body = await self.me(huiskamer, self.kim)
        self.assertEqual(body["person"], self.kim)

    async def test_a_tv_stays_a_tv_when_a_hello_says_nothing(self) -> None:
        for headers in (None, {"X-Companion-Version": "0.1.0-tv"}, {KIND: "not a kind"}):
            status, _ = await self.ask("GET", "/v1/hello", token=self.tv, headers=headers)
            self.assertEqual(status, 200)
            self.assertEqual(self.kind_of(self.tv), "tv")
        _, body = await self.me(self.tv, self.kim)
        self.assertEqual(body["person"], self.kim)

    async def test_this_pc_keeps_everything_whatever_it_says(self) -> None:
        this_pc = PairedPhone(
            id="pc", name="This PC", token_hash="h", profile_id=self.boss, paired_at=NOW,
            this_pc=True, kind="tv",
        )
        self.assertEqual(rights_of(this_pc, self.profiles), MANAGER)


class RequestsAndNoticesTests(TvCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.asked = await self.approvals.ask(self.kim, Ask("thing", "download", "Heat (1995)"))
        self.other = await self.approvals.ask(self.sam, Ask("other", "download", "Alien (1979)"))

    async def listed(self, person: object) -> tuple[list[str], bool, list[bool]]:
        status, body = await self.ask(
            "GET", "/v1/requests", token=self.tv,
            headers=None if person is None else {PERSON: str(person)},
        )
        self.assertEqual(status, 200, body)
        return (
            [one["label"] for one in body["requests"]],
            body["can_answer"],
            [one["mine"] for one in body["requests"]],
        )

    async def test_it_lists_only_the_named_persons_requests_and_answers_none(self) -> None:
        self.assertEqual(await self.listed(self.kim), (["Heat (1995)"], False, [True]))
        self.assertEqual(await self.listed(self.sam), (["Alien (1979)"], False, [True]))
        # the manager's own person: not everyone's, as a manager's phone has
        self.assertEqual(await self.listed(self.boss), ([], False, []))
        self.assertEqual(await self.listed(None), ([], False, []))

    async def test_it_never_answers_a_request_whoever_is_picked(self) -> None:
        for person in (None, self.boss, self.kim):
            for end in ("/approve", "/decline"):
                headers = None if person is None else {PERSON: str(person)}
                status, body = await self.ask(
                    "POST", f"/v1/requests/{self.asked.id}{end}", {}, token=self.tv, headers=headers
                )
                self.assertEqual((status, body["error"]), (403, "not_manager"))

    async def test_a_manager_phone_still_sees_and_answers_all(self) -> None:
        status, body = await self.ask("GET", "/v1/requests", token=self.boss_phone)
        self.assertEqual((status, body["can_answer"], len(body["requests"])), (200, True, 2))

    async def test_the_notices_heard_are_the_named_persons(self) -> None:
        self.notices.post("ready", for_person=self.kim)
        self.notices.post("ready_sam", for_person=self.sam)

        async def heard(person: int) -> list[str]:
            _, body = await self.ask(
                "GET", "/v1/events", token=self.tv, headers={PERSON: str(person)}
            )
            return [one["kind"] for one in body["events"]]

        self.assertIn("ready", await heard(self.kim))
        self.assertNotIn("ready_sam", await heard(self.kim))
        self.assertIn("ready_sam", await heard(self.sam))
        self.assertNotIn("ready", await heard(self.sam))


def _stored(phones: Sequence[PairedPhone]) -> list[tuple[object, ...]]:
    return [(one.id, one.profile_id, one.manager, one.kind, one.unpicked) for one in phones]


class PicksAndStoredTests(TvCase):
    FILM = {
        "kind": "movie", "title": "Dune", "year": 2021, "poster_url": None,
        "plex_key": None, "suggestion_id": 438631,
    }

    async def test_tonights_picks_follow_the_named_person(self) -> None:
        status, body = await self.ask(
            "PUT", "/v1/shortlist/movie-438631", self.FILM, token=self.tv, headers={PERSON: str(self.kim)}
        )
        self.assertEqual(status, 200, body)
        [row] = body["items"]
        self.assertEqual((row["added_by"], row["added_by_id"], row["can_remove"]), ("Kim", self.kim, True))
        lee = (await self.profiles.add("Lee", ProfileColour.GREEN)).id  # starts as family: only their own
        for person, may in ((lee, False), (self.kim, True), (self.sam, True), (self.boss, True)):
            _, listed = await self.ask(
                "GET", "/v1/shortlist", token=self.tv, headers={PERSON: str(person)}
            )
            self.assertEqual([one["can_remove"] for one in listed["items"]], [may], person)

    async def test_the_person_a_tv_names_is_never_stored_on_it(self) -> None:
        before = self.service.phones()
        for person in (self.kim, self.sam, self.boss, self.kim):
            await self.me(self.tv, person)
        after = self.service.phones()
        self.assertEqual(_stored(after), _stored(before))
        tv = next(one for one in after if one.kind == "tv")
        self.assertEqual(tv.profile_id, self.boss)


class RemovingManagersTests(TvCase):
    async def test_a_tv_is_never_the_device_that_keeps_someone_able_to_manage(self) -> None:
        tv = next(one for one in self.service.phones() if one.kind == "tv")
        phone = tv.model_copy(update={"kind": "phone"})
        people = self.profiles.people
        self.assertTrue(can_manage(people, [phone], needs_device=True))
        self.assertFalse(can_manage(people, [tv], needs_device=True))
        self.assertTrue(can_manage(people, [tv], needs_device=False))  # a window needs none

    async def test_the_last_phone_that_can_manage_stays_though_a_tv_follows_a_manager(self) -> None:
        store = DeviceStore(self.settings)
        boss_phone = next(
            one for one in self.service.phones() if one.profile_id == self.boss and one.kind == "phone"
        )
        with self.assertRaises(LastManager):
            await store.remove(boss_phone.id, keep_a_manager=True)
        self.assertIn(boss_phone.id, [one.id for one in self.service.phones()])


if __name__ == "__main__":
    unittest.main()
