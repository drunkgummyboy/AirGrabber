"""The last resort when Windows blocks the helper: Tailscale's own app, offered on a click
(app/services/away/tailscale_app.py and the service's `fallback`). Only fakes: never winget, the
firewall or Tailscale."""

from __future__ import annotations

import asyncio
import base64
import unittest
from typing import Any

from app.services.away import tailscale_app as module
from app.services.away.tailscale_app import (
    RULE_NAME,
    TAILNET_RANGE,
    WINGET_COMMAND,
    TailscaleApp,
    elevated_command,
    remove_script,
    rule_script,
)
from tests.test_away_service import AwayCase

ADDRESS = "100.101.102.103"


class BlockedCase(AwayCase):
    async def blocked(self) -> None:
        error = OSError("blocked")
        setattr(error, "winerror", 4551)
        self.spawn_error = error
        await self.away.switch(True)
        await self.state_is("blocked")


class OfferTests(BlockedCase):
    async def test_nothing_is_offered_while_the_helper_is_fine(self) -> None:
        await self.running()
        self.assertEqual(self.away.status().fallback.state, "none")
        self.assertEqual(self.away.status().fallback.firewall, "none")

    async def test_a_blocked_helper_offers_the_install_and_nothing_else(self) -> None:
        await self.blocked()
        fallback = self.away.status().fallback
        self.assertEqual((fallback.state, fallback.firewall, fallback.problem), ("offer", "none", None))
        self.assertEqual(self.app.installs, 0)  # only on the click

    async def test_where_windows_isnt_there_it_is_never_offered(self) -> None:
        self.app.is_possible = False
        await self.blocked()
        self.assertEqual(self.away.status().fallback.state, "none")
        await self.away.install_app()
        self.assertEqual(self.app.installs, 0)

    async def test_the_install_button_only_works_while_blocked(self) -> None:
        await self.running()
        await self.away.install_app()
        await self.away.wait_jobs()
        self.assertEqual(self.app.installs, 0)

    async def test_the_click_installs_once_and_asks_for_the_sign_in_there(self) -> None:
        await self.blocked()
        self.app.gate = asyncio.Event()
        await self.away.install_app()
        await self.away.install_app()  # a second click while it runs does nothing
        self.assertEqual(self.away.status().fallback.state, "installing")
        self.app.gate.set()
        await self.away.wait_jobs()
        await self.until(lambda: self.away.status().fallback.state == "needs_signin", "signed in there")
        self.assertEqual(self.app.installs, 1)
        self.assertEqual(self.away.status().fallback.firewall, "offer")
        self.assertEqual(self.away.status().state, "blocked")  # not running until it has an address

    async def test_a_failed_install_says_why_and_offers_it_again(self) -> None:
        await self.blocked()
        self.app.install_problem = "You answered No to Windows' question, so nothing was installed."
        await self.away.install_app()
        await self.away.wait_jobs()
        fallback = self.away.status().fallback
        self.assertEqual((fallback.state, fallback.problem), ("offer", self.app.install_problem))
        self.app.install_problem = None
        await self.away.install_app()
        await self.away.wait_jobs()
        self.assertIsNone(self.away.status().fallback.problem)
        self.assertEqual(self.app.installs, 2)


class RunningThroughTheAppTests(BlockedCase):
    async def signed_in_app(self) -> None:
        await self.blocked()
        self.app.is_installed = True
        self.app.hosts = (ADDRESS, "fd7a:115c:a1e0::2")
        self.now += 20  # the next look at the app
        self.away.kick()
        await self.state_is("running")

    async def test_the_apps_address_becomes_this_pcs_address(self) -> None:
        await self.signed_in_app()
        self.assertEqual(self.away.hosts(), (ADDRESS, "fd7a:115c:a1e0::2"))
        self.assertEqual(self.away.status().hosts, self.away.hosts())
        self.assertEqual(self.away.status().fallback.state, "running")
        self.assertEqual(self.away.status().account, "")  # no account is known from the app

    async def test_the_helper_is_not_tried_again_while_the_app_works(self) -> None:
        await self.signed_in_app()
        self.spawn_error = None
        self.now += 7200  # past the hour
        self.away.kick()
        await asyncio.sleep(0.1)
        self.assertEqual(self.processes, [])
        self.assertEqual(self.away.status().state, "running")

    async def test_when_the_app_goes_quiet_it_is_blocked_again(self) -> None:
        await self.signed_in_app()
        self.app.hosts = ()
        self.now += 20
        self.away.kick()
        await self.state_is("blocked")
        self.assertEqual(self.away.hosts(), ())
        self.assertEqual(self.away.status().fallback.state, "needs_signin")

    async def test_switching_off_forgets_the_app_as_the_way_in(self) -> None:
        await self.signed_in_app()
        await self.away.switch(False)
        await self.state_is("off")
        self.assertEqual(self.away.hosts(), ())
        self.assertEqual(self.away.status().fallback.state, "none")

    async def test_the_pairing_code_would_list_the_apps_address(self) -> None:
        await self.signed_in_app()
        self.assertIn(ADDRESS, self.away.hosts())  # PhoneService.away_hosts is this method


