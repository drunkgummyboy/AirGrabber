"""main.py's command line: `--tray` starts with only the tray icon showing; `--setup-qbittorrent`
only sets qBittorrent up; `--forge [--confirm] [--preset NAME] PATH…` is a Forge request, handed to a
running AirGrabber before logging and the package check (app/single_instance.py's mailbox)."""

from __future__ import annotations

import asyncio
import functools
import os
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import main
from app import desktop_install
from app.i18n import set_language
from app.config import DATA_DIR_ENV, AppPaths
from app.single_instance import ForgeRequest, InstanceLock, hand_over, take_requests
from main import Options, parse_options
from tests.on_windows import WINDOWS_ONLY

FILE = "C:\\Media\\Alex.S01E01.mkv"


class ParseOptionsTests(unittest.TestCase):
    def test_options(self) -> None:
        cases: dict[tuple[str, ...], Options] = {
            (): Options(tray=False),
            ("--tray",): Options(tray=True),
            ("--tray", "--something-newer"): Options(tray=True),  # unknown ones are ignored
            ("stray",): Options(paths=("stray",)),  # kept, but no Forge request without --forge
            # install.ps1, right after installing qBittorrent (tests/test_qbittorrent_setup.py).
            ("--setup-qbittorrent",): Options(setup_qbittorrent=True),
            # The right-click menu (one process per selected file).
            ("--forge", "--confirm", "--preset", "Plex", FILE): Options(
                forge=True, confirm=True, preset="Plex", paths=(FILE,)
            ),
            # The "MediaForge" shortcut: MediaForge's page.
            ("--forge",): Options(forge=True),
            ("--forge", "a", "--tray", "b", "--something-newer"): Options(
                tray=True, forge=True, paths=("a", "b")
            ),
            ("--forge", "--preset", "-Kodi-", FILE): Options(forge=True, preset="-Kodi-", paths=(FILE,)),
            ("--forge", "--preset=Plex Movies"): Options(forge=True, preset="Plex Movies"),
            ("--forge", "--preset"): Options(forge=True),  # no name: none
            ("--forge", "--preset", ""): Options(forge=True),
            # install.ps1 on a new install (D8), and its opposite.
            ("--forge-menu", "on"): Options(forge_menu="on"),
            ("--forge-menu=off",): Options(forge_menu="off"),
            ("--forge-menu",): Options(forge_menu=""),  # no word: refused by the action itself
            # Explorer's "Open with" AirGrabber player (app/services/open_with.py).
            ("--play", FILE): Options(play=FILE),
            ("--play",): Options(),  # nothing to play
            ("--play", FILE, "--tray"): Options(tray=True, play=FILE),
            # install.ps1, once the packages are in (app/services/media_tools.py).
            ("--fetch-tools",): Options(fetch_tools=True),
            # install.ps1 -NoProwlarr (app/services/builtin_prowlarr.py).
            ("--builtin-prowlarr", "off"): Options(builtin_prowlarr="off"),
            ("--builtin-prowlarr",): Options(builtin_prowlarr=""),  # refused by the action
            # Stage 5's one-PC install: start as the server with Windows (app/services/startup.py).
            ("--start-with-windows", "server"): Options(start_with_windows="server"),
            ("--start-with-windows",): Options(start_with_windows=""),  # refused by the action
            # The move off the Microsoft Store's Python (app/store_move.py): the new Python's own step.
            ("--moved-from-store", "C:\\Packages\\x"): Options(moved_from_store="C:\\Packages\\x"),
            ("--moved-from-store", ""): Options(moved_from_store=""),  # no library of the Store's
            ("--moved-from-store",): Options(moved_from_store=""),
        }
        for argv, expected in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(parse_options(argv), expected)

    def test_the_forge_request(self) -> None:
        self.assertIsNone(parse_options(()).forge_request)
        self.assertIsNone(parse_options(("--confirm", FILE)).forge_request)  # only with --forge
        self.assertEqual(
            parse_options(("--forge", "--confirm", "--preset", "Plex", FILE)).forge_request,
            ForgeRequest(paths=(os.path.abspath(FILE),), preset="Plex", confirm=True),
        )
        self.assertEqual(parse_options(("--forge",)).forge_request, ForgeRequest())

    def test_the_play_request(self) -> None:
        self.assertIsNone(parse_options(()).request)
        self.assertEqual(
            parse_options(("--play", FILE)).request,
            ForgeRequest(paths=(os.path.abspath(FILE),), forge=False, play=True),
        )
        self.assertEqual(
            parse_options(("--play", "Holiday 2025.mp4")).request,
            ForgeRequest(
                paths=(os.path.join(os.getcwd(), "Holiday 2025.mp4"),), forge=False, play=True
            ),
        )
        self.assertEqual(  # the Forge request as before
            parse_options(("--forge", FILE)).request, parse_options(("--forge", FILE)).forge_request
        )

    def test_paths_are_made_absolute(self) -> None:
        # The running copy that takes the request has another working folder.
        request = parse_options(("--forge", "Alex.mkv")).forge_request
        assert request is not None
        self.assertEqual(request.paths, (os.path.join(os.getcwd(), "Alex.mkv"),))


