"""The automatic Prowlarr setup with AirGrabber's own Prowlarr beside an installed one: which config
is read, what Settings' status line says while it is fetched, started or blocked, and the Install
button that switches it on. Over fakes and MockTransport: never a real Prowlarr or download."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx

from app.models import ProwlarrState, ProwlarrStatus
from app.services.builtin_prowlarr import BuiltInStatus
from app.services.prowlarr_setup import ProwlarrSetupService, prowlarr_words
from app.services.settings import SettingsService
from tests.test_prowlarr_setup import (
    BASE,
    FIXTURES,
    KEY,
    FakeWinget,
    SetupTestCase,
    config,
    settings_service,
)

OTHER_BASE = "http://127.0.0.1:51234"
OTHER_KEY = "fedcba9876543210fedcba9876543210"


class FakeBuiltIn:
    """AirGrabber's own Prowlarr as the setup sees it: the test says what state it is in."""

    def __init__(self, config_path: Path, *states: BuiltInStatus, wanted: bool = True) -> None:
        self.config_path = config_path
        self.available = True
        self.is_wanted = wanted
        self.states = list(states) or [BuiltInStatus("off")]
        self.enabled = 0
        self.trusted = True  # our process holds its port
        self.offered = False  # the other Prowlarr isn't answering
        self.switched = 0
        self.settings: SettingsService | None = None  # `switch_to_own` clears the old address in it

    def trusts(self, url: str) -> bool:
        return self.trusted

    def wanted(self) -> bool:
        return self.is_wanted

    def status(self) -> BuiltInStatus:
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    async def enable(self) -> None:
        self.enabled += 1
        self.is_wanted = True

    @property
    def offer(self) -> bool:
        return self.offered

    can_use_old = False
    use_old_note = ""
    cannot = ""  # what own_cannot says
    other = False  # foreign()
    looks = 0  # how often a read asked for a look beside it
    old_used = 0

    def opened(self) -> None:
        self.looks += 1

    def own_cannot(self) -> str:
        return self.cannot

    def foreign(self) -> bool:
        return self.other

    async def use_old(self) -> bool:
        if not self.can_use_old:
            return False
        self.old_used += 1
        self.can_use_old = False
        return True

    async def use_own(self) -> bool:
        if not self.offered:
            return False
        await self.switch_to_own()
        return True

    async def switch_to_own(self) -> None:
        self.switched += 1
        if self.settings is not None:
            await self.settings.update(
                prowlarr_url="", prowlarr_api_key="", prowlarr_own_only=True
            )
        await self.enable()


