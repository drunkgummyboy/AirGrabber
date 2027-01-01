"""A Prowlarr on this PC that no longer answers no longer blocks AirGrabber's own: after about
five minutes in which every try was refused (or an hour of not answering well, counted across
tries) the person is offered "Use AirGrabber's own", a lasting choice of this PC
(`Settings.prowlarr_own_only`) that the old address, the old key and an installed Prowlarr's
config.xml no longer override, and that "Use the old one again" takes back. Over fakes and
MockTransport."""

from __future__ import annotations

import asyncio
import contextlib
import json
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from app.services.builtin_prowlarr import (
    AUTO_DEAD_S,
    AUTO_PROVE_S,
    FOREIGN_DEAD_S,
    FOREIGN_FILE,
    FOREIGN_REFUSED_S,
    BuiltInProwlarr,
)
from app.services.prowlarr_setup import ProwlarrSetupService
from tests.test_builtin_prowlarr import ServiceCase

KEY = "0123456789abcdef0123456789abcdef"
OLD = "http://127.0.0.1:9696"
CONFIG = f"<Config><ApiKey>{KEY}</ApiKey><Port>9696</Port><BindAddress>127.0.0.1</BindAddress></Config>"


class UseOwnCase(ServiceCase):
    async def asyncSetUp(self) -> None:
        self.wall = [5_000_000.0]
        self.said: list[str] = []  # what the person was told
        await super().asyncSetUp()

    def make(self, files: Any = None, **settings: Any) -> BuiltInProwlarr:
        service = super().make(files, **settings)
        service._wall = lambda: self.wall[0]
        service._announce = self.said.append
        return service

    def install_config(self) -> None:
        """An installed Prowlarr's config.xml where the installer leaves it."""
        self.installed.parent.mkdir(parents=True, exist_ok=True)
        self.installed.write_text(CONFIG, encoding="utf-8")

    async def old_address(self) -> None:
        await self.configure(prowlarr_url=OLD, prowlarr_api_key=KEY)

    def old_is(self, mode: str) -> None:
        """What the other Prowlarr's /ping does: ok, refused, error (an error page) or slow."""
        self.github.ping_on[9696] = mode

    async def hours(self, service: BuiltInProwlarr, seconds: float, step: float = 60.0) -> None:
        """Look at the other Prowlarr every `step` seconds for `seconds`."""
        for _ in range(int(seconds // step) + 1):
            await service._look_at_foreign()
            self.wall[0] += step

    @property
    def state_file(self) -> Path:
        return self.paths.root / FOREIGN_FILE


class OfferTests(UseOwnCase):
    async def test_an_address_that_answers_badly_is_offered_after_an_hour(self) -> None:
        await self.old_address()
        self.old_is("error")  # connected, but an error page: the hour's rule, not the five minutes'
        await self.hours(self.service, FOREIGN_DEAD_S - 600)
        self.assertFalse(self.service.offer)
        await self.hours(self.service, 900)
        self.assertTrue(self.service.offer)

    async def test_an_answering_one_is_never_offered(self) -> None:
        await self.old_address()
        await self.hours(self.service, 3 * FOREIGN_DEAD_S)
        self.assertFalse(self.service.offer)

    async def test_an_answer_starts_the_count_again(self) -> None:
        await self.old_address()
        self.old_is("error")
        await self.hours(self.service, FOREIGN_DEAD_S - 300)
        self.old_is("ok")
        await self.hours(self.service, 120)
        self.old_is("error")
        await self.hours(self.service, 900)
        self.assertFalse(self.service.offer)

    async def test_one_on_another_computer_is_never_offered(self) -> None:
        await self.configure(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        self.github.ping_ok = False
        await self.hours(self.service, 2 * FOREIGN_DEAD_S)
        self.assertFalse(self.service.offer)

    async def test_a_pc_that_was_off_does_not_count(self) -> None:
        await self.old_address()
        self.old_is("error")
        await self.hours(self.service, 1200)
        self.wall[0] += 10 * FOREIGN_DEAD_S  # switched off for ten hours
        await self.hours(self.service, 600)
        self.assertFalse(self.service.offer)

    async def test_the_count_goes_on_after_a_restart(self) -> None:
        await self.old_address()
        self.old_is("error")
        await self.hours(self.service, 2400)
        self.assertTrue(self.state_file.is_file())
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        await self.hours(again, FOREIGN_DEAD_S - 2400 + 120)
        self.assertTrue(again.offer)

    async def test_the_count_is_about_one_address_and_names_none(self) -> None:
        await self.old_address()
        self.github.ping_ok = False
        await self.hours(self.service, 600)
        text = self.state_file.read_text(encoding="utf-8")
        self.assertEqual(set(json.loads(text)), {"for", "dead_s", "at", "first", "hours", "pending", "kind", "refused_s", "refused_last"})
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn(KEY, text)

    async def test_a_key_with_no_address_that_nothing_installed_answers_is_offered_at_once(self) -> None:
        await self.configure(prowlarr_api_key=KEY)
        await self.service._look_at_foreign()
        self.assertTrue(self.service.offer)

    async def test_an_installed_one_that_does_not_answer_is_offered_too(self) -> None:
        self.install_config()  # nothing in Settings: its config.xml alone makes it win
        self.assertTrue(self.service.foreign())
        self.github.ping_ok = False
        await self.hours(self.service, FOREIGN_DEAD_S + 120)
        self.assertTrue(self.service.offer)

    async def test_nothing_is_offered_when_the_person_has_no_wish_for_its_own(self) -> None:
        await self.old_address()
        await self.configure(prowlarr_builtin=False)  # install.ps1 -NoProwlarr
        self.github.ping_ok = False
        await self.hours(self.service, 2 * FOREIGN_DEAD_S)
        self.assertFalse(self.service.offer)

    async def test_its_own_address_is_never_the_blocker(self) -> None:
        await self.service._reconcile()
        await self.settle()
        own = self.service.local()
        assert own is not None
        await self.configure(prowlarr_url=own.base_url, prowlarr_api_key=own.api_key)
        self.github.ping_ok = False
        await self.hours(self.service, 2 * FOREIGN_DEAD_S)
        self.assertFalse(self.service.offer)


class ShortOfferTests(UseOwnCase):
    """Every try refused for about five minutes (FOREIGN_REFUSED_S): the offer comes, not after an hour."""

    async def test_five_minutes_of_refused_tries_offer_its_own_everywhere(self) -> None:
        await self.old_address()
        self.old_is("refused")
        setup = ProwlarrSetupService(self.http, self.settings, config_path=self.installed)
        setup.attach_builtin(self.service)
        await self.hours(self.service, FOREIGN_REFUSED_S)
        self.assertTrue(self.service.offer)
        self.assertTrue(setup.offered)  # the older apps' "Install Prowlarr" shows through this
        self.assertTrue((await setup.status()).use_own)

    async def test_four_minutes_do_not(self) -> None:
        await self.old_address()
        self.old_is("refused")
        setup = ProwlarrSetupService(self.http, self.settings, config_path=self.installed)
        setup.attach_builtin(self.service)
        await self.hours(self.service, FOREIGN_REFUSED_S - 60)
        self.assertFalse(self.service.offer)
        self.assertFalse(setup.offered)
        self.assertFalse((await setup.status()).use_own)

    async def test_a_slow_answer_or_an_error_page_is_not_a_refusal(self) -> None:
        for mode in ("slow", "error"):
            with self.subTest(mode=mode):
                self.wall[0] += 100 * FOREIGN_DEAD_S
                self.state_file.unlink(missing_ok=True)  # the last mode's count is not this one's
                service = self.make()
                self.addAsyncCleanup(service.aclose)
                await self.old_address()
                self.old_is(mode)
                await self.hours(service, 40 * 60)  # the hour's rule still has 20 minutes to go
                self.assertFalse(service.offer)

    async def test_an_answer_starts_the_five_minutes_again(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 240)
        self.old_is("ok")
        await self.hours(self.service, 60)
        self.old_is("refused")
        await self.hours(self.service, 240)
        self.assertFalse(self.service.offer)

    async def test_an_error_page_in_between_starts_the_five_minutes_again_too(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 240)
        self.old_is("error")
        await self.hours(self.service, 60)
        self.old_is("refused")
        await self.hours(self.service, 240)
        self.assertFalse(self.service.offer)

    async def test_a_prowlarr_that_starts_slowly_with_windows_is_never_offered_away(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 4 * 60)  # Windows is still starting it
        self.old_is("ok")
        await self.hours(self.service, 2 * FOREIGN_DEAD_S)
        self.assertFalse(self.service.offer)
        self.assertFalse(self.settings.current.prowlarr_own_only)

    async def test_a_restart_within_three_minutes_keeps_the_count(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 180)
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        await self.hours(again, 60)  # the restart took one minute: 180 + 60 + 60 seconds of refusals
        self.assertTrue(again.offer)

    async def test_a_gap_of_more_than_three_minutes_is_not_counted(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 180)
        self.wall[0] += 3600  # the PC was off for an hour
        await self.hours(self.service, 60)  # the next tries: two, not an hour of them
        self.assertFalse(self.service.offer)
        await self.hours(self.service, 240)
        self.assertTrue(self.service.offer)

    async def test_another_address_starts_the_five_minutes_again(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 240)
        self.github.ping_on[9697] = "refused"
        await self.configure(prowlarr_url="http://127.0.0.1:9697")  # a different one on this PC
        await self.hours(self.service, 60)
        self.assertFalse(self.service.offer)  # nothing of the old address's count is carried over
        await self.hours(self.service, 240)
        self.assertTrue(self.service.offer)

    async def test_it_comes_back_the_other_runs_again_and_the_offer_goes(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, FOREIGN_REFUSED_S)
        self.assertTrue(self.service.offer)
        self.old_is("ok")
        await self.service._look_at_foreign()
        self.assertFalse(self.service.offer)

    async def test_one_on_another_computer_or_none_to_run_is_never_offered(self) -> None:
        await self.configure(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        self.github.ping_ok = False
        await self.hours(self.service, 3600)
        self.assertFalse(self.service.offer)
        await self.configure(prowlarr_url=OLD, prowlarr_builtin=False)
        self.old_is("refused")
        await self.hours(self.service, 3600)
        self.assertFalse(self.service.offer)

    async def test_nothing_is_switched_by_itself_before_a_day(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, 6 * 3600)
        self.assertTrue(self.service.offer)
        current = self.settings.current
        self.assertEqual(current.prowlarr_url, OLD)
        self.assertFalse(current.prowlarr_own_only or current.prowlarr_auto_switched)
        self.assertFalse(self.service.wanted())

    async def test_the_click_looks_once_more(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, FOREIGN_REFUSED_S)
        self.old_is("error")  # it came back (badly) just now: an answer
        self.assertFalse(await self.service.use_own())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.service.offer)
        self.assertFalse(self.settings.current.prowlarr_own_only)

    async def test_the_click_on_the_hours_offer_goes_through_while_it_answers_badly(self) -> None:
        await self.old_address()
        self.old_is("error")
        await self.hours(self.service, FOREIGN_DEAD_S + 120)
        self.assertTrue(self.service.offer)
        self.assertTrue(await self.service.use_own())

    async def test_the_offer_is_said_once_when_it_starts_and_once_when_it_ends_and_names_nothing(self) -> None:
        await self.old_address()
        self.old_is("refused")
        with self.assertLogs("app.services.builtin_prowlarr", "INFO") as logs:
            await self.hours(self.service, 3 * FOREIGN_REFUSED_S)  # long past the five minutes
            self.old_is("ok")
            await self.service._look_at_foreign()
            await self.service._look_at_foreign()
        offer = [line for line in logs.output if "offer" in line.lower()]
        self.assertEqual(len(offer), 2, logs.output)
        self.assertTrue(offer[0].count("is offered") and "no longer" in offer[1])
        text = "\n".join(logs.output)
        for secret in ("127.0.0.1", "9696", KEY):
            self.assertNotIn(secret, text)


class ClickIsUndoableTests(UseOwnCase):
    """The click keeps the old address and key, so "Use the old one again" works after it too."""

    async def offered(self) -> None:
        self.install_config()
        await self.old_address()
        self.old_is("refused")
        await self.hours(self.service, FOREIGN_REFUSED_S)
        self.assertTrue(self.service.offer)

    async def test_the_click_keeps_the_old_address_and_key_and_is_not_the_automatic_switch(self) -> None:
        await self.offered()
        self.assertFalse(self.service.can_use_old)
        self.assertTrue(await self.service.use_own())
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), ("", ""))
        self.assertEqual((current.prowlarr_previous_url, current.prowlarr_previous_key.get_secret_value()), (OLD, KEY))
        self.assertFalse(current.prowlarr_auto_switched)  # a click is not the one automatic switch
        self.assertTrue(self.service.can_use_old)
        self.assertNotIn(KEY, repr(current))

    async def test_use_the_old_one_again_after_a_click(self) -> None:
        await self.offered()
        await self.service.use_own()
        self.assertTrue(await self.service.use_old())
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), (OLD, KEY))
        self.assertFalse(current.prowlarr_own_only)
        self.assertEqual((current.prowlarr_previous_url, current.prowlarr_previous_key.get_secret_value()), ("", ""))
        self.assertFalse(self.service.can_use_old)
        self.assertFalse(await self.service.use_old())  # nothing left to go back to
        self.assertFalse(self.service.wanted())  # the old one wins again

    async def test_the_person_who_went_back_is_not_switched_by_itself_after_a_day(self) -> None:
        await self.offered()
        await self.service.use_own()
        await self.service.use_old()
        self.wall[0] += 100 * 3600
        for _ in range(3 * 24 * 2 + 1):
            await self.service._look_at_foreign()
            self.wall[0] += 1800
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_own_only)

    async def test_with_only_an_installed_config_the_way_back_works_too(self) -> None:
        self.install_config()  # nothing in Settings: its config.xml alone wins
        self.old_is("refused")
        await self.hours(self.service, FOREIGN_REFUSED_S)
        self.assertTrue(await self.service.use_own())
        self.assertTrue(self.service.can_use_old)
        self.assertFalse(self.service.foreign())
        self.assertTrue(await self.service.use_old())
        self.assertTrue(self.service.foreign())  # the installed one wins again
        self.assertFalse(self.service.can_use_old)

    async def test_the_way_back_is_still_there_after_a_restart(self) -> None:
        await self.offered()
        await self.service.use_own()
        restarted = self.make()
        self.addAsyncCleanup(restarted.aclose)
        self.assertTrue(restarted.can_use_old)
        self.assertTrue(await restarted.use_old())

    async def test_an_address_the_person_types_ends_the_way_back(self) -> None:
        await self.offered()
        await self.service.use_own()
        await self.configure(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        await self.service._end_choice_if_overridden()
        current = self.settings.current
        self.assertFalse(current.prowlarr_own_only)
        self.assertFalse(current.prowlarr_own_by_click)
        self.assertFalse(self.service.can_use_old)
        self.assertEqual((current.prowlarr_previous_url, current.prowlarr_previous_key.get_secret_value()), ("", ""))

    async def test_ours_chosen_with_install_or_by_itself_is_not_a_click(self) -> None:
        self.install_config()
        await self.service.switch_to_own()  # what Install does
        self.assertFalse(self.settings.current.prowlarr_own_by_click)
        self.assertFalse(self.service.can_use_old)

    async def test_the_way_back_through_the_apps_status(self) -> None:
        await self.offered()
        setup = ProwlarrSetupService(self.http, self.settings, config_path=self.installed)
        setup.attach_builtin(self.service)
        self.assertTrue(await setup.use_own())
        status = await setup.status()
        self.assertTrue(status.use_old)
        self.assertFalse(status.use_own)
        self.assertTrue(await setup.use_old())
        self.assertFalse((await setup.status()).use_old)


class SwitchTests(UseOwnCase):
    async def test_a_click_clears_the_old_address_and_ours_is_wanted_for_good(self) -> None:
        self.install_config()
        await self.old_address()
        self.github.ping_ok = False
        await self.hours(self.service, FOREIGN_DEAD_S + 120)
        self.assertFalse(self.service.wanted())
        self.assertTrue(await self.service.use_own())
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), ("", ""))
        self.assertTrue(current.prowlarr_own_only)
        self.assertTrue(self.service.wanted())
        self.assertFalse(self.service.offer)
        restarted = self.make()  # a restart reads the same settings, the same config.xml
        self.addAsyncCleanup(restarted.aclose)
        self.assertTrue(restarted.wanted())
        self.assertTrue(self.installed.is_file())  # the installed one is left as it was
        self.assertEqual(self.installed.read_text(encoding="utf-8"), CONFIG)

    async def test_the_same_when_the_program_is_gone_and_only_its_config_is_left(self) -> None:
        self.install_config()  # Settings empty: uninstalled, its data left behind
        self.github.ping_ok = False
        await self.hours(self.service, FOREIGN_DEAD_S + 120)
        self.assertTrue(await self.service.use_own())
        self.assertTrue(self.service.wanted())
        self.assertFalse(self.service.foreign())

    async def test_a_click_on_an_answering_one_changes_nothing(self) -> None:
        self.install_config()
        await self.old_address()
        self.github.ping_ok = False
        await self.hours(self.service, FOREIGN_DEAD_S + 120)
        self.github.ping_ok = True  # it came back just now
        self.assertFalse(await self.service.use_own())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_own_only)
        self.assertFalse(self.service.offer)

    async def test_a_click_with_no_offer_changes_nothing(self) -> None:
        await self.old_address()
        self.github.ping_ok = False
        self.assertFalse(await self.service.use_own())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_switching_itself_is_one_function_for_whoever_calls_it(self) -> None:
        self.install_config()
        await self.old_address()
        await self.service.switch_to_own()
        self.assertTrue(self.settings.current.prowlarr_own_only)
        self.assertTrue(self.settings.current.prowlarr_builtin)
        self.assertEqual(self.settings.current.prowlarr_url, "")
        self.assertTrue(self.service.wanted())

    async def test_an_address_the_person_fills_in_later_wins_and_ends_the_choice(self) -> None:
        self.install_config()
        await self.service.switch_to_own()
        await self.configure(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        self.assertTrue(self.service.foreign())
        await self.service._end_choice_if_overridden()
        self.assertFalse(self.settings.current.prowlarr_own_only)
        await self.configure(prowlarr_url="", prowlarr_api_key="")
        self.assertTrue(self.service.foreign())  # the installed config.xml wins again

    async def test_its_own_address_does_not_end_the_choice(self) -> None:
        self.install_config()
        await self.service.switch_to_own()
        await self.service._reconcile()
        await self.settle()
        own = self.service.local()
        assert own is not None
        await self.configure(prowlarr_url=own.base_url, prowlarr_api_key=own.api_key)
        await self.service._end_choice_if_overridden()
        self.assertTrue(self.settings.current.prowlarr_own_only)
        self.assertFalse(self.service.foreign())


HALF_HOUR = 1800.0
HOUR = 3600.0


class AutoCase(UseOwnCase):
    """The old Prowlarr on this PC, dead for a day: AirGrabber switches to its own by itself."""

    async def tries(
        self, service: BuiltInProwlarr, seconds: float, step: float = HALF_HOUR, stop_at_switch: bool = True
    ) -> None:
        """A failed try every `step` seconds for `seconds` (and the watch over a switch made)."""
        for _ in range(int(seconds // step) + 1):
            await service._look_at_foreign()
            await service._check_pending()
            if stop_at_switch and service._pending is not None:
                return  # switched just now: ours is to come up before time goes on
            self.wall[0] += step

    async def ours_comes_up(self, service: BuiltInProwlarr) -> None:
        await service._reconcile()
        await self.settle()
        await service._check_pending()

    def old_is(self, mode: str) -> None:
        self.github.ping_on[9696] = mode


class AutoSwitchTests(AutoCase):
    async def test_after_23_hours_not_yet(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 23 * HOUR)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_auto_switched)
        self.assertFalse(self.service.wanted())

    async def test_after_24_hours_of_real_tries_it_switches_and_says_so_once(self) -> None:
        self.install_config()
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, AUTO_DEAD_S + HOUR)
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), ("", ""))
        self.assertTrue(current.prowlarr_own_only and current.prowlarr_auto_switched)
        self.assertTrue(self.service.wanted())
        self.assertEqual(self.said, [])  # not before ours really runs
        await self.ours_comes_up(self.service)
        self.assertEqual(self.service.status().state, "running")
        self.assertEqual(len(self.said), 1)
        await self.tries(self.service, 6 * HOUR)
        await self.ours_comes_up(self.service)
        self.assertEqual(len(self.said), 1)  # once
        self.assertEqual(self.installed.read_text(encoding="utf-8"), CONFIG)  # the old one untouched

    async def test_a_pc_that_slept_two_days_and_tries_once_does_not_count(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 2 * HOUR)
        self.wall[0] += 2 * 24 * HOUR  # asleep
        await self.tries(self.service, 0)  # one failed try
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        await self.tries(self.service, 2 * HOUR)  # a couple of hours awake, still too few spread tries
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_a_day_of_tries_long_ago_and_one_try_now_does_not_count(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 23 * HOUR)  # a day's tries, all but the last hour
        self.wall[0] += 3 * 24 * HOUR  # then the PC was off for three days
        await self.tries(self.service, 0)  # one failed try, the very day's silence "complete"
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        await self.tries(self.service, HOUR)  # two hours of tries are still not "lately and spread"
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_a_person_who_does_not_search_through_prowlarr_is_left_alone(self) -> None:
        await self.old_address()
        await self.settings.update(disabled_indexers=("prowlarr",))
        self.old_is("refused")
        await self.tries(self.service, 2 * AUTO_DEAD_S)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.settings.current.prowlarr_auto_switched)
        await self.settings.update(disabled_indexers=())  # switched on again: it counts after all
        await self.tries(self.service, HOUR)
        self.assertTrue(self.settings.current.prowlarr_auto_switched)

    async def test_one_good_answer_starts_the_count_again(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 23 * HOUR)
        self.old_is("ok")
        await self.tries(self.service, 0)
        self.old_is("refused")
        await self.tries(self.service, 23 * HOUR)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        await self.tries(self.service, 2 * HOUR)
        self.assertTrue(self.settings.current.prowlarr_auto_switched)

    async def test_a_slow_answer_a_wrong_key_or_an_error_page_is_an_answer(self) -> None:
        for mode in ("slow", "error"):
            with self.subTest(mode=mode):
                self.wall[0] += 100 * HOUR
                service = self.make()
                self.addAsyncCleanup(service.aclose)
                await self.old_address()
                self.old_is(mode)
                await self.tries(service, 3 * AUTO_DEAD_S)
                self.assertEqual(self.settings.current.prowlarr_url, OLD)
                self.assertFalse(self.settings.current.prowlarr_auto_switched)

    async def test_an_answer_in_between_that_is_only_an_error_page_also_starts_again(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 23 * HOUR)
        self.old_is("error")
        await self.tries(self.service, 0)
        self.old_is("refused")
        await self.tries(self.service, 23 * HOUR)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_a_computer_elsewhere_is_never_switched_from(self) -> None:
        await self.configure(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        self.github.ping_ok = False
        await self.tries(self.service, 3 * AUTO_DEAD_S)
        self.assertEqual(self.settings.current.prowlarr_url, "http://192.168.1.50:9696")
        self.assertFalse(self.settings.current.prowlarr_auto_switched)

    async def test_only_where_this_pc_runs_its_own(self) -> None:
        cases = {
            "off (-NoProwlarr)": {"prowlarr_builtin": False},
            "client only": {"client_only": True},
        }
        for name, values in cases.items():
            with self.subTest(name):
                await self.configure(prowlarr_builtin=True, client_only=False)
                await self.old_address()
                await self.configure(**values)
                self.old_is("refused")
                service = self.make()
                self.addAsyncCleanup(service.aclose)
                await self.tries(service, 3 * AUTO_DEAD_S)
                self.assertEqual(self.settings.current.prowlarr_url, OLD)
                self.assertFalse(self.settings.current.prowlarr_auto_switched)
                self.wall[0] += 100 * HOUR

    async def test_not_in_the_image_and_not_without_a_build_for_this_system(self) -> None:
        await self.old_address()
        self.old_is("refused")
        with mock.patch("app.services.builtin_prowlarr.in_image", return_value=True):
            await self.tries(self.service, 3 * AUTO_DEAD_S)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.wall[0] += 100 * HOUR
        service = self.make(files=self.files_for_service())
        self.addAsyncCleanup(service.aclose)
        with mock.patch.object(type(service), "available", new_callable=mock.PropertyMock, return_value=False):
            await self.tries(service, 3 * AUTO_DEAD_S)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_the_count_goes_on_after_a_restart(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 13 * HOUR)
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        await self.tries(again, 12 * HOUR)
        self.assertTrue(self.settings.current.prowlarr_auto_switched)

    async def test_the_count_names_no_address_and_holds_no_key(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, 3 * HOUR)
        text = self.state_file.read_text(encoding="utf-8")
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn("9696", text)
        self.assertNotIn(KEY, text)

    async def test_the_old_key_is_kept_where_settings_keep_it_for_the_way_back(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, AUTO_DEAD_S + HOUR)
        current = self.settings.current
        self.assertEqual(current.prowlarr_previous_url, OLD)
        self.assertEqual(current.prowlarr_previous_key.get_secret_value(), KEY)
        self.assertNotIn(KEY, repr(current))


class AutoFailureTests(AutoCase):
    async def test_ours_that_cannot_start_puts_the_old_settings_back_and_waits_a_day(self) -> None:
        await self.old_address()
        self.old_is("refused")
        self.spawn_error = OSError("blocked")
        await self.tries(self.service, AUTO_DEAD_S + HOUR)
        self.assertTrue(self.settings.current.prowlarr_auto_switched)  # switched, ours isn't up
        await self.service._reconcile()
        await self.service._check_pending()
        self.assertEqual(self.settings.current.prowlarr_url, "")  # not yet put back
        self.wall[0] += AUTO_PROVE_S + 60
        await self.service._check_pending()
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), (OLD, KEY))
        self.assertFalse(current.prowlarr_own_only or current.prowlarr_auto_switched)
        self.assertEqual((current.prowlarr_previous_url, current.prowlarr_previous_key.get_secret_value()), ("", ""))
        self.assertEqual(self.said, [])
        await self.tries(self.service, 22 * HOUR)  # a day later, not before
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.spawn_error = None
        await self.tries(self.service, 3 * HOUR)
        self.assertTrue(self.settings.current.prowlarr_auto_switched)
        await self.ours_comes_up(self.service)
        self.assertEqual(len(self.said), 1)

    async def test_a_restart_before_ours_is_up_still_watches_it(self) -> None:
        await self.old_address()
        self.old_is("refused")
        self.spawn_error = OSError("blocked")
        await self.tries(self.service, AUTO_DEAD_S + HOUR)
        again = self.make()
        self.addAsyncCleanup(again.aclose)
        self.wall[0] += AUTO_PROVE_S + 60
        await again._look_at_foreign()
        await again._check_pending()
        self.assertEqual(self.settings.current.prowlarr_url, OLD)