class _FakeLock:
    def __init__(self, *, acquired: bool, answers: bool = True) -> None:
        self.acquired = acquired
        self.answers = answers
        self.shown = False
        self.released = False

    def acquire(self) -> bool:
        return self.acquired

    def signal_show(self) -> bool:
        self.shown = True
        return True

    def ask_to_show(self, answer_s: float = 5.0) -> bool:
        self.shown = True
        return self.answers

    def show_requested(self) -> bool:
        return False

    def release(self) -> None:
        self.released = True


class MainTests(unittest.TestCase):
    """main() up to the package check, against a temporary data folder; nothing real starts."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        self.patch(mock.patch.dict(os.environ, {DATA_DIR_ENV: str(self.data_dir)}))
        self.logging = self.patch(mock.patch.object(main, "configure_logging"))
        self.app_id = self.patch(mock.patch.object(main, "set_process_app_id"))
        self.requirements = self.patch(mock.patch.object(main, "ensure_requirements", return_value=False))
        self.run_app = self.patch(mock.patch.object(main, "_run", side_effect=AssertionError("no app")))

    def patch(self, patcher: Any) -> Any:
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def main(self, *argv: str) -> int:
        with mock.patch.object(sys, "argv", ["main.py", *argv]):
            return main.main()

    def test_a_start_that_went_back_starts_afresh_with_the_same_arguments(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", return_value=True) as guard,
            mock.patch.object(main, "_relaunch") as relaunch,
        ):
            self.assertEqual(self.main("--tray"), 0)
        guard.assert_called_once_with(
            Path(main.__file__).resolve().parent, AppPaths(self.data_dir).databases
        )
        relaunch.assert_called_once_with(["--tray"])
        lock.release.assert_called()
        self.requirements.assert_not_called()

    def test_the_guard_runs_before_the_package_check(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        order = mock.MagicMock()
        order.ensure_requirements.return_value = False
        order.before_start.return_value = False
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", order.before_start),
            mock.patch.object(main, "ensure_requirements", order.ensure_requirements),
        ):
            self.main()
        self.assertEqual(
            [call[0] for call in order.mock_calls], ["before_start", "ensure_requirements"]
        )

    def test_the_databases_are_checked_after_the_guard_and_before_the_package_check(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        order = mock.MagicMock()
        order.ensure_requirements.return_value = False
        order.before_start.return_value = False
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", order.before_start),
            mock.patch("app.db_guard.at_start", order.at_start),
            mock.patch.object(main, "ensure_requirements", order.ensure_requirements),
        ):
            self.main()
        self.assertEqual(
            [call[0] for call in order.mock_calls], ["before_start", "at_start", "ensure_requirements"]
        )
        order.at_start.assert_called_once_with(self.data_dir, AppPaths(self.data_dir).databases)

    def test_a_start_that_went_back_checks_nothing_in_the_old_process(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", return_value=True),
            mock.patch.object(main, "_relaunch"),
            mock.patch("app.db_guard.at_start") as checked,
        ):
            self.main("--tray")
        checked.assert_not_called()

    @WINDOWS_ONLY
    def test_a_handed_over_request_never_logs_or_checks_packages(self) -> None:
        with (
            mock.patch.object(main, "hand_over", return_value=None) as handed,
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no second lock")),
        ):
            self.assertEqual(self.main("--forge", "--confirm", "--preset", "Plex", FILE), 0)
        self.assertEqual(handed.call_args.args, (self.data_dir, ForgeRequest((FILE,), "Plex", True)))
        self.logging.assert_not_called()
        self.requirements.assert_not_called()
        self.app_id.assert_not_called()
        self.assertFalse((self.data_dir / "logs").exists())  # not even the folders

    @unittest.skipUnless(sys.platform == "win32", "named kernel objects are Windows-only")
    def test_a_real_hand_over_to_a_copy_that_is_busy(self) -> None:
        names = f"Local\\AirGrabberTest-{uuid.uuid4().hex}"
        names_args = (names, f"{names}-show", f"{names}-forge")
        running = InstanceLock(*names_args, data_dir=self.data_dir)
        self.addCleanup(running.release)
        self.assertTrue(running.acquire())
        sender = functools.partial(
            hand_over,
            lock_factory=lambda: InstanceLock(*names_args, data_dir=self.data_dir),
            wait_s=0.2,
        )
        with mock.patch.object(main, "hand_over", sender):
            self.assertEqual(self.main("--forge", "--confirm", FILE), 0)
        self.logging.assert_not_called()
        self.assertTrue(running.forge_requested())
        self.assertEqual(running.take_requests(), [ForgeRequest((FILE,), None, True)])

    def test_a_start_that_became_airgrabber_goes_on_with_its_lock(self) -> None:
        lock = _FakeLock(acquired=True)
        with (
            mock.patch.object(main, "hand_over", return_value=lock),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("its own lock")),
        ):
            self.assertEqual(self.main("--forge", FILE), 1)  # the (faked) package check fails
        self.logging.assert_called_once()
        self.app_id.assert_called_once()
        self.requirements.assert_called_once()
        self.assertTrue(lock.released)

    @WINDOWS_ONLY
    def test_a_first_start_keeps_the_request(self) -> None:
        lock = _FakeLock(acquired=True)
        self.requirements.return_value = True
        self.run_app.side_effect = None
        self.run_app.return_value = 0
        with mock.patch.object(main, "hand_over", return_value=lock):
            self.assertEqual(self.main("--forge", "--confirm", FILE), 0)
        self.assertIs(self.run_app.call_args.args[1], lock)
        # The app gets it: it starts hidden and shows only the confirm window (F-21).
        self.assertEqual(
            self.run_app.call_args.kwargs,
            {"start_hidden": False, "forge_request": ForgeRequest((FILE,), None, True)},
        )

    @WINDOWS_ONLY
    def test_a_play_is_handed_over_like_a_forge_request(self) -> None:
        with mock.patch.object(main, "hand_over", return_value=None) as handed:
            self.assertEqual(self.main("--play", FILE), 0)
        self.assertEqual(
            handed.call_args.args, (self.data_dir, ForgeRequest((FILE,), forge=False, play=True))
        )
        self.logging.assert_not_called()

    @WINDOWS_ONLY
    def test_a_first_start_for_a_play_keeps_it(self) -> None:
        lock = _FakeLock(acquired=True)
        self.requirements.return_value = True
        self.run_app.side_effect = None
        self.run_app.return_value = 0
        with mock.patch.object(main, "hand_over", return_value=lock):
            self.assertEqual(self.main("--play", FILE), 0)
        self.assertEqual(
            self.run_app.call_args.kwargs,
            {"start_hidden": False, "forge_request": ForgeRequest((FILE,), forge=False, play=True)},
        )

    def test_a_plain_start_carries_no_request(self) -> None:
        lock = _FakeLock(acquired=True)
        self.requirements.return_value = True
        self.run_app.side_effect = None
        self.run_app.return_value = 0
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", return_value=lock),
        ):
            self.assertEqual(self.main("--tray", "--confirm", FILE), 0)  # no --forge
        self.assertEqual(self.run_app.call_args.kwargs, {"start_hidden": True, "forge_request": None})

    def test_a_plain_second_start_still_shows_the_window(self) -> None:
        lock = _FakeLock(acquired=False)
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", return_value=lock) as make_lock,
        ):
            self.assertEqual(self.main(), 0)
        self.assertEqual(make_lock.call_args.kwargs, {"data_dir": self.data_dir})
        self.assertTrue(lock.shown)
        self.assertTrue(lock.released)
        self.requirements.assert_not_called()

    def test_a_start_while_the_running_copy_closes_starts_after_it(self) -> None:
        # The running copy doesn't answer (it is closing); once it lets go this start runs.
        locks = iter([_FakeLock(acquired=False, answers=False), _FakeLock(acquired=True)])
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", side_effect=lambda **_kw: next(locks)),
        ):  # one real 0.25 s poll
            self.assertEqual(self.main(), 1)  # the package check (patched to fail) was reached
        self.requirements.assert_called_once()

    def test_a_request_that_cannot_be_written_shows_the_window(self) -> None:
        lock = _FakeLock(acquired=False)
        with (
            mock.patch.object(main, "hand_over", side_effect=PermissionError),
            mock.patch.object(main, "InstanceLock", return_value=lock),
        ):
            self.assertEqual(self.main("--forge", FILE), 0)
        self.assertTrue(lock.shown)

    def test_setting_qbittorrent_up_hands_nothing_over(self) -> None:
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "_setup_qbittorrent", return_value=0) as setup,
        ):
            self.assertEqual(self.main("--setup-qbittorrent", "--forge", FILE), 0)
        setup.assert_called_once()
        self.assertEqual(take_requests(self.data_dir), [])

    def test_the_menu_action_needs_no_lock_and_hands_nothing_over(self) -> None:
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no lock")),
            mock.patch.object(main, "_forge_menu", return_value=0) as menu,
        ):
            self.assertEqual(self.main("--forge-menu", "on", "--forge", FILE), 0)
        self.assertEqual(menu.call_args.args[1], "on")
        self.logging.assert_called_once()
        self.run_app.assert_not_called()
        self.assertEqual(take_requests(self.data_dir), [])

    def test_the_menu_action_runs_after_the_package_check(self) -> None:
        action = mock.AsyncMock(return_value=0)
        with mock.patch("app.forge.context_menu.menu_action", action):
            self.assertEqual(self.main("--forge-menu", "off"), 1)  # the (faked) check fails
            action.assert_not_called()
            self.requirements.return_value = True
            self.assertEqual(self.main("--forge-menu", "off"), 0)
        self.assertEqual(action.call_args.args[1:], ("off",))
        action.side_effect = OSError("broken")
        with mock.patch("app.forge.context_menu.menu_action", action), self.assertLogs("airgrabber", "ERROR"):
            self.assertEqual(self.main("--forge-menu", "on"), 1)


    # `--fetch-tools` (install.ps1): the video tools only, after the package check; no lock,
    # no hand-over, no window; never a live download (fetch_once is faked).
    def test_fetching_the_tools_needs_no_lock_and_hands_nothing_over(self) -> None:
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no lock")),
            mock.patch.object(main, "_fetch_tools", return_value=0) as fetch,
        ):
            self.assertEqual(self.main("--fetch-tools", "--forge", FILE), 0)
        fetch.assert_called_once()
        self.run_app.assert_not_called()
        self.assertEqual(take_requests(self.data_dir), [])

    # `--start-with-windows tray|server|off`: the shortcut only; no lock, no hand-over, no window;
    # never the real Startup folder (set_enabled is faked).
    def test_start_with_windows_needs_no_lock_and_hands_nothing_over(self) -> None:
        set_enabled = mock.AsyncMock()
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no lock")),
            mock.patch("app.services.startup.set_enabled", set_enabled),
        ):
            self.assertEqual(self.main("--start-with-windows", "server"), 0)
            set_enabled.assert_awaited_once_with(True, server=True)
            set_enabled.reset_mock()
            self.assertEqual(self.main("--start-with-windows", "off"), 0)
            set_enabled.assert_awaited_once_with(False, server=False)
            set_enabled.reset_mock()
            with self.assertLogs("airgrabber", "WARNING"):
                self.assertEqual(self.main("--start-with-windows", "sometimes"), 1)
            set_enabled.assert_not_called()
        self.run_app.assert_not_called()

    def test_start_with_windows_says_when_it_failed(self) -> None:
        from app.services.startup import StartupError

        failing = mock.AsyncMock(side_effect=StartupError("could not"))
        with (
            mock.patch("app.services.startup.set_enabled", failing),
            self.assertLogs("airgrabber", "ERROR"),
        ):
            self.assertEqual(self.main("--start-with-windows", "tray"), 1)

    # `--moved-from-store SRC` (app/store_move.py): the new Python's step of the move, run by the
    # Store Python's start; no lock, no hand-over, no window; never the real library or shortcuts.
    def test_the_step_on_the_new_python_brings_the_library_and_points_the_shortcuts(self) -> None:
        links = mock.AsyncMock(return_value=2)
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no lock")),
            mock.patch.object(main, "store_python", return_value=False),
            mock.patch("app.store_move.adopt", return_value=0) as adopt,
            mock.patch("app.services.store_move_links.repoint", links),
        ):
            self.assertEqual(self.main("--moved-from-store", "C:\\Packages\\x"), 0)
        self.assertEqual(adopt.call_args.args[:2], ("C:\\Packages\\x", self.data_dir))
        links.assert_awaited_once()
        self.run_app.assert_not_called()

    def test_the_step_without_a_library_of_the_stores_brings_none(self) -> None:
        with (
            mock.patch.object(main, "store_python", return_value=False),
            mock.patch("app.store_move.adopt", return_value=0) as adopt,
            mock.patch("app.services.store_move_links.repoint", mock.AsyncMock(return_value=0)),
        ):
            self.assertEqual(self.main("--moved-from-store"), 0)
        self.assertIsNone(adopt.call_args.args[0])

    def test_a_failed_step_points_no_shortcut_and_says_why_in_its_exit_code(self) -> None:
        links = mock.AsyncMock(return_value=0)
        with (
            mock.patch.object(main, "store_python", return_value=False),
            mock.patch("app.store_move.adopt", return_value=4),
            mock.patch("app.services.store_move_links.repoint", links),
        ):
            self.assertEqual(self.main("--moved-from-store", "x"), 4)
        links.assert_not_called()

    def test_shortcuts_that_cannot_be_pointed_do_not_undo_the_move(self) -> None:
        with (
            mock.patch.object(main, "store_python", return_value=False),
            mock.patch("app.store_move.adopt", return_value=0),
            mock.patch("app.services.store_move_links.repoint", mock.AsyncMock(side_effect=OSError("no"))),
            self.assertLogs("airgrabber", "WARNING"),
        ):
            self.assertEqual(self.main("--moved-from-store", "x"), 0)

    def test_the_step_never_runs_on_the_stores_python_itself(self) -> None:
        with (
            mock.patch.object(main, "store_python", return_value=True),
            mock.patch("app.store_move.adopt", side_effect=AssertionError("not here")),
        ):
            self.assertEqual(self.main("--moved-from-store", "x"), 1)

    # The move itself, at a plain start (app/store_move.py): after the lock and the way back's check,
    # before the databases and the package check; never for a hand-over; the new Python then starts.
    def test_a_plain_start_moves_before_the_databases_and_the_package_check(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        order = mock.MagicMock()
        order.before_start.return_value = False
        order.moved.return_value = True
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", order.before_start),
            mock.patch("app.store_move.moved", order.moved),
            mock.patch("app.db_guard.at_start", order.at_start),
            mock.patch.object(main, "ensure_requirements", order.ensure_requirements),
        ):
            self.assertEqual(self.main("--tray"), 0)
        self.assertEqual([call[0] for call in order.mock_calls], ["before_start", "moved"])
        self.assertEqual(order.moved.call_args.args[2], ["--tray"])
        self.assertFalse(order.moved.call_args.kwargs["visible"])
        lock.release.assert_called()

    def test_a_start_with_a_window_shows_the_move(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", return_value=False),
            mock.patch("app.store_move.moved", return_value=True) as moved,
        ):
            self.assertEqual(self.main(), 0)
        self.assertTrue(moved.call_args.kwargs["visible"])

    def test_a_start_that_goes_on_after_a_failed_move_runs_as_before(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", return_value=False),
            mock.patch("app.store_move.moved", return_value=False),
        ):
            self.main()
        self.requirements.assert_called_once()

    def test_a_way_back_start_moves_nothing(self) -> None:
        lock = mock.MagicMock()
        lock.acquire.return_value = True
        with (
            mock.patch.object(main, "InstanceLock", return_value=lock),
            mock.patch.object(main, "before_start", return_value=True),
            mock.patch.object(main, "_relaunch"),
            mock.patch("app.store_move.moved", side_effect=AssertionError("not before the way back")),
        ):
            self.assertEqual(self.main("--tray"), 0)

    def test_a_first_start_that_carries_a_request_moves_nothing(self) -> None:
        lock = _FakeLock(acquired=True)
        with (
            mock.patch.object(main, "hand_over", return_value=lock),
            mock.patch("app.store_move.moved", side_effect=AssertionError("a request is no plain start")),
        ):
            self.main("--forge", FILE)

    def test_a_start_through_a_shortcut_that_still_has_the_stores_python_is_forwarded(self) -> None:
        with (
            mock.patch("app.store_move.forwarded", return_value=True) as forwarded,
            mock.patch.object(main, "hand_over", side_effect=AssertionError("forwarded first")),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no lock")),
        ):
            self.assertEqual(self.main("--forge", FILE), 0)
        self.assertEqual(forwarded.call_args.args[2], ["--forge", FILE])

    # `--builtin-prowlarr on|off` (install.ps1 -NoProwlarr): the choice only; no lock, no
    # hand-over, no window; never the real database (store_choice is faked).
    def test_the_prowlarr_choice_needs_no_lock_and_hands_nothing_over(self) -> None:
        store = mock.AsyncMock(return_value=0)
        with (
            mock.patch.object(main, "hand_over", side_effect=AssertionError("no hand-over")),
            mock.patch.object(main, "InstanceLock", side_effect=AssertionError("no lock")),
            mock.patch("app.services.builtin_prowlarr.store_choice", store),
        ):
            self.assertEqual(self.main("--builtin-prowlarr", "off"), 1)  # the (faked) check fails
            store.assert_not_called()
            self.requirements.return_value = True
            self.assertEqual(self.main("--builtin-prowlarr", "off"), 0)
            store.assert_awaited_once()
            self.assertEqual(store.await_args_list[0].args[1], False)
            with self.assertLogs("airgrabber", "WARNING"):
                self.assertEqual(self.main("--builtin-prowlarr", "maybe"), 1)
            store.side_effect = OSError("secret-Alex")
            with self.assertLogs("airgrabber", "ERROR") as logs:
                self.assertEqual(self.main("--builtin-prowlarr", "on"), 1)
        self.assertNotIn("Alex", chr(10).join(logs.output))  # the type only
        self.run_app.assert_not_called()

    def test_fetching_the_tools_runs_after_the_package_check(self) -> None:
        fetch = mock.AsyncMock(return_value=0)
        with mock.patch("app.services.media_tools.fetch_once", fetch):
            self.assertEqual(self.main("--fetch-tools"), 1)  # the (faked) check fails
            fetch.assert_not_called()
            self.requirements.return_value = True
            self.assertEqual(self.main("--fetch-tools"), 0)
            fetch.return_value = 1
            self.assertEqual(self.main("--fetch-tools"), 1)
        fetch.side_effect = OSError(r"C:\Users\Alex\secret")
        with (
            mock.patch("app.services.media_tools.fetch_once", fetch),
            self.assertLogs("airgrabber", "ERROR") as logs,
        ):
            self.assertEqual(self.main("--fetch-tools"), 1)
        self.assertNotIn("Alex", "\n".join(logs.output))  # the type only


class ExitIfStuckTests(unittest.TestCase):
    """After Quit, a thread that never ends (no daemon) mustn't keep a hidden python process
    alive: the process then ends with main's exit code. Seams only: nothing really exits."""

    @staticmethod
    def thread(*, daemon: bool = False, alive: bool = True) -> Any:
        fake = mock.Mock(spec=threading.Thread)
        fake.daemon = daemon
        fake.is_alive.return_value = alive
        return fake

    def test_only_the_main_thread_returns_the_code(self) -> None:
        exit_now = mock.Mock()
        code = main._exit_if_stuck(3, threads=lambda: [threading.main_thread()], exit_now=exit_now)
        self.assertEqual(code, 3)
        exit_now.assert_not_called()

    def test_daemon_and_finished_threads_dont_count(self) -> None:
        exit_now = mock.Mock()
        others = [threading.main_thread(), self.thread(daemon=True), self.thread(alive=False)]
        self.assertEqual(main._exit_if_stuck(0, threads=lambda: others, exit_now=exit_now), 0)
        exit_now.assert_not_called()

    def test_a_stuck_thread_ends_the_process_with_the_same_code(self) -> None:
        exit_now = mock.Mock()
        stuck = [threading.main_thread(), self.thread(), self.thread()]
        with (
            mock.patch("logging.shutdown") as shutdown,
            self.assertLogs("airgrabber", "WARNING") as logs,
        ):
            main._exit_if_stuck(1, threads=lambda: stuck, exit_now=exit_now)
        exit_now.assert_called_once_with(1)
        shutdown.assert_called_once_with()
        self.assertIn("2 thread(s)", logs.output[0])