class BuiltInCase(SetupTestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.ours = self.folder / "data" / "config.xml"
        self.missing = self.folder / "installed" / "config.xml"

    def write_ours(self, port: int = 51234, key: str = OTHER_KEY) -> None:
        self.ours.parent.mkdir(parents=True, exist_ok=True)
        self.ours.write_text(
            config(ApiKey=key, Port=str(port), BindAddress="127.0.0.1"), encoding="utf-8"
        )

    def setup(
        self,
        settings: SettingsService,
        builtin: FakeBuiltIn | None,
        *,
        installed: Path | None = None,
        winget: FakeWinget | None = None,
    ) -> ProwlarrSetupService:
        service = self.service(
            settings, config_path=installed or self.missing, winget=winget or FakeWinget(False)
        )
        if builtin is not None:
            service.attach_builtin(builtin)
        return service


class ConnectTests(BuiltInCase):
    async def test_its_own_prowlarr_is_connected_when_there_is_no_other(self) -> None:
        self.write_ours()
        settings = settings_service()
        result = await self.setup(settings, FakeBuiltIn(self.ours)).run()
        self.assertTrue(result.connected)
        self.assertEqual(settings.current.prowlarr_url, OTHER_BASE)
        self.assertEqual(settings.current.prowlarr_api_key.get_secret_value(), OTHER_KEY)
        self.assertEqual(settings.current.prowlarr_seeded_url, OTHER_BASE)

    async def test_an_installed_prowlarr_is_connected_first(self) -> None:
        self.write_ours()
        settings = settings_service()
        result = await self.setup(
            settings, FakeBuiltIn(self.ours), installed=FIXTURES / "config.xml"
        ).run()
        self.assertTrue(result.connected)
        self.assertEqual(settings.current.prowlarr_url, BASE)
        self.assertEqual(settings.current.prowlarr_api_key.get_secret_value(), KEY)

    async def test_the_key_goes_nowhere_while_its_own_prowlarr_is_not_the_one_there(self) -> None:
        self.write_ours()
        settings = settings_service(prowlarr_url=OTHER_BASE, prowlarr_api_key=OTHER_KEY)
        builtin = FakeBuiltIn(self.ours)
        builtin.trusted = False  # something else may hold the port
        service = self.setup(settings, builtin)
        result = await service.run()
        self.assertFalse(result.connected)
        await service.status()
        self.assertEqual([request for request in self.server.requests if "x-api-key" in request.headers], [])

    async def test_without_its_config_nothing_is_asked(self) -> None:
        settings = settings_service()
        result = await self.setup(settings, FakeBuiltIn(self.ours)).run()
        self.assertFalse(result.connected)
        self.assertEqual(self.server.requests, [])


def old_one_is_dead(request: httpx.Request) -> httpx.Response:
    """/ping: the old Prowlarr's port (9696) refuses, anything else answers."""
    if request.url.port == 9696:
        raise httpx.ConnectError("refused")
    return httpx.Response(200, json={"status": "OK"})


class OwnOnlyTests(BuiltInCase):
    """This PC chose AirGrabber's own (`prowlarr_own_only`): an installed Prowlarr's config.xml,
    wherever it points, is no longer looked at, and Install clears an old one that is dead."""

    async def test_an_installed_config_is_not_connected_once_this_pc_chose_its_own(self) -> None:
        self.write_ours()
        settings = settings_service(prowlarr_own_only=True)
        result = await self.setup(
            settings, FakeBuiltIn(self.ours), installed=FIXTURES / "config.xml"
        ).run()
        self.assertTrue(result.connected)
        self.assertEqual(settings.current.prowlarr_url, OTHER_BASE)  # ours, not the installed one
        self.assertEqual(settings.current.prowlarr_api_key.get_secret_value(), OTHER_KEY)

    async def test_the_status_says_its_own_is_on_its_way_not_that_the_installed_one_is_dead(self) -> None:
        settings = settings_service(prowlarr_own_only=True)
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("getting", 0.5))
        status = await self.setup(settings, builtin, installed=FIXTURES / "config.xml").status()
        self.assertEqual(status.state, ProwlarrState.GETTING)
        self.assertTrue(status.built_in)

    async def test_the_status_carries_the_offer(self) -> None:
        self.write_ours()
        settings = settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY)
        builtin = FakeBuiltIn(self.ours, wanted=False)
        service = self.setup(settings, builtin, installed=FIXTURES / "config.xml")
        self.assertFalse((await service.status()).use_own)
        builtin.offered = True
        self.assertTrue((await service.status()).use_own)

    async def test_the_click_goes_to_its_own_prowlarr_only_while_the_offer_stands(self) -> None:
        settings = settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY)
        builtin = FakeBuiltIn(self.ours, wanted=False)
        service = self.setup(settings, builtin)
        self.assertFalse(service.offered)
        self.assertFalse(await service.use_own())
        builtin.offered = True
        self.assertTrue(service.offered)
        self.assertTrue(await service.use_own())
        self.assertEqual(builtin.switched, 1)
        self.assertFalse(await self.setup(settings, None).use_own())  # no built-in at all

    async def test_the_status_says_it_switched_by_itself_and_the_click_goes_back(self) -> None:
        settings = settings_service()
        builtin = FakeBuiltIn(self.ours, wanted=False)
        service = self.setup(settings, builtin)
        self.assertFalse((await service.status()).use_old)
        self.assertFalse(await service.use_old())
        builtin.can_use_old = True
        self.assertTrue((await service.status()).use_old)
        self.assertTrue(await service.use_old())
        self.assertEqual(builtin.old_used, 1)
        self.assertFalse((await service.status()).use_old)

    async def test_install_clears_a_dead_old_address_on_this_pc_first(self) -> None:
        self.write_ours()
        self.server.on("GET", "/ping", old_one_is_dead)
        settings = settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY)
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("running"), wanted=False)
        builtin.settings = settings
        installed = await self.setup(
            settings, builtin, installed=FIXTURES / "config.xml"
        ).install(lambda _text: None)
        self.assertTrue(installed)
        self.assertEqual(builtin.switched, 1)
        self.assertTrue(settings.current.prowlarr_own_only)
        self.assertEqual(settings.current.prowlarr_url, OTHER_BASE)

    async def test_install_with_only_a_config_left_behind_works_too(self) -> None:
        self.write_ours()
        self.server.on("GET", "/ping", old_one_is_dead)
        settings = settings_service()
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("running"), wanted=False)
        builtin.settings = settings
        await self.setup(settings, builtin, installed=FIXTURES / "config.xml").install(
            lambda _text: None
        )
        self.assertEqual(builtin.switched, 1)
        self.assertEqual(settings.current.prowlarr_url, OTHER_BASE)

    async def test_install_leaves_an_answering_one_alone(self) -> None:
        self.write_ours()
        settings = settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY)
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("running"), wanted=False)
        builtin.settings = settings
        await self.setup(settings, builtin, installed=FIXTURES / "config.xml").install(
            lambda _text: None
        )
        self.assertEqual(builtin.switched, 0)
        self.assertEqual(settings.current.prowlarr_url, BASE)

    async def test_install_leaves_one_on_another_computer_alone(self) -> None:
        self.write_ours()
        self.server.on("GET", "/ping", httpx.ConnectError("refused"))
        settings = settings_service(prowlarr_url="http://192.168.1.50:9696", prowlarr_api_key=KEY)
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("running"), wanted=False)
        builtin.settings = settings
        await self.setup(settings, builtin, installed=self.missing).install(lambda _text: None)
        self.assertEqual(builtin.switched, 0)
        self.assertEqual(settings.current.prowlarr_url, "http://192.168.1.50:9696")

    async def test_install_does_not_clear_its_own_address_while_it_starts(self) -> None:
        self.write_ours()
        self.server.on("GET", "/ping", httpx.ConnectError("refused"))
        settings = settings_service(prowlarr_url=OTHER_BASE, prowlarr_api_key=OTHER_KEY)
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("running"), wanted=False)
        builtin.settings = settings
        await self.setup(settings, builtin).install(lambda _text: None)
        self.assertEqual(builtin.switched, 0)


