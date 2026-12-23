"""What slows down or waits on battery (app/power.py): each background loop, with `on_battery`
faked."""

from __future__ import annotations

import asyncio
import time
import unittest
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from app import power
from app.services import download_status
from app.services.auto_download import AutoDownloadService
from app.services.download_status import DownloadStatusService
from app.services.folder_library.service import FolderLibraryService
from app.services.library import LibraryService
from app.services.media_tools import MediaTools
from app.services.plex import PlexService


class Stop(BaseException):
    """Ends a loop under test."""


def bare(kind: type, **attributes: Any) -> Any:
    """A service with only what its loop uses (a class attribute stands in for a property)."""
    stand_in = type(f"Bare{kind.__name__}", (kind,), {})
    service: Any = object.__new__(stand_in)
    for name, value in attributes.items():
        if isinstance(getattr(kind, name, None), property):
            setattr(stand_in, name, value)
        else:
            setattr(service, name, value)
    return service


class PaceTests(unittest.IsolatedAsyncioTestCase):
    async def waited(self, start: Any, *, battery: bool) -> list[float]:
        waits: list[float] = []

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            if seconds >= 60:
                raise Stop

        with (
            patch.object(power, "on_battery", lambda: battery),
            patch("asyncio.sleep", sleep),
            self.assertRaises(Stop),
        ):
            await start(sleep)
        return waits

    async def test_the_calendar_sync(self) -> None:
        service = bare(LibraryService, sync=AsyncMock())

        for battery, wait in ((False, 3600.0), (True, 7200.0)):
            waits = await self.waited(
                lambda _sleep: service.run_periodic_sync(
                    interval=timedelta(hours=1), initial_delay=0
                ),
                battery=battery,
            )
            self.assertEqual(waits[-1], wait)

    async def test_the_automatic_downloads(self) -> None:
        service = bare(AutoDownloadService, run_once=AsyncMock())

        waits = await self.waited(lambda _sleep: service.run_periodic(600.0), battery=True)

        self.assertEqual(waits, [1200.0])

    async def test_plexs_check(self) -> None:
        async def start(sleep: Any) -> None:
            service = bare(PlexService, connected=True, check=AsyncMock(), _sleep=sleep)
            await service.run_periodic(1800.0)

        self.assertEqual(await self.waited(start, battery=True), [3600.0])

    def test_the_downloads_progress_only_while_its_page_is_hidden(self) -> None:
        service = bare(DownloadStatusService, _visible=False, latest=None, _watchers={}, _clock=time.monotonic)
        with patch.object(power, "on_battery", lambda: True):
            self.assertEqual(service.interval(), download_status.IDLE_INTERVAL_S * 2)
            service._visible = True
            self.assertEqual(service.interval(), download_status.VISIBLE_INTERVAL_S)


class WaitingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.battery = True
        self.waits: list[float] = []
        patcher = patch.object(power, "on_battery", lambda: self.battery)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def sleep(self, seconds: float) -> None:
        """Plugged in after two looks; the loop ends at its long wait."""
        self.waits.append(seconds)
        if len(self.waits) == 2:
            self.battery = False
        elif len(self.waits) > 2:
            raise Stop

    async def test_the_folder_librarys_timed_check_waits(self) -> None:
        checked: list[bool] = []

        async def check() -> None:
            checked.append(self.battery)

        service = bare(
            FolderLibraryService, load=AsyncMock(), _on=lambda: True, check=check, _sleep=self.sleep
        )

        with self.assertRaises(Stop):
            await asyncio.wait_for(service.run(), 5)

        self.assertEqual(checked, [False])  # once, and only once the charger was back
        self.assertEqual(self.waits[:2], [power.MAINS_LOOK_S] * 2)

    async def test_the_video_tools_fetch_waits(self) -> None:
        fetched: list[bool] = []

        async def ensure() -> bool:
            fetched.append(self.battery)
            return True

        tools = bare(
            MediaTools,
            complete=lambda: False,
            present=lambda: False,
            ensure=ensure,
            _tell=AsyncMock(),
            _sleep=self.sleep,
        )

        await asyncio.wait_for(tools.run(), 5)

        self.assertEqual(fetched, [False])


if __name__ == "__main__":
    unittest.main()