class FirewallTests(BlockedCase):
    async def test_the_rule_is_made_for_the_phone_port_on_the_click(self) -> None:
        await self.blocked()
        self.app.is_installed = True
        self.now += 20
        self.away.kick()
        await self.until(lambda: self.away.status().fallback.firewall == "offer", "offered")
        await self.away.allow_firewall()
        await self.away.wait_jobs()
        self.assertEqual(self.app.rules, [[58760]])
        self.assertEqual(self.away.status().fallback.firewall, "done")
        self.assertEqual(self.settings.current.away_firewall, "58760")

    async def test_a_no_to_windows_question_leaves_it_to_try_again(self) -> None:
        await self.blocked()
        self.app.is_installed = True
        self.app.rule_problem = "The firewall rule wasn't made."
        self.now += 20
        self.away.kick()
        await self.until(lambda: self.away.status().fallback.firewall == "offer", "offered")
        await self.away.allow_firewall()
        await self.away.wait_jobs()
        fallback = self.away.status().fallback
        self.assertEqual((fallback.firewall, fallback.problem), ("offer", "The firewall rule wasn't made."))
        self.assertEqual(self.settings.current.away_firewall, "")

    async def test_without_the_phone_connection_nothing_is_asked(self) -> None:
        await self.blocked()
        self.ports = None
        await self.away.allow_firewall()
        await self.away.wait_jobs()
        self.assertEqual(self.app.rules, [])

    async def test_it_does_nothing_while_the_helper_is_fine(self) -> None:
        await self.running()
        await self.away.allow_firewall()
        await self.away.wait_jobs()
        self.assertEqual(self.app.rules, [])


class RuleCleanupTests(BlockedCase):
    async def with_a_rule(self) -> None:
        await self.blocked()
        self.app.is_installed = True
        self.now += 20
        self.away.kick()
        await self.until(lambda: self.away.status().fallback.firewall == "offer", "offered")
        await self.away.allow_firewall()
        await self.away.wait_jobs()
        self.assertEqual(self.away.status().fallback.firewall, "done")

    async def test_switching_off_takes_the_rule_away(self) -> None:
        await self.with_a_rule()
        await self.away.switch(False)
        await self.away.wait_jobs()
        self.assertEqual((self.app.removals, self.settings.current.away_firewall), (1, ""))

    async def test_signing_out_takes_it_away_too(self) -> None:
        await self.with_a_rule()
        await self.away.sign_out()
        await self.away.wait_jobs()
        self.assertEqual((self.app.removals, self.settings.current.away_firewall), (1, ""))

    async def test_a_no_to_windows_keeps_the_rule_known_for_next_time(self) -> None:
        await self.with_a_rule()
        self.app.remove_problem = "still there"
        await self.away.switch(False)
        await self.away.wait_jobs()
        self.assertEqual(self.settings.current.away_firewall, "58760")
        self.app.remove_problem = None
        await self.away.switch(True)
        await self.away.switch(False)
        await self.away.wait_jobs()
        self.assertEqual((self.app.removals, self.settings.current.away_firewall), (2, ""))

    async def test_nothing_is_asked_when_there_is_no_rule(self) -> None:
        await self.blocked()
        await self.away.switch(False)
        await self.away.wait_jobs()
        self.assertEqual(self.app.removals, 0)

    async def test_another_phone_port_asks_for_the_rule_again(self) -> None:
        await self.with_a_rule()
        self.ports = {47760: 41001}
        self.away.kick()
        await self.until(lambda: self.away.status().fallback.firewall == "offer", "asked again")
        self.assertEqual(self.settings.current.away_firewall, "58760")  # the old rule is still known


class Recorder:
    def __init__(self, answers: list[tuple[int, str] | None]) -> None:
        self.answers = answers
        self.calls: list[tuple[list[str], float]] = []

    async def __call__(self, args: list[str], timeout: float) -> tuple[int, str] | None:
        self.calls.append((args, timeout))
        return self.answers.pop(0) if self.answers else None