class StatusTests(BuiltInCase):
    async def status(self, builtin: FakeBuiltIn | None, **values: Any) -> ProwlarrStatus:
        return await self.setup(settings_service(**values), builtin).status()

    async def test_while_it_is_fetched(self) -> None:
        status = await self.status(FakeBuiltIn(self.ours, BuiltInStatus("getting", 0.4)))
        self.assertEqual(
            status, ProwlarrStatus(state=ProwlarrState.GETTING, built_in=True, fraction=0.4)
        )
        words = prowlarr_words(status)
        self.assertEqual((words.text, words.tone), ("Getting Prowlarr ready… 40%", "muted"))
        self.assertFalse(words.install_button)

    async def test_before_its_first_look_it_counts_as_on_its_way(self) -> None:
        status = await self.status(FakeBuiltIn(self.ours))
        self.assertEqual(status.state, ProwlarrState.GETTING)

    async def test_when_it_could_not_be_fetched_or_is_blocked(self) -> None:
        for state in ("failed", "blocked"):
            with self.subTest(state=state):
                builtin = FakeBuiltIn(self.ours, BuiltInStatus(state, None, "Why not."))
                status = await self.status(builtin)
                self.assertEqual(status.state, ProwlarrState.NOT_RUNNING)
                self.assertTrue(status.built_in)
                words = prowlarr_words(status)
                self.assertEqual((words.text, words.tone), ("Why not.", "warn"))

    async def test_switched_off_it_can_be_brought_with_the_install_button(self) -> None:
        status = await self.status(FakeBuiltIn(self.ours, wanted=False))
        self.assertEqual(status.state, ProwlarrState.NOT_INSTALLED)
        self.assertTrue(status.built_in_possible)
        self.assertTrue(prowlarr_words(status).install_button)

    async def test_with_no_built_in_it_is_as_before(self) -> None:
        status = await self.status(None)
        self.assertEqual(status, ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED))

    async def test_starting_is_on_its_way_not_a_fault(self) -> None:
        self.write_ours()
        self.server.on("GET", "/ping", httpx.ConnectError("refused"))
        status = await self.status(FakeBuiltIn(self.ours, BuiltInStatus("starting")))
        self.assertEqual(status.state, ProwlarrState.GETTING)
        self.assertEqual(status.address, OTHER_BASE)

    async def test_connected_it_says_it_is_built_in(self) -> None:
        self.write_ours()
        status = await self.status(
            FakeBuiltIn(self.ours, BuiltInStatus("running")),
            prowlarr_url=OTHER_BASE,
            prowlarr_api_key=OTHER_KEY,
            prowlarr_seeded_url=OTHER_BASE,
        )
        self.assertEqual(status.state, ProwlarrState.CONNECTED_LOCAL)
        self.assertTrue(status.built_in)
        self.assertEqual(prowlarr_words(status).text, "✓ Prowlarr is built in · 0 sites")

    async def test_an_installed_one_is_not_called_built_in(self) -> None:
        status = await self.setup(
            settings_service(prowlarr_url=BASE, prowlarr_api_key=KEY, prowlarr_seeded_url=BASE),
            FakeBuiltIn(self.ours),
            installed=FIXTURES / "config.xml",
        ).status()
        self.assertEqual(status.state, ProwlarrState.CONNECTED_LOCAL)
        self.assertFalse(status.built_in)

    async def test_its_words_when_it_has_no_note_yet(self) -> None:
        words = prowlarr_words(
            ProwlarrStatus(state=ProwlarrState.NOT_RUNNING, built_in=True, address=OTHER_BASE)
        )
        self.assertEqual((words.text, words.tone), ("Prowlarr is starting…", "muted"))