class WayBackTests(AutoCase):
    async def switched(self) -> None:
        await self.old_address()
        self.old_is("refused")
        await self.tries(self.service, AUTO_DEAD_S + HOUR)
        await self.ours_comes_up(self.service)

    async def test_use_the_old_one_again_brings_back_the_address_and_key_and_is_not_undone(self) -> None:
        await self.switched()
        self.assertTrue(self.service.can_use_old)
        self.assertTrue(await self.service.use_old())
        current = self.settings.current
        self.assertEqual((current.prowlarr_url, current.prowlarr_api_key.get_secret_value()), (OLD, KEY))
        self.assertFalse(current.prowlarr_own_only)
        self.assertFalse(self.service.can_use_old)
        self.wall[0] += 100 * HOUR
        await self.tries(self.service, 4 * AUTO_DEAD_S)  # dead for days: still left alone
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.service.wanted())

    async def test_without_a_switch_by_itself_there_is_no_way_back(self) -> None:
        await self.old_address()
        self.assertFalse(self.service.can_use_old)
        self.assertFalse(await self.service.use_old())
        self.assertEqual(self.settings.current.prowlarr_url, OLD)

    async def test_an_address_the_person_types_wins_and_the_automatic_switch_stays_away(self) -> None:
        await self.switched()
        await self.configure(prowlarr_url=OLD, prowlarr_api_key=KEY)  # the same old ones, typed
        await self.service._end_choice_if_overridden()
        self.assertFalse(self.settings.current.prowlarr_own_only)
        self.wall[0] += 100 * HOUR
        await self.tries(self.service, 4 * AUTO_DEAD_S)
        self.assertEqual(self.settings.current.prowlarr_url, OLD)
        self.assertFalse(self.service.wanted())

    async def test_if_the_person_types_nothing_ours_stays(self) -> None:
        await self.switched()
        await self.tries(self.service, 4 * AUTO_DEAD_S)
        self.assertTrue(self.settings.current.prowlarr_own_only)
        self.assertTrue(self.service.wanted())
        self.assertEqual(len(self.said), 1)