class ClosePlayerTests(unittest.IsolatedAsyncioTestCase):
    """main.py's shutdown closes AirGrabber's player too (when Quit didn't), bounded."""

    def window(self, aclose: Any) -> Any:
        return SimpleNamespace(player=SimpleNamespace(aclose=aclose))

    async def test_closes_the_player(self) -> None:
        aclose = mock.AsyncMock()
        await main._close_player(self.window(aclose))
        aclose.assert_awaited_once()

    async def test_a_slow_player_is_given_up_on(self) -> None:
        async def slow() -> None:
            await asyncio.sleep(10)

        with (
            mock.patch("app.ui.forge_link.PLAYER_CLOSE_S", 0.05),
            self.assertLogs("airgrabber", "WARNING"),
        ):
            await asyncio.wait_for(main._close_player(self.window(slow)), 2.0)

    async def test_a_failing_close_never_raises(self) -> None:
        with self.assertLogs("airgrabber", "ERROR"):
            await main._close_player(self.window(mock.AsyncMock(side_effect=OSError("pipe"))))


class CloseForgeTests(unittest.IsolatedAsyncioTestCase):
    """main.py's shutdown closes Forge first, bounded: a slow renamer can't hold quitting up."""

    def services(self, aclose: Any) -> Any:
        return SimpleNamespace(forge=SimpleNamespace(aclose=aclose))

    async def test_closes_forge(self) -> None:
        aclose = mock.AsyncMock()
        await main._close_forge(self.services(aclose))
        aclose.assert_awaited_once()

    async def test_a_slow_forge_is_given_up_on(self) -> None:
        async def slow() -> None:
            await asyncio.sleep(10)

        with (
            mock.patch("app.ui.forge_link.FORGE_CLOSE_S", 0.05),
            self.assertLogs("airgrabber", "WARNING"),
        ):
            await asyncio.wait_for(main._close_forge(self.services(slow)), 2.0)

    async def test_a_failing_close_never_raises(self) -> None:
        with self.assertLogs("airgrabber", "ERROR"):
            await main._close_forge(self.services(mock.AsyncMock(side_effect=OSError("disk"))))


