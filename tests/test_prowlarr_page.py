"""The Prowlarr page and its words (2026-12-29): the offer when a page is opened (two refused tries, never waited for), a
count that survives a cut-off file and another spelling of the same address, the true sentence beside "Use the old one
again", an answer at once when AirGrabber's own can't start here, and Prowlarr's standing in a problem report.
Over fakes and MockTransport: never a real Prowlarr, and no test reads this PC."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

from app.models import ProwlarrState
from app.services import builtin_prowlarr as module
from app.services import problem_report
from app.services.builtin_prowlarr import (
    FOREIGN_DEAD_S,
    FOREIGN_REFUSED_S,
    MOVE_FILE,
    QUICK_GAP_S,
    QUICK_REST_S,
    BuiltInProwlarr,
)
from app.services.phone.search_sites import PhoneSearchSites
from app.services.phone.server import Request
from app.services.prowlarr_setup import ProwlarrSetupService
from tests.test_phone_search_sites import phone
from tests.test_prowlarr_use_own import KEY, OLD, UseOwnCase

LOGGER = "app.services.builtin_prowlarr"


class PageCase(UseOwnCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.old_address()
        self.setup = ProwlarrSetupService(self.http, self.settings, config_path=self.installed)
        self.setup.attach_builtin(self.service)
        self.sites = PhoneSearchSites(self.settings, mock.Mock(), self.setup, windows=lambda: True)

    async def quick(self, service: BuiltInProwlarr | None = None) -> None:
        """Let the look a page started finish."""
        service = service or self.service
        task = service._quick_task
        if task is not None:
            await task

    async def read(self) -> dict[str, Any]:
        """prowlarr-status as a phone asks for it (the look it starts runs beside it)."""
        handler = self.sites.routes()[("GET", "/v1/search-sites/prowlarr-status")]
        reply = await handler(Request("GET", "/v1/search-sites/prowlarr-status", {}, {}, phone(True)))
        return dict(reply.body)


class OpenedPageTests(PageCase):
    async def test_two_refused_tries_offer_it_with_an_empty_count(self) -> None:
        self.old_is("refused")
        first = await self.read()
        self.assertFalse(first["use_own"])  # the request answers with what is known
        await self.quick()
        self.assertIn(QUICK_GAP_S, self.naps)  # the second try came after the pause
        second = await self.read()
        self.assertTrue(second["use_own"])
        self.assertTrue(second["install_button"])
        self.assertTrue(self.service.offer)
        self.assertEqual(self.service._refused_s, 0.0)  # the stored count was not what said so
        self.assertFalse(self.state_file.exists())

    async def test_one_refusal_is_not_enough(self) -> None:
        self.github.ping_on[9696] = "refused"
        modes = iter(["refused", "ok"])
        real = self.service._look

        async def look(base: str) -> str:
            self.old_is(next(modes))
            return await real(base)

        with mock.patch.object(self.service, "_look", look):
            await self.read()
            await self.quick()
        self.assertFalse(self.service.offer)
        self.assertFalse((await self.read())["use_own"])

    async def test_a_slow_or_an_error_answer_is_not_a_refusal(self) -> None:
        for mode in ("slow", "error"):
            with self.subTest(mode):
                self.old_is(mode)
                await self.read()
                await self.quick()
                self.assertFalse(self.service.offer)
                self.clock.now += QUICK_REST_S + 1

    async def test_an_answer_takes_the_offer_away(self) -> None:
        self.old_is("refused")
        await self.read()
        await self.quick()
        self.assertTrue(self.service.offer)
        self.old_is("ok")
        self.clock.now += QUICK_REST_S + 1
        await self.read()
        await self.quick()
        self.assertFalse(self.service.offer)
        self.assertFalse((await self.read())["use_own"])

    async def test_the_loops_own_answer_takes_the_quick_offer_away(self) -> None:
        self.old_is("refused")
        await self.service._look_at_foreign()  # the loop has looked before (one refusal: no count to offer)
        await self.read()
        await self.quick()
        self.assertTrue(self.service.offer)
        self.old_is("ok")
        self.wall[0] += 120
        await self.service._look_at_foreign()
        self.assertFalse(self.service.offer)

    async def test_a_bad_answer_takes_the_quick_offer_away_too(self) -> None:
        self.old_is("refused")
        await self.read()
        await self.quick()
        self.assertTrue(self.service.offer)
        self.old_is("error")
        self.clock.now += QUICK_REST_S + 1
        await self.read()
        await self.quick()
        self.assertFalse(self.service.offer)

    async def test_another_computer_is_never_looked_at(self) -> None:
        await self.configure(prowlarr_url="http://192.168.1.50:9696")
        self.github.ping_ok = False
        for _ in range(3):
            await self.read()
            await self.quick()
            self.clock.now += QUICK_REST_S + 1
        self.assertFalse(self.service.offer)

    async def test_ten_reads_at_once_make_one_look_at_a_time(self) -> None:
        self.old_is("refused")
        looks = 0
        real = self.service._look

        async def look(base: str) -> str:
            nonlocal looks
            looks += 1
            return await real(base)

        with mock.patch.object(self.service, "_look", look):
            await asyncio.gather(*(self.read() for _ in range(10)))
            await self.quick()
        self.assertEqual(looks, 2)  # its two tries, not twenty
        self.clock.now += 1
        with mock.patch.object(self.service, "_look", look):
            await self.read()
            await self.quick()
        self.assertEqual(looks, 2)  # and none again straight after

    async def test_a_choice_made_between_the_two_tries_stops_the_second(self) -> None:
        self.old_is("refused")
        looks: list[str] = []
        real = self.service._look

        async def look(base: str) -> str:
            looks.append(base)
            return await real(base)

        async def change_meanwhile(seconds: float) -> None:
            await self.configure(prowlarr_url="http://192.168.1.50:9696")  # the person points it at another computer

        self.service._sleep = change_meanwhile
        with mock.patch.object(self.service, "_look", look):
            await self.read()
            await self.quick()
        self.assertEqual(len(looks), 1)
        self.assertFalse(self.service.offer)

    async def test_the_request_does_not_wait_for_the_look(self) -> None:
        gate = asyncio.Event()

        async def slow(base: str) -> str:
            await gate.wait()
            return "refused"

        with mock.patch.object(self.service, "_look", slow):
            body = await asyncio.wait_for(self.read(), 5)
            self.assertFalse(body["use_own"])
            self.assertFalse(self.service.offer)
            gate.set()
            await self.quick()

    async def test_the_click_still_looks_once_more_and_can_be_undone(self) -> None:
        self.old_is("refused")
        await self.read()
        await self.quick()
        self.assertTrue(await self.service.use_own())
        self.assertTrue(self.service.can_use_old)
        self.assertTrue(await self.service.use_old())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_the_click_after_an_answer_changes_nothing(self) -> None:
        self.old_is("refused")
        await self.read()
        await self.quick()
        self.old_is("ok")  # it came back between the page and the click
        self.assertFalse(await self.service.use_own())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_the_automatic_switch_is_not_sooner_because_of_it(self) -> None:
        self.old_is("refused")
        for _ in range(5):
            await self.read()
            await self.quick()
            self.clock.now += QUICK_REST_S + 1
        self.assertIsNone(self.service._dead_first)
        self.assertEqual(self.service._dead_s, 0.0)
        self.assertEqual(self.service._dead_hours, [])
        self.assertFalse(self.service._auto_due(self.wall[0] + 10 * 86400))
        self.assertFalse(self.settings.current.prowlarr_auto_switched)

    async def test_the_five_minutes_of_the_loop_still_offer_it(self) -> None:
        self.old_is("refused")
        await self.hours(self.service, FOREIGN_REFUSED_S + 120)
        self.assertTrue(self.service.offer)

    async def test_a_page_with_nothing_to_look_at_makes_no_task_noise(self) -> None:
        await self.configure(prowlarr_builtin=False)
        await self.read()
        await self.quick()
        self.assertFalse(self.service.offer)

    async def test_closing_ends_a_look_in_the_middle(self) -> None:
        gate = asyncio.Event()

        async def slow(base: str) -> str:
            await gate.wait()
            return "refused"

        with mock.patch.object(self.service, "_look", slow):
            await self.read()
            await self.settle()
            await self.service.aclose()
            await self.settle()
        task = self.service._quick_task
        assert task is not None
        self.assertTrue(task.cancelled() or task.done())

    async def test_the_offer_of_a_look_is_said_once_as_a_state(self) -> None:
        self.old_is("refused")
        with self.assertLogs(LOGGER, logging.INFO) as logs:
            await self.read()
            await self.quick()
        offered = [line for line in logs.output if "is offered" in line]
        self.assertEqual(len(offered), 1)
        for secret in ("127.0.0.1", "9696", KEY):
            self.assertNotIn(secret, "\n".join(logs.output))


class CountKeptTests(UseOwnCase):
    async def test_a_count_is_written_whole_through_a_part_file(self) -> None:
        await self.old_address()
        self.old_is("refused")
        written: list[tuple[str, str]] = []
        real = os.replace

        def replace(source: Any, target: Any) -> None:
            written.append((Path(source).name, Path(target).name))
            real(source, target)

        with mock.patch.object(os, "replace", replace):
            await self.service._look_at_foreign()
        self.assertEqual(written, [(module.FOREIGN_FILE + ".part", module.FOREIGN_FILE)])
        self.assertFalse((self.state_file.parent / (module.FOREIGN_FILE + ".part")).exists())
        self.assertIn("refused_s", json.loads(self.state_file.read_text(encoding="utf-8")))

    async def test_a_stop_in_the_middle_leaves_the_old_count(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 600)
        before = self.state_file.read_text(encoding="utf-8")

        def broken(source: Any, target: Any) -> None:
            raise OSError("stopped")

        with mock.patch.object(os, "replace", broken):
            await self.hours(self.service, 120)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before)

    async def test_a_cut_off_file_is_a_fresh_start_said_once_and_breaks_nothing(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 600)
        self.state_file.write_text(self.state_file.read_text(encoding="utf-8")[:40], encoding="utf-8")
        again = self.make()
        with self.assertLogs(LOGGER, logging.INFO) as logs:
            await again._look_at_foreign()
            await again._look_at_foreign()
        unreadable = [line for line in logs.output if "couldn't be read" in line]
        self.assertEqual(len(unreadable), 1)
        self.assertEqual(again._refused_s, 0.0)
        for secret in ("127.0.0.1", "9696", KEY):
            self.assertNotIn(secret, "\n".join(logs.output))
        await self.hours(again, FOREIGN_REFUSED_S + 120)
        self.assertTrue(again.offer)  # and it counts again from there

    async def test_no_file_at_all_is_silent(self) -> None:
        await self.old_address()
        with self.assertNoLogs(LOGGER, logging.INFO):
            await self.service._ensure_counts()

    async def test_what_the_move_file_holds_is_not_lost_to_a_write_made_before_it_was_read(self) -> None:
        # the loop's switch after a day writes it before `_tend_move` has read it
        (self.paths.root / MOVE_FILE).write_text(json.dumps({"never": True, "ours_seen": True, "next": 5.0, "reason": "chose"}), encoding="utf-8")
        again = self.make()
        await again._auto_switch()
        held = json.loads((self.paths.root / MOVE_FILE).read_text(encoding="utf-8"))
        self.assertEqual((held["never"], held["ours_seen"], held["how"]), (True, True, "day"))

    async def test_an_address_the_person_types_keeps_what_the_move_file_held(self) -> None:
        (self.paths.root / MOVE_FILE).write_text(json.dumps({"ours_seen": True, "next": 5.0, "reason": "x", "how": "day"}), encoding="utf-8")
        again = self.make()
        await again._settings.update(prowlarr_own_only=True, prowlarr_url="http://127.0.0.1:9696", prowlarr_api_key=KEY)
        await again._end_choice_if_overridden()
        held = json.loads((self.paths.root / MOVE_FILE).read_text(encoding="utf-8"))
        self.assertEqual((held["never"], held["ours_seen"], held["how"], held["next"]), (True, True, "day", 5.0))

    async def test_the_move_file_is_written_whole_too(self) -> None:
        written: list[str] = []
        real = os.replace
        def replace(source: Any, target: Any) -> None:
            written.append(Path(target).name)
            real(source, target)

        with mock.patch.object(os, "replace", replace):
            await self.service._save_move()
        self.assertEqual(written, [MOVE_FILE])


class SameAddressTests(UseOwnCase):
    async def counted(self, address: str, mode: str = "refused") -> float:
        await self.configure(prowlarr_url=address, prowlarr_api_key=KEY)
        self.old_is(mode)
        await self.hours(self.service, 300)
        return self.service._refused_s

    async def test_the_same_dead_address_written_another_way_keeps_its_count(self) -> None:
        first = await self.counted(OLD)
        self.assertGreater(first, 0)
        for spelling in ("http://localhost:9696", "http://LOCALHOST:9696/", "http://127.0.0.1:9696/", "http://[::1]:9696"):
            with self.subTest(spelling):
                await self.configure(prowlarr_url=spelling)
                await self.service._look_at_foreign()
                self.assertGreater(self.service._refused_s, 0.0)
                self.assertGreaterEqual(self.service._refused_s, first)
                first = self.service._refused_s
                self.wall[0] += 60

    async def test_the_same_address_typed_again_keeps_it(self) -> None:
        first = await self.counted(OLD)
        await self.configure(prowlarr_url=OLD)
        await self.hours(self.service, 120)
        self.assertGreater(self.service._refused_s, first)

    async def test_another_port_or_host_starts_again(self) -> None:
        await self.counted(OLD)
        for other in ("http://127.0.0.1:9697", "http://localhost:9696/prowlarr", "https://127.0.0.1:9696"):
            with self.subTest(other):
                await self.configure(prowlarr_url=other)
                self.service._probed_at = None
                await self.service._look_at_foreign()
                self.assertEqual(self.service._refused_s, 0.0)
                await self.configure(prowlarr_url=OLD)

    async def test_the_look_still_goes_to_the_address_as_it_is_written(self) -> None:
        await self.configure(prowlarr_url="http://localhost:9696", prowlarr_api_key=KEY)
        seen: list[str] = []
        real = self.service._look

        async def look(base: str) -> str:
            seen.append(base)
            return await real(base)

        with mock.patch.object(self.service, "_look", look):
            await self.service._look_at_foreign()
        self.assertEqual(seen, ["http://localhost:9696"])

    async def test_the_key_of_the_place(self) -> None:
        same = module._same_place
        self.assertEqual(same("http://localhost:9696"), same("http://127.0.0.1:9696/"))
        self.assertEqual(same("http://127.0.0.1:80"), same("http://localhost"))
        self.assertNotEqual(same("http://127.0.0.1:9696"), same("http://127.0.0.1:9697"))
        self.assertNotEqual(same("http://10.0.0.5:9696"), same("http://10.0.0.6:9696"))
        self.assertEqual(same("not a url"), same("not a url/"))


class UseOldNoteTests(PageCase):
    async def test_the_sentence_fits_how_ours_came_to_be_in_use(self) -> None:
        # a click
        self.old_is("refused")
        await self.read()
        await self.quick()
        await self.service.use_own()
        body = await self.read()
        self.assertTrue(body["use_old"])
        self.assertEqual(body["use_old_note"], "AirGrabber uses its own Prowlarr, as you chose. Your old one is left as it is.")
        await self.service.use_old()
        self.assertNotIn("use_old_note", await self.read())

    async def test_after_the_day_it_is_the_sentence_of_the_notice(self) -> None:
        await self.configure(prowlarr_previous_url=OLD, prowlarr_own_only=True, prowlarr_auto_switched=True)
        await self.service._ensure_move()
        self.service._how = "day"
        await self.service._save_move()
        body = await self.read()
        self.assertEqual(body["use_old_note"], "Your old Prowlarr stopped answering, so AirGrabber now uses its own.")

    async def test_after_a_move_it_is_the_sentence_of_the_move_and_survives_a_restart(self) -> None:
        await self.configure(prowlarr_own_only=True, prowlarr_auto_switched=True, prowlarr_previous_url=OLD)
        await self.service._ensure_move()
        self.service._how = "moved"
        await self.service._save_move()
        again = self.make()
        self.assertEqual(again.use_old_note, "AirGrabber now uses its own Prowlarr. Your old one is still on this PC.")

    async def test_nothing_without_a_way_back(self) -> None:
        self.assertEqual(self.service.use_old_note, "")
        self.assertNotIn("use_old_note", await self.read())

    async def test_a_state_from_before_says_the_day_sentence(self) -> None:
        await self.configure(prowlarr_own_only=True, prowlarr_auto_switched=True)
        self.assertTrue(self.service.can_use_old)
        self.assertEqual(self.service.use_old_note, "Your old Prowlarr stopped answering, so AirGrabber now uses its own.")

    async def test_the_window_shows_the_same_sentence(self) -> None:
        from app.ui.prowlarr_panel import prowlarr_look

        await self.configure(prowlarr_own_only=True, prowlarr_auto_switched=True)
        await self.service._ensure_move()
        self.service._how = "moved"
        status = await self.setup.status()
        self.assertTrue(prowlarr_look(status).use_old_button)
        self.assertEqual(prowlarr_look(status).use_old_note, self.service.use_old_note)
        self.assertIn("still on this PC", prowlarr_look(status).use_old_note)


class OwnProblemTests(PageCase):
    @staticmethod
    def jumping_clock() -> Any:
        """A clock that runs a quarter of an hour at every look: a wait that wasn't cut short would end at once, not hang."""
        now = [0.0]

        def clock() -> float:
            now[0] += 1000.0
            return now[0]

        return clock

    async def test_the_click_says_at_once_when_this_pc_passes_its_work_on(self) -> None:
        self.old_is("refused")
        await self.read()
        await self.quick()
        self.assertTrue(self.service.offer)
        await self.configure(client_only=True)
        self.assertEqual(self.setup.own_problem(), "This PC passes its work on to another computer, so AirGrabber's own Prowlarr isn't started here.")
        self.assertFalse(await self.service.use_own())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)  # nothing changed
        handler = self.sites.routes()[("POST", "/v1/search-sites/prowlarr-use-own")]
        reply = await handler(Request("POST", "/v1/search-sites/prowlarr-use-own", {}, {}, phone(True)))
        self.assertEqual(reply.status, 409)
        self.assertIn("passes its work on", json.dumps(reply.body))
        self.assertNotIn("answering again", json.dumps(reply.body))

    async def test_no_build_for_this_system(self) -> None:
        with mock.patch.object(BuiltInProwlarr, "available", new_callable=mock.PropertyMock, return_value=False):
            self.assertEqual(self.service.own_cannot(), "not_available")
            self.assertIn("isn't available for this system", self.setup.own_problem())
            self.assertIsNone(self.service._blocker())  # so nothing is offered that can't be done
            self.service._offered = True
            self.assertFalse(await self.service.use_own())

    async def test_the_other_reason_is_the_old_sentence(self) -> None:
        self.assertEqual(self.setup.own_problem(), "")
        handler = self.sites.routes()[("POST", "/v1/search-sites/prowlarr-use-own")]
        reply = await handler(Request("POST", "/v1/search-sites/prowlarr-use-own", {}, {}, phone(True)))
        self.assertEqual(reply.status, 409)
        self.assertIn("answering again", json.dumps(reply.body))

    async def test_install_says_at_once_why_it_will_not_start(self) -> None:
        for values, word, text in (
            ({"client_only": True}, "client_only", "passes its work on"),
        ):
            with self.subTest(word):
                await self.configure(prowlarr_url="", prowlarr_api_key="", **values)
                waited: list[float] = []

                async def nap(seconds: float) -> None:
                    waited.append(seconds)

                self.setup._sleep = nap
                self.setup._clock = self.jumping_clock()
                self.assertFalse(await self.setup.install())
                self.assertEqual(waited, [])  # no fifteen minutes of "Setting up Prowlarr…"
                self.assertIn(text, self.setup.install_problem)

    async def test_install_with_its_own_switched_off_is_no_reason_it_switches_it_on(self) -> None:
        await self.configure(prowlarr_url="", prowlarr_api_key="", prowlarr_builtin=False)
        started: list[bool] = []

        async def fake(report: Any) -> bool:
            started.append(self.settings.current.prowlarr_builtin)
            return True

        with mock.patch.object(self.setup, "_install_builtin", fake):
            self.assertTrue(await self.setup.install())
        self.assertEqual(started, [False])  # not refused; `_install_builtin` switches it on (`enable`)
        self.assertEqual(self.setup.install_problem, "")

    async def test_install_beside_a_prowlarr_that_answers(self) -> None:
        self.old_is("ok")
        self.assertTrue(self.service.foreign())
        waited: list[float] = []

        async def nap(seconds: float) -> None:
            waited.append(seconds)

        self.setup._sleep = nap
        self.setup._clock = self.jumping_clock()
        self.assertFalse(await self.setup.install())
        self.assertEqual(waited, [])
        self.assertIn("Another Prowlarr is in use", self.setup.install_problem)

    async def test_the_phone_panel_and_the_next_install_clear_it(self) -> None:
        await self.configure(prowlarr_url="", prowlarr_api_key="", client_only=True)
        self.setup._sleep = mock.AsyncMock()
        self.setup._clock = self.jumping_clock()
        await self.sites._run_install()
        body = await self.read()
        self.assertIn("passes its work on", body["text"])
        self.assertTrue(body["install_failed"])
        await self.configure(client_only=False)
        self.setup._install_problem = ""
        self.assertEqual(self.setup.install_problem, "")