class FriendsInstallTests(UseOwnCase):
    """The released apps' Install button, in the friend's state: the old address filled in and dead,
    the installed one's config.xml still in %ProgramData%\\Prowlarr. Real BuiltInProwlarr and setup."""

    async def test_install_switches_and_ours_starts(self) -> None:
        self.install_config()
        await self.old_address()
        self.github.ping_on[9696] = "refused"
        setup = ProwlarrSetupService(
            self.http, self.settings, config_path=self.installed, sleep=lambda _s: asyncio.sleep(0)
        )
        setup.attach_builtin(self.service)
        loop = asyncio.create_task(self.service.run())
        self.addAsyncCleanup(self._end, loop)
        installed = await asyncio.wait_for(setup.install(lambda _text: None), 20)
        self.assertTrue(installed)
        current = self.settings.current
        self.assertTrue(current.prowlarr_own_only)
        self.assertNotEqual(current.prowlarr_url, OLD)
        self.assertEqual(self.service.status().state, "running")
        self.assertEqual(self.installed.read_text(encoding="utf-8"), CONFIG)
        self.assertFalse(current.prowlarr_auto_switched)  # the click's road, not the automatic one

    async def _end(self, loop: "asyncio.Task[None]") -> None:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop


if __name__ == "__main__":
    unittest.main()