class InstallTests(BuiltInCase):
    async def test_install_switches_it_on_waits_and_connects(self) -> None:
        self.write_ours()
        builtin = FakeBuiltIn(
            self.ours,
            BuiltInStatus("getting", 0.2),
            BuiltInStatus("getting", 0.8),
            BuiltInStatus("starting"),
            BuiltInStatus("running"),
            wanted=False,
        )
        winget = FakeWinget(True)
        settings = settings_service()
        steps: list[str] = []
        installed = await self.setup(settings, builtin, winget=winget).install(steps.append)
        self.assertTrue(installed)
        self.assertEqual(builtin.enabled, 1)
        self.assertEqual(winget.calls, [])  # winget is only for a system with no build
        self.assertEqual(
            steps,
            [
                "Getting Prowlarr ready… 20%",
                "Getting Prowlarr ready… 80%",
                "Setting up Prowlarr…",
                "Setting up Prowlarr…",
            ],
        )
        self.assertEqual(settings.current.prowlarr_url, OTHER_BASE)

    async def test_install_says_so_when_it_could_not_be_fetched(self) -> None:
        builtin = FakeBuiltIn(
            self.ours, BuiltInStatus("getting"), BuiltInStatus("failed", None, "No."), wanted=False
        )
        installed = await self.setup(settings_service(), builtin).install(lambda _text: None)
        self.assertFalse(installed)

    async def test_install_gives_up_after_fifteen_minutes(self) -> None:
        builtin = FakeBuiltIn(self.ours, BuiltInStatus("getting", 0.1), wanted=False)
        installed = await self.setup(settings_service(), builtin).install(lambda _text: None)
        self.assertFalse(installed)
        self.assertGreaterEqual(self.time.now, 890)

    async def test_a_system_without_a_build_still_uses_winget(self) -> None:
        builtin = FakeBuiltIn(self.ours, wanted=False)
        builtin.available = False
        winget = FakeWinget(False)
        installed = await self.setup(settings_service(), builtin, winget=winget).install(
            lambda _text: None
        )
        self.assertFalse(installed)
        self.assertEqual(builtin.enabled, 0)
        self.assertEqual(len(winget.calls), 1)


if __name__ == "__main__":
    unittest.main()