class ReportFactsTests(UseOwnCase):
    def facts(self, service: BuiltInProwlarr | None = None) -> dict[str, str]:
        lines = (service or self.service).report_facts()
        return dict(line.split(": ", 1) for line in lines)

    async def test_ours_in_use(self) -> None:
        await self.configure(prowlarr_url="", prowlarr_api_key="", prowlarr_own_only=True)
        facts = self.facts()
        self.assertEqual(facts["Prowlarr"], "own")
        self.assertEqual(facts["Own Prowlarr offered"], "no")
        self.assertNotIn("Own Prowlarr not used because", facts)
        self.assertEqual(facts["Background work here"], "yes")

    async def test_another_computer(self) -> None:
        await self.configure(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        facts = self.facts()
        self.assertEqual(facts["Prowlarr"], "other_computer")
        self.assertEqual(facts["Own Prowlarr not used because"], "other_computer")

    async def test_another_one_that_answers_that_is_silent_and_that_is_not_known_yet(self) -> None:
        await self.old_address()
        self.assertEqual(self.facts()["Prowlarr"], "other_unknown")
        self.old_is("ok")
        await self.service._look_at_foreign()
        self.assertEqual(self.facts()["Prowlarr"], "other_answers")
        self.assertNotIn("Silent for", self.facts())
        self.old_is("refused")
        self.service._probed_at = None
        await self.service._look_at_foreign()
        self.wall[0] += 7 * 60
        facts = self.facts()
        self.assertEqual(facts["Prowlarr"], "other_silent")
        self.assertEqual(facts["Silent for"], "7 min")

    async def test_offered_and_the_reason_ours_is_not_used(self) -> None:
        await self.old_address()
        self.service._mover = mock.Mock()
        self.old_is("refused")
        await self.hours(self.service, FOREIGN_REFUSED_S + 120)
        facts = self.facts()
        self.assertEqual(facts["Own Prowlarr offered"], "yes")
        self.assertEqual(facts["Own Prowlarr not used because"], "waiting")

    async def test_the_words_of_each_reason(self) -> None:
        await self.old_address()
        self.service._mover = mock.Mock()
        cases: list[tuple[dict[str, Any], str, str]] = [
            ({"client_only": True}, "client_only", "no"),
            ({"prowlarr_builtin": False}, "builtin_off", "yes"),
            ({"disabled_indexers": ("prowlarr",)}, "search_off", "yes"),
            ({"prowlarr_auto_switched": True}, "went_back", "yes"),
        ]
        for values, word, background in cases:
            with self.subTest(word):
                await self.configure(client_only=False, prowlarr_builtin=True, disabled_indexers=(), prowlarr_auto_switched=False)
                await self.configure(**values)
                facts = self.facts()
                self.assertEqual(facts["Own Prowlarr not used because"], word)
                self.assertEqual(facts["Background work here"], background)
        await self.configure(client_only=False, prowlarr_builtin=True, disabled_indexers=(), prowlarr_auto_switched=False)
        with mock.patch.object(module, "in_image", return_value=True):
            self.assertEqual(self.facts()["Own Prowlarr not used because"], "image")
        with mock.patch.object(BuiltInProwlarr, "available", new_callable=mock.PropertyMock, return_value=False):
            self.assertEqual(self.facts()["Own Prowlarr not used because"], "not_available")

    async def test_nothing_connected_and_off(self) -> None:
        await self.configure(prowlarr_url="", prowlarr_api_key="")
        facts = self.facts()
        self.assertEqual(facts["Prowlarr"], "off")

    async def test_a_working_one_that_was_left_alone_says_what_it_held(self) -> None:
        await self.old_address()
        self.service._move_reason = "own_sites"
        self.service._mover = mock.Mock()
        self.assertEqual(self.facts()["Own Prowlarr not used because"], "own_sites")

    async def test_no_address_port_key_site_or_path(self) -> None:
        await self.old_address()
        self.install_config()
        text = "\n".join(self.service.report_facts())
        for secret in ("127.0.0.1", "9696", KEY, "http", str(self.paths.root), "Knaben"):
            self.assertNotIn(secret, text)

    async def test_it_never_breaks_a_report_and_asks_nobody(self) -> None:
        await self.old_address()
        before = len(self.github.requests) if hasattr(self.github, "requests") else 0
        self.service.report_facts()
        if hasattr(self.github, "requests"):
            self.assertEqual(len(self.github.requests), before)
        with mock.patch.object(self.service, "_report_lines", side_effect=RuntimeError("boom")):
            self.assertEqual(self.service.report_facts(), ())

    async def test_the_report_holds_the_lines(self) -> None:
        await self.old_address()
        extras = problem_report.gather_extras(
            Path(tempfile.mkdtemp()) / "logs",
            environ={},
            facts=lambda _install: ("Beam engine: ok",),
            live=self.service.report_facts,
        )
        self.assertEqual(extras.facts[0], "Beam engine: ok")
        self.assertTrue(any(line.startswith("Prowlarr: ") for line in extras.facts))
        self.assertTrue(any(line.startswith("Background work here: ") for line in extras.facts))

    async def test_a_live_part_that_fails_leaves_the_report_whole(self) -> None:
        def broken() -> tuple[str, ...]:
            raise RuntimeError("boom")

        extras = problem_report.gather_extras(
            Path(tempfile.mkdtemp()) / "logs", environ={}, facts=lambda _install: ("Beam engine: ok",), live=broken
        )
        self.assertEqual(extras.facts, ("Beam engine: ok",))

    async def test_services_hand_the_provider_over(self) -> None:
        from app.config import AppPaths
        from app.services import Services

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(httpx.AsyncClient, "send", side_effect=AssertionError("no network calls"))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(problem_report.set_live_facts, problem_report._live_facts)
        services = await Services.create(AppPaths(Path(tmp.name)))
        self.assertEqual(problem_report._live_facts, services.builtin_prowlarr.report_facts)
        await services.aclose()


if __name__ == "__main__":
    unittest.main()
