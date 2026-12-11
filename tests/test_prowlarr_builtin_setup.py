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

    def trusts(self, url: str) -> bool:
        return self.trusted

    def wanted(self) -> bool:
        return self.is_wanted

    def status(self) -> BuiltInStatus:
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    async def enable(self) -> None:
        self.enabled += 1
        self.is_wanted = True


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