if __name__ == "__main__":
    unittest.main()


class DesktopAppRoutingTests(unittest.TestCase):
    """Stage 5: once the desktop app is in the install, today's commands open it, the server or the player
    host instead of the window (docs/docker/2026-11-30-one-pc-install-design.md). Nothing real starts."""

    def patch(self, patcher: Any) -> Any:
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def main(self, *argv: str) -> int:
        with mock.patch.object(sys, "argv", ["main.py", *argv]):
            return main.main()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        self.patch(mock.patch.dict(os.environ, {DATA_DIR_ENV: str(self.data_dir)}))
        self.logging = self.patch(mock.patch.object(main, "configure_logging"))
        self.app_id = self.patch(mock.patch.object(main, "set_process_app_id"))
        self.requirements = self.patch(mock.patch.object(main, "ensure_requirements", return_value=False))
        self.run_app = self.patch(mock.patch.object(main, "_run", side_effect=AssertionError("no app")))
        self.patch(mock.patch.object(desktop_install, "present", return_value=True))
        self.patch(mock.patch.object(desktop_install, "swap_in", return_value=None))
        # Never this PC's own Windows language: the run's language stays English for the next tests.
        self.patch(mock.patch.object(desktop_install, "windows_language", return_value="en"))
        self.addCleanup(set_language, "en")
        self.started = self.patch(mock.patch.object(desktop_install, "start_detached"))
        self.lock = mock.MagicMock()
        self.lock.acquire.return_value = True  # no server runs
        self.patch(mock.patch.object(main, "InstanceLock", return_value=self.lock))
        self.install = Path(main.__file__).resolve().parent
        self.exe = str(self.install / "desktop" / "AirGrabber.exe")

    def commands(self) -> list[list[str]]:
        return [list(call.args[0]) for call in self.started.call_args_list]

    def test_a_plain_start_starts_the_server_then_the_app(self) -> None:
        self.assertEqual(self.main(), 0)
        self.assertEqual(
            self.commands(),
            [[sys.executable, str(self.install / "main.py"), "--server"], [self.exe]],
        )
        self.lock.release.assert_called_once()
        self.run_app.assert_not_called()

    def test_with_the_server_running_only_the_app(self) -> None:
        self.lock.acquire.return_value = False
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.commands(), [[self.exe]])

    def test_the_mediaforge_icon(self) -> None:
        self.lock.acquire.return_value = False
        self.assertEqual(self.main("--forge"), 0)
        self.assertEqual(self.commands(), [[self.exe, "--forge"]])

    def test_start_with_windows_is_the_server(self) -> None:
        with mock.patch.object(main, "before_start", return_value=False), mock.patch.object(
            main, "_run_server", return_value=0
        ) as server:
            self.requirements.return_value = True
            self.assertEqual(self.main("--tray"), 0)
        server.assert_called_once()
        self.run_app.assert_not_called()
        self.assertEqual(self.commands(), [])

    def test_explorers_menu_goes_through_the_hand_over(self) -> None:
        from app.player_host import handover

        with mock.patch.object(handover, "hand_over", return_value=0) as hand:
            self.assertEqual(self.main("--forge", "--confirm", "--preset", "Plex", FILE), 0)
        (request,), _ = hand.call_args
        self.assertEqual((request.paths, request.confirm, request.preset), ((os.path.abspath(FILE),), True, "Plex"))
        self.requirements.assert_not_called()  # kept cheap: one process per file
        self.assertEqual(self.commands(), [])
        with mock.patch.object(handover, "hand_over", return_value=handover.EXIT_NOT_HANDED):
            self.assertEqual(self.main("--forge", FILE), handover.EXIT_NOT_HANDED)  # its exit code

    def test_open_with_goes_to_the_player_host(self) -> None:
        self.requirements.return_value = True
        self.assertEqual(self.main("--play", FILE), 0)
        (command,) = self.commands()
        self.assertEqual(command[:5], [sys.executable, "-m", "app.player_host", "--file", os.path.abspath(FILE)])
        self.assertEqual(command[5:], ["--language", "en"])

    def test_setup_commands_are_left_alone(self) -> None:
        with mock.patch.object(main, "_fetch_tools", return_value=0) as fetch:
            self.assertEqual(self.main("--fetch-tools"), 0)
        fetch.assert_called_once()
        self.assertEqual(self.commands(), [])