class TheAppTests(unittest.IsolatedAsyncioTestCase):
    def app(self, run: Recorder, *, exe: str | None = "tailscale.exe", winget: str | None = "winget.exe") -> TailscaleApp:
        state: dict[str, Any] = {"exe": exe}
        app = TailscaleApp(find=lambda: state["exe"], run=run, winget=lambda: winget, platform="win32")
        app._state = state  # type: ignore[attr-defined]
        return app

    async def test_its_addresses_come_from_the_cli_ipv4_first(self) -> None:
        run = Recorder([(0, "fd7a:115c:a1e0::5\r\n100.101.102.103\r\nnot an address\r\n192.168.1.5\r\n")])
        found = await self.app(run).addresses()
        self.assertEqual(found, ("100.101.102.103", "fd7a:115c:a1e0::5"))  # the LAN address is never taken
        self.assertEqual(run.calls[0][0], ["tailscale.exe", "ip"])

    async def test_signed_out_or_silent_or_missing_means_no_address(self) -> None:
        self.assertEqual(await self.app(Recorder([(1, "Logged out.")])).addresses(), ())
        self.assertEqual(await self.app(Recorder([None])).addresses(), ())
        run = Recorder([])
        self.assertEqual(await self.app(run, exe=None).addresses(), ())
        self.assertEqual(run.calls, [])

    async def test_the_install_is_winget_with_the_one_known_package(self) -> None:
        run = Recorder([(0, "")])
        app = self.app(run, exe=None)

        def installed_after(*_a: object) -> str | None:
            return "tailscale.exe"

        state = app._state  # type: ignore[attr-defined]
        original = run.__call__

        async def install(args: list[str], timeout: float) -> tuple[int, str] | None:
            answer = await original(args, timeout)
            state["exe"] = "tailscale.exe"  # winget put it there
            return answer

        app = TailscaleApp(find=lambda: state["exe"], run=install, winget=lambda: "winget.exe", platform="win32")
        self.assertIsNone(await app.install())
        self.assertEqual(run.calls[0][0], ["winget.exe", *WINGET_COMMAND])
        self.assertIn("Tailscale.Tailscale", WINGET_COMMAND)
        self.assertIn("--source", WINGET_COMMAND)

    async def test_an_app_that_is_there_is_not_installed_again(self) -> None:
        run = Recorder([])
        self.assertIsNone(await self.app(run).install())
        self.assertEqual(run.calls, [])

    async def test_no_winget_says_where_to_get_the_app(self) -> None:
        run = Recorder([])
        problem = await self.app(run, exe=None, winget=None).install()
        assert problem is not None
        self.assertIn("tailscale.com/download", problem)
        self.assertEqual(run.calls, [])

    async def test_winget_trouble_is_said_in_plain_words(self) -> None:
        for code, words in ((1223, "No"), (0x8A150107, "internet"), (0x8A150102, "busy"), (5, "couldn't")):
            with self.subTest(code=code):
                problem = await self.app(Recorder([(code, "")]), exe=None).install()
                assert problem is not None
                self.assertIn(words, problem)
        problem = await self.app(Recorder([None]), exe=None).install()
        assert problem is not None  # winget never finished

    async def test_winget_saying_it_worked_but_no_app_is_a_failure(self) -> None:
        problem = await self.app(Recorder([(0, "")]), exe=None).install()
        assert problem is not None


class RuleTests(unittest.IsolatedAsyncioTestCase):
    def test_the_rule_is_scoped_to_the_tailnet_and_the_phone_port(self) -> None:
        script = rule_script([58760, 47760, 58760])
        self.assertIn("-RemoteAddress 100.64.0.0/10,fd7a:115c:a1e0::/48", script)
        self.assertIn("-InterfaceAlias 'Tailscale'", script)  # and only that adapter
        self.assertIn("-LocalPort 47760,58760", script)
        self.assertIn("-Direction Inbound -Action Allow -Protocol TCP", script)
        self.assertIn(f"'{RULE_NAME}'", script)
        self.assertEqual(TAILNET_RANGE, "100.64.0.0/10")

    def test_no_windows_protection_is_ever_touched(self) -> None:
        text = (rule_script([58760]) + " ".join(elevated_command(rule_script([58760])))).lower()
        for word in ("mppreference", "defender", "smartapp", "disable", "-enabled false", "netsh advfirewall set"):
            self.assertNotIn(word, text)
        source = open(module.__file__, encoding="utf-8").read().lower()
        self.assertNotIn("set-mppreference", source)

    def test_it_runs_elevated_so_windows_asks_first(self) -> None:
        command = elevated_command(rule_script([58760]))
        self.assertEqual(command[:4], ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand"])
        outer = base64.b64decode(command[4]).decode("utf-16-le")
        self.assertIn("-Verb RunAs", outer)
        self.assertIn("exit 1223", outer)  # the prompt answered No

    def test_taking_the_rule_away_removes_only_ours(self) -> None:
        script = remove_script()
        self.assertIn(f"-DisplayName '{RULE_NAME}'", script)
        self.assertIn("Remove-NetFirewallRule", script)
        self.assertNotIn("-All", script)

    async def test_removing_succeeds_or_says_it_stays(self) -> None:
        run = Recorder([(0, ""), (1223, "")])
        app = TailscaleApp(find=lambda: None, run=run, platform="win32")
        self.assertIsNone(await app.remove_rule())
        problem = await app.remove_rule()
        assert problem is not None
        self.assertIn(RULE_NAME, problem)

    async def test_the_rule_call_succeeds_or_says_so(self) -> None:
        run = Recorder([(0, ""), (1223, ""), None])
        app = TailscaleApp(find=lambda: None, run=run, platform="win32")
        self.assertIsNone(await app.allow_ports([58760]))
        self.assertIsNotNone(await app.allow_ports([58760]))
        self.assertIsNotNone(await app.allow_ports([58760]))
        self.assertEqual(run.calls[0][0][0], "powershell.exe")

    def test_only_windows_has_the_fallback(self) -> None:
        self.assertTrue(TailscaleApp(platform="win32").possible())
        self.assertFalse(TailscaleApp(platform="linux").possible())


if __name__ == "__main__":
    unittest.main()
