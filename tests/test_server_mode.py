"""AirGrabber without a window (`main.py --server`, app/server_mode.py), the background work it
shares with the window (app/services/background.py) and its notices (app/services/notices.py,
`GET /v1/events`)."""

from __future__ import annotations

import asyncio
import gc
import inspect
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from app.health import RECORD
from app.models import (
    AutoDownloaded,
    AutoError,
    AutoGaveUp,
    AutoMovieDownloaded,
    AutoMovieGaveUp,
    ProwlarrSetupResult,
    UpdateInfo,
)
from app.server_mode import End, ServerMode, seconds_until
from app.services.stuck_downloads import StuckWatch
from app.services.background import TASK_NAMES, background_work
from app.services.phone.server_control import ServerControl
from app.services.notices import Notices, auto_values
from app.services.phone.server import Reply, Request
from app.services.phone.service import server_details
from app.services.updates import UpdateError
from app.ui import gc_guard
from app.update_guard import WentBack

ROOT = Path(__file__).resolve().parent.parent


def _request(**query: str) -> Request:
    return Request("GET", "/v1/events", dict(query), {}, None)


class NoticesTests(unittest.IsolatedAsyncioTestCase):
    async def test_after_gives_what_came_later(self) -> None:
        notices = Notices()
        first = notices.post("forge", title="MediaForge", text="2 files renamed")
        notices.post("update_ready", version="3.30.0")
        self.assertEqual([n.kind for n in notices.after(first.id)], ["update_ready"])
        self.assertEqual(len(notices.after(0)), 2)

    async def test_an_id_from_another_run_gets_everything(self) -> None:
        notices = Notices()
        notices.post("forge", title="a", text="b")
        self.assertEqual(len(notices.after(99)), 1)

    async def test_keeps_only_the_newest(self) -> None:
        notices = Notices(keep=3)
        for number in range(5):
            notices.post("forge", title=str(number), text="")
        self.assertEqual([n.values["title"] for n in notices.after(0)], ["2", "3", "4"])
        self.assertEqual(notices.last_id, 5)

    async def test_wait_returns_a_new_one(self) -> None:
        notices = Notices()
        waiting = asyncio.create_task(notices.wait(0, 5.0))
        await asyncio.sleep(0)
        notices.post("update_available", version="3.30.0")
        found = await asyncio.wait_for(waiting, 1.0)
        self.assertEqual([n.kind for n in found], ["update_available"])

    async def test_wait_times_out_empty(self) -> None:
        self.assertEqual(await Notices().wait(0, 0.01), [])

    async def test_route(self) -> None:
        notices = Notices()
        notices.post("auto_downloaded", label="Severance S02E04", quality="1080p")
        handler = notices.routes()[("GET", "/v1/events")]
        reply = await handler(_request(after="0", run=notices.run))
        assert isinstance(reply, Reply)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body["run"], notices.run)
        self.assertEqual(reply.body["last"], 1)
        (event,) = reply.body["events"]
        self.assertEqual(event["kind"], "auto_downloaded")
        self.assertEqual(event["label"], "Severance S02E04")
        self.assertEqual(event["quality"], "1080p")
        self.assertEqual(event["id"], 1)
        # Caught up: nothing more (no wait asked).
        reply = await handler(_request(after="1", run=notices.run))
        assert isinstance(reply, Reply)
        self.assertEqual(reply.body["events"], [])

    async def test_route_another_run_starts_over(self) -> None:
        notices = Notices()
        notices.post("update_ready", version="a")
        notices.post("update_ready", version="b")
        handler = notices.routes()[("GET", "/v1/events")]
        reply = await handler(_request(after="2", run="not-this-run"))
        assert isinstance(reply, Reply)
        self.assertEqual(len(reply.body["events"]), 2)

    async def test_route_refuses_nonsense(self) -> None:
        handler = Notices().routes()[("GET", "/v1/events")]
        for query in ({"after": "x"}, {"after": "-1"}, {"wait": "soon"}, {"wait": "nan"}):
            reply = await handler(_request(**query))
            assert isinstance(reply, Reply)
            self.assertEqual(reply.status, 400, query)


