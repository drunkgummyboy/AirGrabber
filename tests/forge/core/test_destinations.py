"""MediaForge's Series and Movies folders as destinations without a window
(app/forge/destinations.py, what the server's Folders route uses): Forge started when needed, the
folders read, a change stored through RuleService or refused with the PC's own words."""

from __future__ import annotations

import logging
from types import SimpleNamespace

from app.forge.core.rules import REFUSE_IN_LIBRARY, RULE_REFUSED
from app.forge.core.rules_service import RuleService
from app.forge.core.settings import ForgeSettingsService
from app.forge.db.rules import RuleRepo
from app.forge.db.settings import SettingsRepo
from app.forge.destinations import SAVE_FAILED, UNAVAILABLE, DestinationRefused, ForgeDestinations
from app.i18n import t
from tests.forge.db.base import ForgeDbTestCase

DOWNLOADS = r"D:\Downloads"
SERIES = r"E:\Series"


class Runtime:
    """ForgeRuntime as far as the destinations need it: `start()` makes the services there."""

    def __init__(self, services: object | None, reason: str = "") -> None:
        self._ready = services
        self.services: object | None = None
        self.reason = reason
        self.starts = 0

    async def start(self) -> object | None:
        self.starts += 1
        self.services = self._ready
        return self.services


class DestinationsCase(ForgeDbTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.settings = await ForgeSettingsService.load(SettingsRepo(self.db))
        await self.settings.update(watch_folders=[DOWNLOADS], series_folder=SERIES)
        self.rules = RuleService(RuleRepo(self.db), self.settings)
        await self.rules.load()
        self.runtime = Runtime(SimpleNamespace(settings=self.settings, rules=self.rules))
        self.destinations = ForgeDestinations(self.runtime)
        self.addCleanup(self.destinations.close)


class ReadTest(DestinationsCase):
    async def test_nothing_is_known_until_forge_has_started(self) -> None:
        self.assertFalse(self.destinations.ready)
        self.assertEqual(self.destinations.folder("series"), "")
        heard: list[None] = []
        self.destinations.subscribe(lambda: heard.append(None))
        self.assertTrue(await self.destinations.start())
        self.assertEqual(self.runtime.starts, 1)
        self.assertEqual(self.destinations.folder("series"), SERIES)
        self.assertEqual(self.destinations.folder("film"), "")
        self.assertEqual(len(heard), 1)

    async def test_a_forge_that_cant_start_says_why(self) -> None:
        destinations = ForgeDestinations(Runtime(None))
        self.assertFalse(await destinations.start())
        self.assertEqual(destinations.reason, t(UNAVAILABLE))
        self.assertEqual(ForgeDestinations(Runtime(None, "guessit")).reason, "")  # not yet tried


class StoreTest(DestinationsCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.destinations.start()

    async def test_a_change_is_stored_and_heard(self) -> None:
        heard: list[None] = []
        self.destinations.subscribe(lambda: heard.append(None))
        self.assertTrue(await self.destinations.store({"film": r"E:\Movies"}))
        self.assertEqual(self.settings.current.movies_folder, r"E:\Movies")
        self.assertTrue(heard)
        self.assertFalse(await self.destinations.store({"film": r"E:\Movies"}))  # so already

    async def test_a_library_folder_a_rule_watches_is_refused_and_nothing_stored(self) -> None:
        number = [rule.airgrabber for rule in self.rules.current].index(False) + 1
        with self.assertRaises(DestinationRefused) as refused:
            await self.destinations.store({"film": DOWNLOADS})
        self.assertEqual(str(refused.exception), t(RULE_REFUSED, n=number, why=t(REFUSE_IN_LIBRARY)))
        self.assertEqual(self.settings.current.movies_folder, "")

    async def test_forge_db_that_cant_be_written(self) -> None:
        async def broken(*_args: object) -> None:
            raise OSError(r"E:\secret")

        self.rules.save = broken  # type: ignore[method-assign, assignment]
        with self.assertLogs("app.forge.destinations", logging.ERROR) as logs:
            with self.assertRaises(DestinationRefused) as refused:
                await self.destinations.store({"film": r"E:\Movies"})
        self.assertEqual(str(refused.exception), t(SAVE_FAILED))
        self.assertNotIn("secret", "\n".join(logs.output))


class ServicesFormTest(DestinationsCase):
    """`ForgeDestinations.of(services)`: Forge's own (`ForgeServices.destinations`), answers
    instead of raising."""

    async def test_folders_and_a_save(self) -> None:
        own = ForgeDestinations.of(SimpleNamespace(settings=self.settings, rules=self.rules))
        self.assertEqual(own.folders(), {"series": SERIES, "film": ""})
        saved = await own.save({"film": r"E:\Movies"})
        self.assertEqual((saved.saved, saved.changed, saved.films), (True, True, r"E:\Movies"))
        again = await own.save({"film": r"E:\Movies"})
        self.assertEqual((again.saved, again.changed), (True, False))

    async def test_a_refusal_is_an_answer(self) -> None:
        own = ForgeDestinations.of(SimpleNamespace(settings=self.settings, rules=self.rules))
        saved = await own.save({"film": DOWNLOADS})
        self.assertFalse(saved.saved)
        self.assertIn("Rule", saved.problem)
        self.assertEqual(saved.films, "")
