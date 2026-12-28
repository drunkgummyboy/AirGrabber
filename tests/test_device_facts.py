"""What the PC remembers about each paired device (docs/companion/2026-12-24-device-facts-contract.md):
its kind, the version of its app and when it was last seen; `GET /v1/devices`' `kind`,
`app_version`, `last_seen` and `update_waiting`; hello's `device_facts`."""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from app.database import Database
from app.models import PairedPhone
from app.services import SettingsService
from app.services.phone.devices import (
    SAVE_EVERY,
    SEEN_EVERY,
    DeviceStore,
    clean_kind,
    clean_version,
    is_older,
)
from app.services.phone.invites import device_proof
from app.services.phone_app import PhoneApp
from tests.test_phone_invites import DevicesCase

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def after(self, **span: float) -> None:
        self.now += timedelta(**span)


class CleaningTests(unittest.TestCase):
    def test_a_kind_is_one_of_the_five_or_nothing(self) -> None:
        for kind in ("phone", "foldable", "tablet", "pc", "tv"):
            self.assertEqual(clean_kind(kind), kind)
        for bad in (None, "", "Phone", "watch", "phone ", 5, True, ["phone"], {"kind": "pc"}):
            with self.subTest(bad=bad):
                self.assertIsNone(clean_kind(bad))

    def test_a_version_is_short_and_made_of_safe_characters(self) -> None:
        for good in ("0.17.2", "4.2.1", "1.0.0-nightwatch5", "0.17.2_rc.1", "9"):
            self.assertEqual(clean_version(good), good)
        self.assertEqual(clean_version("a" * 40), "a" * 40)
        for bad in (
            None, "", " ", "a" * 41, "1.0 beta", "1.0\n", "<b>1</b>", "1;2", "../1", "é1",
            "-1.0", ".1", 1.5, 3, ["1"],
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(clean_version(bad))

    def test_older_means_a_lower_number_and_unknown_is_never_older(self) -> None:
        self.assertTrue(is_older("0.17.2", "0.18.0"))
        self.assertTrue(is_older("4.2.0", "4.10.0"))  # numbers, not text
        self.assertFalse(is_older("0.18.0", "0.18.0"))
        self.assertFalse(is_older("0.18.0", "0.17.2"))
        self.assertFalse(is_older("0.18", "0.18.0"))
        self.assertFalse(is_older("4.2.1-nightwatch", "4.2.1"))
        self.assertFalse(is_older("junk", "4.2.1"))
        self.assertFalse(is_older("4.2.1", "junk"))
        self.assertFalse(is_older(None, "4.2.1"))
        self.assertFalse(is_older("4.2.1", None))


class ModelTests(unittest.TestCase):
    BASE: dict[str, Any] = {
        "id": "a", "name": "Phone", "token_hash": "h", "profile_id": 1, "paired_at": NOW,
    }

    def test_an_older_file_without_the_facts_loads_with_none(self) -> None:
        phone = PairedPhone.model_validate(self.BASE)
        self.assertEqual((phone.kind, phone.app_version, phone.last_seen), (None, None, None))

    def test_a_kind_or_version_a_newer_version_stored_is_none_never_a_lost_device(self) -> None:
        phone = PairedPhone.model_validate(
            {**self.BASE, "kind": "watch", "app_version": "no good!", "last_seen": NOW.isoformat()}
        )
        self.assertEqual((phone.kind, phone.app_version), (None, None))
        self.assertEqual(phone.last_seen, NOW)

    def test_the_facts_round_trip_through_json(self) -> None:
        phone = PairedPhone(
            **self.BASE, kind="tablet", app_version="0.17.2", last_seen=NOW
        )
        again = PairedPhone.model_validate_json(phone.model_dump_json())
        self.assertEqual(again, phone)


class StoreCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = await Database.open(Path(self.tmp.name) / "library.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = await SettingsService.load(self.db.settings)
        self.clock = Clock()
        self.store = DeviceStore(self.settings, clock=self.clock)
        self.writes = 0
        self.settings.subscribe(self._count)

    def _count(self, _current: object) -> None:
        self.writes += 1

    def saved(self, id: str) -> PairedPhone:
        return next(one for one in self.settings.current.phone_devices if one.id == id)


class DescribeTests(StoreCase):
    async def test_a_new_device_keeps_what_it_said_when_it_paired(self) -> None:
        phone, _ = await self.store.add("Pixel", 1, kind="foldable", app_version="0.17.2")
        self.assertEqual((phone.kind, phone.app_version), ("foldable", "0.17.2"))
        self.assertEqual(self.saved(phone.id), phone)

    async def test_what_is_not_valid_is_left_out_and_the_device_still_pairs(self) -> None:
        phone, _ = await self.store.add("Pixel", 1, kind="watch", app_version="x y")
        self.assertEqual((phone.kind, phone.app_version), (None, None))

    async def test_hello_sets_and_changes_the_facts(self) -> None:
        phone, _ = await self.store.add("Pixel", 1)
        await self.store.describe(phone.id, kind="phone", app_version="0.17.2")
        self.assertEqual((self.saved(phone.id).kind, self.saved(phone.id).app_version), ("phone", "0.17.2"))
        await self.store.describe(phone.id, kind="tablet", app_version="0.18.0")
        self.assertEqual((self.saved(phone.id).kind, self.saved(phone.id).app_version), ("tablet", "0.18.0"))

    async def test_a_hello_that_says_nothing_or_nonsense_keeps_what_was_known(self) -> None:
        phone, _ = await self.store.add("Pixel", 1, kind="phone", app_version="0.17.2")
        await self.store.describe(phone.id, kind=None, app_version=None)
        await self.store.describe(phone.id, kind="watch", app_version="a b")
        self.assertEqual((self.saved(phone.id).kind, self.saved(phone.id).app_version), ("phone", "0.17.2"))

    async def test_nothing_is_written_when_nothing_changed(self) -> None:
        phone, _ = await self.store.add("Pixel", 1, kind="phone", app_version="0.17.2")
        before = self.writes
        await self.store.describe(phone.id, kind="phone", app_version="0.17.2")
        self.assertEqual(self.writes, before)

    async def test_an_unknown_device_changes_nothing(self) -> None:
        await self.store.add("Pixel", 1)
        before = self.writes
        await self.store.describe("nobody", kind="phone", app_version="1.0")
        self.assertEqual(self.writes, before)

    async def test_this_pc_is_a_pc(self) -> None:
        phone, _ = await self.store.add("This PC", 1, this_pc=True, kind="pc")
        self.assertEqual(phone.kind, "pc")


class SeenTests(StoreCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.phone, _ = await self.store.add("Pixel", 1)
        self.writes = 0

    async def test_a_request_is_remembered_in_memory_at_once(self) -> None:
        self.assertIsNone(self.store.last_seen(self.phone))
        await self.store.saw(self.phone.id)
        self.assertEqual(self.store.last_seen(self.phone), NOW)
        self.assertEqual(self.writes, 0)  # not written to the settings

    async def test_it_moves_on_at_most_once_a_minute(self) -> None:
        await self.store.saw(self.phone.id)
        self.clock.after(seconds=SEEN_EVERY.total_seconds() - 1)
        await self.store.saw(self.phone.id)
        self.assertEqual(self.store.last_seen(self.phone), NOW)
        self.clock.after(seconds=1)
        await self.store.saw(self.phone.id)
        self.assertEqual(self.store.last_seen(self.phone), self.clock.now)

    async def test_the_settings_are_written_at_most_every_ten_minutes(self) -> None:
        self.assertEqual(SAVE_EVERY, timedelta(minutes=10))
        for _ in range(9):  # a request a minute for nine minutes
            self.clock.after(minutes=1)
            await self.store.saw(self.phone.id)
        self.assertEqual(self.writes, 0)
        self.assertIsNone(self.saved(self.phone.id).last_seen)
        self.clock.after(minutes=1)
        await self.store.saw(self.phone.id)
        self.assertEqual(self.writes, 1)
        self.assertEqual(self.saved(self.phone.id).last_seen, self.clock.now)
        for _ in range(9):
            self.clock.after(minutes=1)
            await self.store.saw(self.phone.id)
        self.assertEqual(self.writes, 1)

    async def test_flush_writes_what_is_only_in_memory_and_stop_does_it(self) -> None:
        await self.store.saw(self.phone.id)
        await self.store.flush()
        self.assertEqual(self.saved(self.phone.id).last_seen, NOW)
        self.assertEqual(self.writes, 1)
        await self.store.flush()  # nothing new: nothing written
        self.assertEqual(self.writes, 1)

    async def test_a_flush_keeps_a_change_made_in_between(self) -> None:
        await self.store.saw(self.phone.id)
        await self.store.change(self.phone.id, name="Kim's phone")
        await self.store.flush()
        saved = self.saved(self.phone.id)
        self.assertEqual((saved.name, saved.last_seen), ("Kim's phone", NOW))

    async def test_an_unpaired_device_is_forgotten(self) -> None:
        await self.store.saw(self.phone.id)
        await self.store.remove(self.phone.id)
        await self.store.flush()
        self.assertEqual(self.settings.current.phone_devices, ())
        self.assertIsNone(self.store.last_seen(self.phone))

    async def test_the_saved_time_counts_when_nothing_is_in_memory(self) -> None:
        saved = PairedPhone(
            id="b", name="Old", token_hash="h", profile_id=1, paired_at=NOW, last_seen=NOW
        )
        self.assertEqual(self.store.last_seen(saved), NOW)

    async def test_a_failing_save_never_breaks_the_request(self) -> None:
        await self.store.saw(self.phone.id)
        self.clock.after(minutes=11)

        async def broken(**_values: object) -> None:
            raise OSError("disk full")

        self.settings.update = broken  # type: ignore[assignment,method-assign]
        with self.assertLogs("app.services.phone.devices", logging.WARNING) as logs:
            await self.store.saw(self.phone.id)  # raises nothing
        self.assertEqual(self.store.last_seen(self.phone), self.clock.now)
        self.assertNotIn("disk full", "\n".join(logs.output))


def _phone_app(name: str | None) -> PhoneApp:
    return cast(PhoneApp, SimpleNamespace(refresh=_nothing, version_code=1, version_name=name))


async def _nothing() -> None:
    return None


class FactsCase(DevicesCase):
    """Over the real server on a free port."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.service.set_on(True)
        self.service.phone_app = _phone_app("0.18.0")
        self.service.desktop_version = lambda: "4.2.1"
        self.boss = await self.pair_with("Boss")  # the first device manages: it reads the list

    async def pair_with(self, name: str, **facts: Any) -> dict[str, Any]:
        code = json.loads(self.service.new_pairing_payload())["code"]
        status, body = await self.ask("POST", "/v1/pair", {"code": code, "name": name, **facts})
        self.assertEqual(status, 200)
        return body

    async def listing(self) -> dict[str, dict[str, Any]]:
        status, body = await self.ask("GET", "/v1/devices", token=self.boss["token"])
        self.assertEqual(status, 200)
        return {one["name"]: one for one in body["devices"]}


class PairingTests(FactsCase):
    async def test_a_device_says_its_kind_and_version_when_it_pairs(self) -> None:
        manager = await self.pair_with("Sam's phone", kind="foldable", app_version="0.17.2")
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("foldable", "0.17.2"))

    async def test_an_older_device_that_says_nothing_is_unknown(self) -> None:
        manager = await self.pair_with("Old app")
        row = (await self.listing())["Old app"]
        self.assertEqual((row["kind"], row["app_version"]), (None, None))
        self.assertFalse(row["update_waiting"])

    async def test_nonsense_never_stops_a_pairing_and_is_not_kept(self) -> None:
        await self.pair_with("Odd", kind="fridge", app_version="<script>")
        row = (await self.listing())["Odd"]
        self.assertEqual((row["kind"], row["app_version"]), (None, None))

    async def typed_tv(self, person: int | None) -> dict[str, Any]:
        code = (await self.invite(self.boss["token"], person))["code"]
        status, _ = await self.ask(
            "POST",
            "/v1/pair",
            {
                "invite_proof": device_proof(code, self.fingerprint()),
                "name": "Den TV",
                "kind": "tv",
                "app_version": "1.2.0",
            },
        )
        self.assertEqual(status, 200)
        return (await self.listing())["Den TV"]

    async def test_a_typed_invite_takes_the_facts_too(self) -> None:
        # made for a person who manages: a TV of theirs may name anybody (tv_people.may_become_a_tv)
        row = await self.typed_tv(self.profiles.current_id)
        self.assertEqual((row["kind"], row["app_version"]), ("tv", "1.2.0"))

    async def test_a_typed_invite_for_nobody_is_no_tv_but_keeps_its_version(self) -> None:
        # no person picked: a viewer's device, and a TV is only what a device says (stage 3, S1)
        row = await self.typed_tv(None)
        self.assertEqual((row["kind"], row["app_version"]), (None, "1.2.0"))


APP_HEADERS = {"X-Companion-Kind": "foldable", "X-Companion-Version": "4.2.0-nightwatch.167"}


class HelloTests(FactsCase):
    async def test_hello_says_the_pc_remembers_these_facts(self) -> None:
        manager = await self.pair_with("Sam's phone")
        _, hello = await self.ask("GET", "/v1/hello", token=manager["token"])
        self.assertIs(hello["device_facts"], True)

    async def test_hello_updates_the_facts_from_the_query(self) -> None:
        manager = await self.pair_with("Sam's phone", kind="phone", app_version="0.17.2")
        status, _ = await self.ask(
            "GET", "/v1/hello?kind=tablet&app_version=0.18.0", token=manager["token"]
        )
        self.assertEqual(status, 200)
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("tablet", "0.18.0"))

    async def test_hello_updates_the_facts_from_a_body_too(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.ask(
            "GET", "/v1/hello", {"kind": "pc", "app_version": "4.2.1"}, token=manager["token"]
        )
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("pc", "4.2.1"))

    async def test_hello_takes_the_facts_from_the_headers_the_apps_send(self) -> None:
        # Shaped as the apps send them (PcClient.kt, PcClientTest: the pair body holds the facts,
        # every later request, hello too, carries only these two headers, spelt like this).
        manager = await self.pair_with("Old pairing")  # paired by an app that said nothing
        status, _ = await self.ask(
            "GET", "/v1/hello", token=manager["token"], headers=APP_HEADERS
        )
        self.assertEqual(status, 200)
        row = (await self.listing())["Old pairing"]
        self.assertEqual((row["kind"], row["app_version"]), ("foldable", "4.2.0-nightwatch.167"))

    async def test_the_body_comes_first_then_the_query_then_the_headers(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.ask(
            "GET", "/v1/hello?kind=tablet&app_version=0.18.0",
            {"kind": "pc", "app_version": "4.2.1"}, token=manager["token"], headers=APP_HEADERS,
        )
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("pc", "4.2.1"))
        await self.ask(
            "GET", "/v1/hello?kind=tablet&app_version=0.18.0", token=manager["token"],
            headers=APP_HEADERS,
        )
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("tablet", "0.18.0"))

    async def test_headers_that_are_nonsense_keep_what_was_known(self) -> None:
        manager = await self.pair_with("Sam's phone", kind="phone", app_version="0.17.2")
        await self.ask(
            "GET", "/v1/hello", token=manager["token"],
            headers={"X-Companion-Kind": "watch", "X-Companion-Version": "a b<script>"},
        )
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("phone", "0.17.2"))

    async def test_a_pairing_without_facts_in_its_body_takes_the_headers(self) -> None:
        code = json.loads(self.service.new_pairing_payload())["code"]
        status, _ = await self.ask(
            "POST", "/v1/pair", {"code": code, "name": "Header pairing"}, headers=APP_HEADERS
        )
        self.assertEqual(status, 200)
        row = (await self.listing())["Header pairing"]
        self.assertEqual((row["kind"], row["app_version"]), ("foldable", "4.2.0-nightwatch.167"))

    async def test_a_plain_hello_keeps_what_was_known(self) -> None:
        manager = await self.pair_with("Sam's phone", kind="phone", app_version="0.17.2")
        await self.ask("GET", "/v1/hello", token=manager["token"])
        await self.ask("GET", "/v1/hello?kind=watch&app_version=a%20b", token=manager["token"])
        row = (await self.listing())["Sam's phone"]
        self.assertEqual((row["kind"], row["app_version"]), ("phone", "0.17.2"))


class ListingTests(FactsCase):
    async def test_last_seen_is_utc_and_moves_with_requests(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.ask("GET", "/v1/hello", token=manager["token"])
        row = (await self.listing())["Sam's phone"]
        seen = datetime.fromisoformat(row["last_seen"])
        self.assertEqual(seen.utcoffset(), timedelta(0))
        self.assertEqual(seen, self.clock.now)  # the service's clock (a test's own)

    async def test_a_device_never_seen_has_no_last_seen(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.settings.update(
            phone_devices=(
                *self.settings.current.phone_devices,
                PairedPhone(id="z", name="Quiet", token_hash="q", profile_id=1, paired_at=NOW),
            )
        )
        rows = await self.listing()
        self.assertIsNone(rows["Quiet"]["last_seen"])
        self.assertIsNone(rows["Quiet"]["kind"])

    async def test_this_pc_is_a_pc_even_when_it_paired_before_kinds_existed(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.settings.update(
            phone_devices=(
                *self.settings.current.phone_devices,
                PairedPhone(
                    id="pc", name="This PC", token_hash="p", profile_id=1, paired_at=NOW,
                    this_pc=True,
                ),
            )
        )
        rows = await self.listing()
        self.assertEqual(rows["This PC"]["kind"], "pc")

    async def test_the_change_route_answers_with_the_facts_too(self) -> None:
        manager = await self.pair_with("Sam's phone", kind="phone", app_version="0.17.2")
        await self.ask("GET", "/v1/hello", token=manager["token"])  # seen once
        status, body = await self.ask(
            "PATCH", f"/v1/devices/{manager['phone_id']}", {"name": "Sam"}, token=self.boss["token"]
        )
        self.assertEqual(status, 200)
        for key, value in (("kind", "phone"), ("app_version", "0.17.2"), ("update_waiting", True)):
            self.assertEqual(body[key], value)
        self.assertIsNotNone(body["last_seen"])


class UpdateWaitingTests(FactsCase):
    async def waiting(self, name: str) -> bool:
        return bool((await self.listing())[name]["update_waiting"])

    async def test_a_phone_with_an_older_app_than_the_pcs_waits(self) -> None:
        manager = await self.pair_with("Old", kind="phone", app_version="0.17.2")
        self.assertTrue(await self.waiting("Old"))

    async def test_the_same_or_a_newer_app_does_not(self) -> None:
        manager = await self.pair_with("Same", kind="tablet", app_version="0.18.0")
        self.assertFalse(await self.waiting("Same"))
        await self.ask("GET", "/v1/hello?app_version=0.19.0", token=manager["token"])
        self.assertFalse(await self.waiting("Same"))

    async def test_a_foldable_and_a_tablet_are_phone_apps_too(self) -> None:
        manager = await self.pair_with("Fold", kind="foldable", app_version="0.1.0")
        self.assertTrue(await self.waiting("Fold"))

    async def test_unknown_is_false(self) -> None:
        manager = await self.pair_with("No version", kind="phone")
        self.assertFalse(await self.waiting("No version"))
        self.service.phone_app = _phone_app(None)  # the PC holds no phone app
        other = await self.pair_with("Old", kind="phone", app_version="0.1.0")
        self.assertFalse(await self.waiting("Old"))
        self.service.phone_app = None
        self.assertFalse(await self.waiting("Old"))

    async def test_this_pc_waits_when_the_release_names_a_newer_desktop_app(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.settings.update(
            phone_devices=(
                *self.settings.current.phone_devices,
                PairedPhone(
                    id="pc", name="This PC", token_hash="p", profile_id=1, paired_at=NOW,
                    this_pc=True, kind="pc", app_version="4.2.0",
                ),
            )
        )
        self.assertTrue(await self.waiting("This PC"))
        self.service.desktop_version = lambda: "4.2.0"
        self.assertFalse(await self.waiting("This PC"))
        self.service.desktop_version = lambda: None  # no release file here
        self.assertFalse(await self.waiting("This PC"))
        self.service.desktop_version = None
        self.assertFalse(await self.waiting("This PC"))

    async def test_a_pc_that_is_not_this_one_is_never_compared_with_the_phone_app(self) -> None:
        manager = await self.pair_with("Desk", kind="pc", app_version="0.1.0")
        self.assertFalse(await self.waiting("Desk"))

    async def test_a_tv_waits_for_nothing(self) -> None:
        manager = await self.pair_with("Den TV", kind="tv", app_version="0.1.0")
        self.assertFalse(await self.waiting("Den TV"))


class StopTests(FactsCase):
    async def test_stopping_writes_when_a_device_was_last_seen(self) -> None:
        manager = await self.pair_with("Sam's phone")
        await self.ask("GET", "/v1/hello", token=manager["token"])
        self.assertIsNone(self.settings.current.phone_devices[-1].last_seen)  # only in memory
        await self.service.set_on(False)
        self.assertIsNotNone(self.settings.current.phone_devices[-1].last_seen)


class LogTests(FactsCase):
    async def test_the_logs_never_hold_a_name_a_version_or_a_time(self) -> None:
        with self.assertLogs("app", logging.DEBUG) as logs:
            manager = await self.pair_with("Sam's secret phone", kind="phone", app_version="7.7.7")
            await self.ask("GET", "/v1/hello?app_version=8.8.8", token=manager["token"])
            await self.ask(
                "GET", "/v1/hello", token=manager["token"],
                headers={"X-Companion-Kind": "tv", "X-Companion-Version": "9.9.9"},
            )
            await self.listing()
            await self.service.set_on(False)
            logging.getLogger("app").info("end")  # assertLogs needs one line at least
        text = "\n".join(logs.output)
        for secret in ("secret", "7.7.7", "8.8.8", "9.9.9", "foldable", NOW.year.__str__() + "-12-24"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