# What a notice carries about its title when nothing is known (app/services/notice_ids.py).
NO_IDS_TV = {"media": "tv", "tmdb_id": None, "show_id": None, "season": None, "episode": None, "poster": None}
NO_IDS_FILM = {**NO_IDS_TV, "media": "movie"}


class AutoValuesTests(unittest.TestCase):
    def test_every_event(self) -> None:
        self.assertEqual(
            auto_values(AutoDownloaded(label="X S01E01", quality="720p")),
            ("auto_downloaded", {"label": "X S01E01", "quality": "720p", **NO_IDS_TV}),
        )
        self.assertEqual(
            auto_values(AutoGaveUp(label="X S01E02")),
            ("auto_gave_up", {"label": "X S01E02", **NO_IDS_TV}),
        )
        # With the release chooser's key (the apps' "Choose yourself…"), as the automatic downloads emit it.
        self.assertEqual(
            auto_values(AutoGaveUp(label="X S01E02", key="episode:1708")),
            ("auto_gave_up", {"label": "X S01E02", "given_key": "episode:1708", **NO_IDS_TV}),
        )
        self.assertEqual(
            auto_values(AutoMovieGaveUp(title="Dune", key="movie:438631")),
            ("auto_movie_gave_up", {"title": "Dune", "given_key": "movie:438631", **NO_IDS_FILM}),
        )
        self.assertEqual(
            auto_values(AutoMovieDownloaded(title="Dune")),
            ("auto_movie_downloaded", {"title": "Dune", "quality": None, **NO_IDS_FILM}),
        )
        self.assertEqual(
            auto_values(AutoMovieGaveUp(title="Dune")), ("auto_movie_gave_up", {"title": "Dune", **NO_IDS_FILM})
        )
        self.assertEqual(auto_values(AutoError(message="No torrent program")), ("auto_error", {"message": "No torrent program"}))

    def test_post_auto(self) -> None:
        notices = Notices()
        notices.post_auto(AutoGaveUp(label="X S01E02"))
        (notice,) = notices.after(0)
        self.assertEqual(notice.kind, "auto_gave_up")


async def _forever() -> None:
    await asyncio.Event().wait()


async def _registered() -> None:
    """The "Installed apps" entry (`UpdateService.register_install`), a stand-in."""


