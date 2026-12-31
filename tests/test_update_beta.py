"""The updater with the Beta choice (app/services/updates.py; docs/companion/2026-12-31-release-and-beta-contract.md §3): both
branches are read, the higher version wins (equal: main), the archive comes from the branch that won. HTTP is faked."""

from __future__ import annotations

import unittest
from pathlib import Path
import tempfile

import httpx

from app import update_channel
from app.services.updates import (
    ARCHIVE_URL,
    BETA_ARCHIVE_URL,
    BETA_VERSION_URL,
    STAGING_DIR,
    VERSION_URL,
    UpdateError,
    UpdateService,
    apply_staged,
)
from tests.test_updates import InstallDirTestCase, archive, release


def version_text(version: str) -> httpx.Response:
    return httpx.Response(200, text=f'__version__ = "{version}"\n')


class BetaCase(InstallDirTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.routes: dict[str, httpx.Response] = {}
        self.requests: list[str] = []
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.data = Path(data.name)

        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            return self.routes.get(str(request.url), httpx.Response(404))

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.addAsyncCleanup(self.http.aclose)

    def service(self, current: str = "2.0.0") -> UpdateService:
        return UpdateService(self.http, self.dir, current=current, data_dir=self.data)

    def choose(self, word: str) -> None:
        self.assertTrue(update_channel.write(self.data, word))


class ReleaseChoiceTests(BetaCase):
    async def test_release_never_asks_the_beta_branch(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.5.0")
        info = await self.service().check()
        self.assertEqual(info.latest, "2.1.0")
        self.assertEqual(self.requests, [VERSION_URL])

    async def test_release_downloads_main_even_after_a_beta_check(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        self.routes[ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.1.0")))
        self.routes[BETA_ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.2.0")))
        service = self.service()
        self.choose("beta")
        await service.check()  # beta won: 2.2.0
        self.choose("release")
        self.requests.clear()
        self.assertEqual(await service.stage(), "2.1.0")
        self.assertEqual(self.requests, [ARCHIVE_URL])


class BetaChoiceTests(BetaCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.choose("beta")
        self.routes[ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.1.0")))
        self.routes[BETA_ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.2.0")))

    async def test_the_higher_version_wins(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        info = await self.service().check()
        self.assertEqual((info.latest, info.available), ("2.2.0", True))
        self.assertIn(VERSION_URL, self.requests)
        self.assertIn(BETA_VERSION_URL, self.requests)

    async def test_a_quick_repair_on_main_reaches_the_tester(self) -> None:
        self.routes[VERSION_URL] = version_text("2.2.1")
        self.routes[ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.2.1")))
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        service = self.service(current="2.2.0")
        self.assertEqual((await service.check()).latest, "2.2.1")
        self.assertEqual(await service.stage(), "2.2.1")

    async def test_equal_versions_take_main(self) -> None:
        self.routes[VERSION_URL] = version_text("2.2.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        self.routes[ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.2.0")))
        service = self.service()
        await service.check()
        self.requests.clear()
        self.assertEqual(await service.stage(), "2.2.0")
        self.assertEqual(self.requests, [ARCHIVE_URL])
        self.assertEqual(update_channel.staged_branch(self.dir), "main")

    async def test_a_missing_beta_branch_is_main_only_and_no_error(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")  # BETA_VERSION_URL: 404
        service = self.service()
        info = await service.check()
        self.assertEqual((info.latest, info.available), ("2.1.0", True))
        self.requests.clear()
        self.assertEqual(await service.stage(), "2.1.0")
        self.assertEqual(self.requests, [ARCHIVE_URL])

    async def test_a_beta_that_answers_no_version_or_fails_is_main_only(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        for bad in (httpx.Response(200, text="nothing here"), httpx.Response(503), httpx.Response(200, text="")):
            with self.subTest(status=bad.status_code):
                self.routes[BETA_VERSION_URL] = bad
                self.assertEqual((await self.service().check()).latest, "2.1.0")

    async def test_an_unreachable_beta_is_main_only(self) -> None:
        def handle(request: httpx.Request) -> httpx.Response:
            if str(request.url) == BETA_VERSION_URL:
                raise httpx.ConnectError("down", request=request)
            return version_text("2.1.0")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            info = await UpdateService(http, self.dir, current="2.0.0", data_dir=self.data).check()
        self.assertEqual(info.latest, "2.1.0")

    async def test_main_failing_is_the_checks_error_even_when_beta_answers(self) -> None:
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        with self.assertRaisesRegex(UpdateError, "AirGrabber 2"):
            await self.service().check()  # main: 404
        self.routes[VERSION_URL] = httpx.Response(503)
        with self.assertRaisesRegex(UpdateError, "503"):
            await self.service().check()

    async def test_the_archive_is_the_winners_after_a_restart_too(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        fresh = self.service()  # no check in this run: a restart, or --fetch-update
        self.assertEqual(await fresh.stage(), "2.2.0")
        self.assertEqual(self.requests[-1], BETA_ARCHIVE_URL)
        self.assertEqual(update_channel.staged_branch(self.dir), "beta")
        self.assertEqual(self.read("main.py"), "print('old main')\n")  # staged, not swapped
        self.assertEqual(apply_staged(self.dir), "2.2.0")

    async def test_install_takes_the_winners_archive(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        self.assertEqual(await self.service().install(), "2.2.0")
        self.assertEqual(self.requests[-1], BETA_ARCHIVE_URL)

    async def test_a_beta_that_is_not_newer_is_not_offered_and_not_staged(self) -> None:
        self.routes[VERSION_URL] = version_text("2.0.0")
        self.routes[BETA_VERSION_URL] = version_text("2.0.0")
        self.routes[ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.0.0")))
        info = await self.service().check()
        self.assertFalse(info.available)
        with self.assertRaisesRegex(UpdateError, "not newer"):
            await self.service().stage()

    async def test_the_skipped_version_is_still_skipped(self) -> None:
        from app import update_guard

        (self.dir / update_guard.SKIPPED_FILE).write_text("2.2.0", encoding="utf-8")
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        info = await self.service().check()
        self.assertEqual((info.latest, info.available, info.skipped), ("2.2.0", False, True))

    async def test_without_a_data_folder_it_is_release(self) -> None:
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.9.0")
        info = await UpdateService(self.http, self.dir, current="2.0.0").check()
        self.assertEqual(info.latest, "2.1.0")


class SwitchTests(BetaCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.routes[VERSION_URL] = version_text("2.1.0")
        self.routes[BETA_VERSION_URL] = version_text("2.2.0")
        self.routes[ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.1.0")))
        self.routes[BETA_ARCHIVE_URL] = httpx.Response(200, content=archive(release("2.2.0")))

    async def test_to_beta_stores_the_word_and_looks_at_once(self) -> None:
        service = self.service()
        self.assertEqual(service.channel, "release")
        self.assertTrue(await service.set_channel("beta"))
        self.assertEqual(service.channel, "beta")
        self.assertEqual(update_channel.read(self.data), "beta")
        info = await service.check()
        self.assertEqual(info.latest, "2.2.0")

    async def test_to_release_drops_a_waiting_beta_and_its_badge(self) -> None:
        self.choose("beta")
        service = self.service()
        self.assertEqual(await service.stage(), "2.2.0")
        self.assertEqual(service.ready_version, "2.2.0")
        self.assertTrue(await service.set_channel("release"))
        self.assertFalse((self.dir / STAGING_DIR).exists())
        self.assertIsNone(service.ready_version)
        self.assertEqual(update_channel.read(self.data), "release")

    async def test_to_release_keeps_a_waiting_main_update(self) -> None:
        service = self.service()
        self.assertEqual(await service.stage(), "2.1.0")
        self.choose("beta")
        self.assertTrue(await service.set_channel("release"))
        self.assertTrue((self.dir / STAGING_DIR / "ready").exists())
        self.assertEqual(service.ready_version, "2.1.0")

    async def test_a_word_that_is_neither_changes_nothing(self) -> None:
        self.choose("beta")
        service = self.service()
        self.assertFalse(await service.set_channel("nightwatch"))
        self.assertEqual(service.channel, "beta")

    async def test_a_copy_that_cannot_update_has_no_choice(self) -> None:
        (self.dir / "tests").mkdir()  # a development copy
        service = self.service()
        self.assertFalse(service.installable)
        self.assertFalse(service.channel_offered)
        self.assertFalse(await service.set_channel("beta"))
        self.assertFalse((self.data / "update-channel").exists())

    async def test_what_a_release_copy_keeps(self) -> None:
        """Back on Release while running a beta: the sentence, once the check has seen the release's version."""
        service = self.service(current="2.2.0")
        self.assertIsNone(service.keeps)  # nothing known before a check
        await service.check()  # release: main 2.1.0
        self.assertEqual(service.keeps, "2.2.0")
        self.choose("beta")
        self.assertIsNone(service.keeps)  # beta: the sentence is for Release only
        self.choose("release")
        self.assertEqual(service.keeps, "2.2.0")

    async def test_nothing_is_kept_when_the_release_is_not_older(self) -> None:
        service = self.service(current="2.0.0")
        await service.check()
        self.assertIsNone(service.keeps)
        service = self.service(current="2.1.0")
        await service.check()
        self.assertIsNone(service.keeps)

    async def test_the_release_version_is_main_s_even_when_beta_won(self) -> None:
        self.choose("beta")
        service = self.service(current="2.0.0")
        await service.check()
        self.assertEqual(service.release_version, "2.1.0")


if __name__ == "__main__":
    unittest.main()