class FakeGuard:
    """The magnet guard's `run` and `subscribe` (app/services/program_guard.py)."""

    def __init__(self, run: Any) -> None:
        self.run = run
        self.listeners: list[Any] = []

    def subscribe(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


def _fake_services(*, started: list[str] | None = None) -> SimpleNamespace:
    """What ServerMode and background_work use of Services, each loop recorded by name."""
    names = started if started is not None else []

    def loop_for(name: str) -> Any:
        async def run(*_args: object, **_kwargs: object) -> None:
            names.append(name)
            await _forever()

        return run

    forge_ready: list[Any] = []

    async def forge_start() -> None:
        for callback in forge_ready:
            callback(forge_services)

    forge_services = SimpleNamespace(auto=SimpleNamespace(notify=lambda title, text: None))
    return SimpleNamespace(
        library=SimpleNamespace(run_periodic_sync=loop_for("library-sync")),
        download_queue=SimpleNamespace(restore=loop_for("download-queue-restore")),
        auto_download=SimpleNamespace(run_periodic=loop_for("auto-download")),
        plex=SimpleNamespace(run_periodic=loop_for("plex")),
        folder_library=SimpleNamespace(run=loop_for("folder-library")),
        phone=SimpleNamespace(run=loop_for("phone"), run_mode="window"),
        away=SimpleNamespace(run=loop_for("away")),
        download_status=SimpleNamespace(
            run_periodic=loop_for("download-status"), subscribe=lambda _listener: lambda: None
        ),
        downloads=SimpleNamespace(),
        server_control=ServerControl(),
        download_again=SimpleNamespace(entry=lambda entry, avoid=(): True),
        program_guard=FakeGuard(loop_for("program-guard")),
        moved_cleanup=SimpleNamespace(run=loop_for("moved-cleanup")),
        images=SimpleNamespace(run_pruning=loop_for("poster-prune")),
        media_tools=SimpleNamespace(run=loop_for("media-tools")),
        desktop_app=SimpleNamespace(run=loop_for("desktop-app")),
        phone_app=SimpleNamespace(run=loop_for("phone-app")),
        report_drop=SimpleNamespace(run=loop_for("report-drop")),
        forge=SimpleNamespace(when_ready=forge_ready.append, start=forge_start),
        forge_services=forge_services,
        prowlarr_setup=SimpleNamespace(run=loop_for("prowlarr-setup")),
        builtin_prowlarr=SimpleNamespace(run=loop_for("prowlarr")),
        builtin_flaresolverr=SimpleNamespace(run=loop_for("flaresolverr")),
            news=SimpleNamespace(run=loop_for("news")),
        notices=Notices(),
        settings=SimpleNamespace(
            current=SimpleNamespace(auto_update=True, stuck_swap_hours=6, open_with_player=True)
        ),
        stuck_watch=StuckWatch(),
        db_safety=SimpleNamespace(
            run=loop_for("db-backup"), take_repair=lambda: (), post_repaired=lambda repairs: None
        ),
        deleted_look=SimpleNamespace(run=loop_for("deleted-look")),
        self_check=SimpleNamespace(run=loop_for("self-check")),
        updates=SimpleNamespace(take_went_back=lambda: None, register_install=_registered),
    )


class BackgroundTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_names_and_order(self) -> None:
        work = background_work(_fake_services())  # type: ignore[arg-type]
        try:
            self.assertEqual(tuple(name for name, _ in work), TASK_NAMES)
        finally:
            for _name, coroutine in work:
                coroutine.close()

    def test_the_window_starts_the_same_work(self) -> None:
        from app.ui.main_window import MainWindow

        source = inspect.getsource(MainWindow._start)
        self.assertIn("start_background(", source)
        for name in TASK_NAMES:  # no second copy of a loop left in the window
            self.assertNotIn(f'name="{name}"', source)


class Requests:
    def __init__(self) -> None:
        self.show = False
        self.forge = False

    def show_requested(self) -> bool:
        return self.show

    def forge_requested(self) -> bool:
        return self.forge


class ServerModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tasks: list[asyncio.Task[Any]] = []

    async def asyncTearDown(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def _spawn(self, coroutine: Any, *, name: str | None = None) -> asyncio.Task[Any]:
        task = asyncio.get_running_loop().create_task(coroutine, name=name)
        self.tasks.append(task)
        return task

    def _server(self, services: SimpleNamespace, requests: Requests, **kwargs: Any) -> ServerMode:
        options: dict[str, Any] = {
            "forge_delay_s": 0.0,
            "poll_s": 0.001,
            "update_first_s": 3600.0,
        } | kwargs
        return ServerMode(services, requests, self._spawn, **options)  # type: ignore[arg-type]

    async def test_starts_everything_and_leaves_for_the_window(self) -> None:
        started: list[str] = []
        services = _fake_services(started=started)
        requests = Requests()
        server = self._server(services, requests)

        async def health() -> None:  # the health numbers' loop is no service's (app/health.py)
            started.append("health")
            await _forever()

        patcher = patch.object(RECORD, "run", health)
        patcher.start()
        self.addCleanup(patcher.stop)
        running = asyncio.create_task(server.run())
        for _ in range(50):
            await asyncio.sleep(0.001)
        self.assertEqual(services.phone.run_mode, "server")
        self.assertTrue(set(TASK_NAMES) <= set(started), started)
        self.assertIn("prowlarr", started)
        requests.show = True
        self.assertIs(await asyncio.wait_for(running, 1.0), End.WINDOW)

    async def test_a_hand_over_ends_it_for_the_window(self) -> None:
        requests = Requests()
        requests.forge = True
        server = self._server(_fake_services(), requests)
        self.assertIs(await asyncio.wait_for(server.run(), 1.0), End.FORGE)

    async def test_stop_quits(self) -> None:
        server = self._server(_fake_services(), Requests())
        running = asyncio.create_task(server.run())
        await asyncio.sleep(0.01)
        server.stop()
        server.stop(End.RESTART)  # the first reason wins
        self.assertIs(await asyncio.wait_for(running, 1.0), End.QUIT)

    async def test_forge_notifications_become_notices(self) -> None:
        services = _fake_services()
        unset = services.forge_services.auto.notify
        server = self._server(services, Requests())
        running = asyncio.create_task(server.run())
        for _ in range(500):  # MediaForge's start hands over its notify (a busy PC is slow)
            if services.forge_services.auto.notify is not unset:
                break
            await asyncio.sleep(0.01)
        services.forge_services.auto.notify("MediaForge", "3 files renamed")
        (notice,) = services.notices.after(0)
        self.assertEqual((notice.kind, notice.values["text"]), ("forge", "3 files renamed"))
        server.stop()
        await running

    async def test_a_caught_program_becomes_a_notice(self) -> None:
        from app.services.program_guard import CaughtProgram

        services = _fake_services()
        server = self._server(services, Requests())
        running = asyncio.create_task(server.run())
        await asyncio.sleep(0.01)
        (listener,) = services.program_guard.listeners
        listener(CaughtProgram("Gladiator II (2024)", "setup.exe", True, None, ()))
        (notice,) = services.notices.after(0)
        self.assertEqual(notice.kind, "program_caught")
        # The file's name too while it may still be there: "don't open it, delete it".
        self.assertEqual(
            notice.values,
            {
                "title": "Gladiator II (2024)",
                "file_may_remain": True,
                "file_name": "setup.exe",
                "again": 0,
            },
        )
        server.stop()
        await running
        self.assertEqual(services.program_guard.listeners, [])  # let go at the end

    async def test_a_caught_program_is_downloaded_again_without_that_release(self) -> None:
        from app.services.program_guard import CaughtProgram
        from tests.test_download_again import film_entry

        services = _fake_services()
        again: list[tuple[Any, tuple[str, ...]]] = []
        def entry(entry: Any, avoid: tuple[str, ...] = ()) -> bool:
            again.append((entry, avoid))
            return True

        services.download_again = SimpleNamespace(entry=entry)
        server = self._server(services, Requests())
        running = asyncio.create_task(server.run())
        await asyncio.sleep(0.01)
        (listener,) = services.program_guard.listeners
        film = film_entry()
        listener(CaughtProgram("Gladiator II (2024)", "setup.exe", False, film, ("bad.release",)))
        self.assertEqual(again, [(film, ("bad.release",))])
        (notice,) = services.notices.after(0)
        # Nothing left behind: no file name. Fetched again: the app says so.
        self.assertEqual((notice.values["file_name"], notice.values["again"]), (None, 1))
        server.stop()
        await running

    async def _notices_of_a_start(self, services: SimpleNamespace) -> list[tuple[str, Any]]:
        server = self._server(services, Requests())
        running = asyncio.create_task(server.run())
        for _ in range(20):
            await asyncio.sleep(0.001)
        server.stop()
        await running
        return [(notice.kind, dict(notice.values)) for notice in services.notices.after(0)]

    async def test_installed_apps_shows_the_version_that_runs(self) -> None:
        services = _fake_services()
        registered: list[bool] = []

        async def register() -> None:
            registered.append(True)

        services.updates.register_install = register
        await self._notices_of_a_start(services)
        self.assertEqual(registered, [True])

    async def test_open_with_is_written_by_the_server_as_settings_say(self) -> None:
        # With the desktop app no window starts (the window's start wrote it): a fresh install's Beam
        # would never be offered in Explorer's "Open with".
        from app.services import open_with

        for ticked in (True, False):
            services = _fake_services()
            services.settings.current.open_with_player = ticked
            asked: list[bool] = []

            async def apply(on: bool) -> None:
                asked.append(on)

            with patch.object(open_with, "apply", apply):
                await self._notices_of_a_start(services)
            self.assertEqual(asked, [ticked])

    async def test_going_back_to_an_older_version_is_told_once(self) -> None:
        for asked in (False, True):
            services = _fake_services()
            left: list[WentBack | None] = [WentBack(left="3.36.0", back="3.35.0", asked=asked)]
            services.updates = SimpleNamespace(
                take_went_back=lambda: left.pop() if left else None, register_install=_registered
            )
            self.assertEqual(
                await self._notices_of_a_start(services),
                [("went_back", {"left": "3.36.0", "back": "3.35.0", "asked": int(asked)})],
            )

    async def test_what_a_start_repaired_in_a_database_is_told_once(self) -> None:
        from app import db_guard
        from app.services.db_safety import DatabaseSafety

        services = _fake_services()
        taken = [(db_guard.Repair(name="airgrabber.db", how="salvage", lost=0, refilled=0, resync=True),)]
        safety = DatabaseSafety(Path("."), [], services.notices)
        safety.take_repair = lambda: taken.pop() if taken else ()  # type: ignore[method-assign]
        services.db_safety = safety
        self.assertEqual(
            await self._notices_of_a_start(services),
            [
                (
                    "database_repaired",
                    {"nothing_lost": 1, "resync": 1, "from_backup": 0, "fresh": 0, "forge": 0, "access_forgotten": 0},
                )
            ],
        )

    async def test_what_the_prowlarr_setup_did_is_told(self) -> None:
        for result, values in (
            (
                ProwlarrSetupResult(connected=True, added=("1337x", "YTS")),
                {"connected": 1, "added": "1337x, YTS"},
            ),
            (ProwlarrSetupResult(connected=True), {"connected": 1, "added": ""}),
            (ProwlarrSetupResult(added=("YTS",)), {"connected": 0, "added": "YTS"}),
            (ProwlarrSetupResult(), None),  # it did nothing: nothing to say
        ):
            services = _fake_services()

            async def run(found: ProwlarrSetupResult = result) -> ProwlarrSetupResult:
                return found

            services.prowlarr_setup = SimpleNamespace(run=run)
            expected = [] if values is None else [("prowlarr_setup", values)]
            self.assertEqual(await self._notices_of_a_start(services), expected)

    async def test_a_ready_update_restarts_at_the_hour(self) -> None:
        services = _fake_services()
        staged: list[bool] = []

        async def check() -> UpdateInfo:
            return UpdateInfo(current="3.28.0", latest="3.30.0", available=True, installable=True)

        async def stage() -> str:
            staged.append(True)
            return "3.30.0"

        services.updates = SimpleNamespace(
            check=check, stage=stage, take_went_back=lambda: None, register_install=_registered
        )
        server = self._server(
            services,
            Requests(),
            update_first_s=0.0,
            clock=lambda: datetime(2026, 11, 22, 3, 59, 59, 990_000),
        )
        self.assertIs(await asyncio.wait_for(server.run(), 2.0), End.RESTART)
        self.assertEqual(staged, [True])
        self.assertEqual([n.kind for n in services.notices.after(0)], ["update_ready"])

    async def test_a_player_open_at_the_hour_waits_for_it(self) -> None:
        services = _fake_services()

        async def check() -> UpdateInfo:
            return UpdateInfo(current="3.28.0", latest="3.30.0", available=True, installable=True)

        async def stage() -> str:
            return "3.30.0"

        services.updates = SimpleNamespace(
            check=check, stage=stage, take_went_back=lambda: None, register_install=_registered
        )
        open_for = [3]  # someone watches a film: open for three looks

        def player_open() -> bool:
            open_for[0] -= 1
            return open_for[0] >= 0

        server = self._server(
            services,
            Requests(),
            update_first_s=0.0,
            clock=lambda: datetime(2026, 11, 22, 4, 0, 0) if open_for[0] < 3 else datetime(
                2026, 11, 22, 3, 59, 59, 990_000
            ),
            player_open=player_open,
            player_poll_s=0.001,
        )
        self.assertIs(await asyncio.wait_for(server.run(), 2.0), End.RESTART)
        self.assertLess(open_for[0], 0)  # it only went once the player had closed

    async def test_a_player_open_all_that_hour_waits_for_the_next_night(self) -> None:
        services = _fake_services()

        async def check() -> UpdateInfo:
            return UpdateInfo(current="3.28.0", latest="3.30.0", available=True, installable=True)

        async def stage() -> str:
            return "3.30.0"

        services.updates = SimpleNamespace(
            check=check, stage=stage, take_went_back=lambda: None, register_install=_registered
        )
        now = [datetime(2026, 11, 22, 3, 59, 59, 990_000)]
        looks: list[datetime] = []

        def player_open() -> bool:
            looks.append(now[0])
            if len(looks) == 1:
                now[0] = datetime(2026, 11, 22, 5, 0, 0)  # the hour has passed, still open
                return True
            if len(looks) == 2:
                now[0] = datetime(2026, 11, 23, 3, 59, 59, 990_000)  # the next night
                return True
            return False

        server = self._server(
            services, Requests(), update_first_s=0.0, clock=lambda: now[0],
            player_open=player_open, player_poll_s=0.001,
        )
        with self.assertLogs("app.server_mode", "INFO") as logs:
            self.assertIs(await asyncio.wait_for(server.run(), 2.0), End.RESTART)
        self.assertTrue(any("next night" in line for line in logs.output))
        self.assertEqual(len(looks), 4)

    async def test_update_without_auto_update_is_told_once(self) -> None:
        services = _fake_services()
        services.settings.current.auto_update = False
        checks: list[int] = []

        async def check() -> UpdateInfo:
            checks.append(1)
            return UpdateInfo(current="3.28.0", latest="3.30.0", available=True, installable=True)

        services.updates = SimpleNamespace(
            check=check, take_went_back=lambda: None, register_install=_registered
        )
        server = self._server(services, Requests(), update_first_s=0.0, update_every_s=0.001)
        running = asyncio.create_task(server.run())
        while len(checks) < 3:
            await asyncio.sleep(0.001)
        server.stop()
        self.assertIs(await running, End.QUIT)
        self.assertEqual([n.kind for n in services.notices.after(0)], ["update_available"])

    async def test_a_failed_check_carries_on(self) -> None:
        services = _fake_services()
        checks: list[int] = []

        async def check() -> UpdateInfo:
            checks.append(1)
            raise UpdateError("GitHub didn't answer")

        services.updates = SimpleNamespace(
            check=check, take_went_back=lambda: None, register_install=_registered
        )
        server = self._server(services, Requests(), update_first_s=0.0, update_every_s=0.001)
        running = asyncio.create_task(server.run())
        while len(checks) < 2:
            await asyncio.sleep(0.001)
        server.stop()
        self.assertIs(await running, End.QUIT)
        self.assertEqual(services.notices.after(0), [])


class InTheImageTests(ServerModeTests):
    """What the server does more in the Docker image; all the rest is the same."""

    def setUp(self) -> None:
        patcher = patch("app.server_mode.in_image", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.alive = Path(folder.name) / "alive"

    def _server(self, services: SimpleNamespace, requests: Requests, **kwargs: Any) -> ServerMode:
        services.phone.running = getattr(services.phone, "running", True)
        if not hasattr(services.settings.current, "phone_connection_on"):
            services.settings.current.phone_connection_on = True
        return super()._server(services, requests, alive_file=self.alive, alive_every_s=0.001, **kwargs)

    async def _run_for_a_moment(self, services: SimpleNamespace) -> None:
        server = self._server(services, Requests())
        running = asyncio.create_task(server.run())
        await asyncio.sleep(0.02)
        server.stop()
        await asyncio.wait_for(running, 1.0)

    async def test_the_phone_connection_goes_on_before_anything_starts(self) -> None:
        """Off is the default, and there is no window to switch it on in: no device could pair."""
        started: list[str] = []
        services = _fake_services(started=started)
        services.settings.current.phone_connection_on = False
        changes: list[tuple[dict[str, Any], list[str]]] = []

        async def update(**values: Any) -> None:
            changes.append((values, list(started)))

        services.settings.update = update
        await self._run_for_a_moment(services)
        self.assertEqual(changes, [({"phone_connection_on": True}, [])])

    async def test_the_sign_of_life_is_there_only_while_devices_can_connect(self) -> None:
        services = _fake_services()
        services.phone.running = False
        await self._run_for_a_moment(services)
        self.assertFalse(self.alive.exists())
        services.phone.running = True
        await self._run_for_a_moment(services)
        self.assertTrue(self.alive.exists())


class NotInTheImageTests(ServerModeTests):
    async def test_the_phone_connection_and_the_disk_are_left_alone(self) -> None:
        """A Windows PC's server: whether phones may connect is Settings' own choice there."""
        services = _fake_services()
        services.settings.current.phone_connection_on = False
        services.settings.update = AsyncMock()
        services.phone.running = True
        with tempfile.TemporaryDirectory() as folder:
            alive = Path(folder) / "alive"
            server = self._server(services, Requests(), alive_file=alive, alive_every_s=0.001)
            running = asyncio.create_task(server.run())
            await asyncio.sleep(0.02)
            server.stop()
            await asyncio.wait_for(running, 1.0)
            self.assertFalse(alive.exists())
        services.settings.update.assert_not_called()


class SecondsUntilTests(unittest.TestCase):
    def test_later_today(self) -> None:
        self.assertEqual(seconds_until(datetime(2026, 11, 22, 3, 0), 4), 3600.0)

    def test_tomorrow_once_past(self) -> None:
        self.assertEqual(seconds_until(datetime(2026, 11, 22, 4, 0), 4), 24 * 3600.0)
        self.assertEqual(seconds_until(datetime(2026, 11, 22, 23, 0), 4), 5 * 3600.0)


class GcOnTheLoopTests(unittest.TestCase):
    def tearDown(self) -> None:
        gc_guard.stop()

    def test_collects_on_the_loops_timer(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            gc_guard.start_on_loop(loop, tick_ms=1)
            self.assertFalse(gc.isenabled())
            before = gc.get_stats()[0]["collections"]
            loop.run_until_complete(asyncio.sleep(0.05))
            self.assertGreater(gc.get_stats()[0]["collections"], before)
        finally:
            loop.close()


class HelloServerTests(unittest.TestCase):
    def test_server_details(self) -> None:
        details = server_details("server")
        self.assertEqual(details["kind"], "server")
        self.assertIn(details["platform"], ("windows", "linux", "macos", "other"))
        self.assertIsInstance(details["in_image"], bool)


class OptionsTests(unittest.TestCase):
    def test_server_flag(self) -> None:
        import main

        self.assertTrue(main.parse_options(["--server"]).server)
        self.assertFalse(main.parse_options([]).server)


class NoTkTests(unittest.TestCase):
    def test_the_server_path_imports_no_tk(self) -> None:
        code = (
            "import sys\n"
            "import app.services, app.server_mode, app.ui.gc_guard, app.ui.tasks, app.ui.quit_watchdog\n"
            "bad = sorted(m for m in sys.modules if m.split('.')[0] in "
            "('tkinter', '_tkinter', 'customtkinter', 'async_tkinter_loop', 'pystray'))\n"
            "print(','.join(bad))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertEqual(result.stdout.strip(), "")

    def test_the_servers_shutdown_needs_no_tk(self) -> None:
        """The Docker image has no Tk: an import of it while closing left the databases open and the
        process hanging until Docker killed it (the first real run, 2026-12-31)."""
        code = (
            "import asyncio, sys\n"
            "for name in ('tkinter', '_tkinter', 'customtkinter', 'async_tkinter_loop', 'pystray'):\n"
            "    sys.modules[name] = None\n"  # importing one raises ImportError
            "from types import SimpleNamespace\n"
            "import app.services, app.server_mode, main\n"
            "closed = []\n"
            "async def aclose(): closed.append(True)\n"
            "asyncio.run(main._close_forge(SimpleNamespace(forge=SimpleNamespace(aclose=aclose))))\n"
            "print(len(closed))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertEqual(result.stdout.strip(), "1")


if __name__ == "__main__":
    unittest.main()
