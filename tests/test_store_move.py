"""The move off the Microsoft Store's Python (app/store_move.py): when it is tried, the steps in
order, what a failure leaves, the library brought over without ever changing the Store's own copy.

Nothing real runs: winget, the Python lookup, the pip install and the restart are fakes (`Ports`),
the library is a temporary folder, the registry and the shortcuts are never touched here.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from app import store_move
from app.config import AppPaths
from app.store_move import Action, Data, Failure, Ports, State

VERSION = "4.2.0"
NEW_PYTHON = r"C:\Users\x\AppData\Local\Programs\Python\Python313\python.exe"


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.base = Path(self._temp.name)
        self.root = self.base / "data"  # the Store python's view of the data folder
        self.root.mkdir()
        self.install = self.base / "install"
        self.install.mkdir()
        (self.install / "main.py").write_text("", encoding="utf-8")
        self.requirements = self.install / "requirements.txt"
        self.requirements.write_text("httpx>=0.27\n# optional\nguessit>=3.8\n", encoding="utf-8")


class DecideTests(_Folder):
    def decide(self, **kwargs: bool) -> Action:
        arguments = {"store": True, "windows": True, "in_image": False, "development": False, "test_copy": False}
        return store_move.decide(self.root, VERSION, **{**arguments, **kwargs})

    def test_a_normal_python_is_left_alone(self) -> None:
        self.assertIs(self.decide(store=False), Action.NONE)

    def test_the_store_python_is_moved(self) -> None:
        self.assertIs(self.decide(), Action.MOVE)

    def test_never_off_windows_in_the_image_a_development_copy_or_the_test_copy(self) -> None:
        for kwargs in ({"windows": False}, {"in_image": True}, {"development": True}, {"test_copy": True}):
            with self.subTest(kwargs):
                self.assertIs(self.decide(**kwargs), Action.NONE)

    def test_one_try_per_version(self) -> None:
        store_move.write_state(self.root, State(tried=VERSION, result="failed", failure="packages"))
        self.assertIs(self.decide(), Action.NONE)

    def test_a_try_that_never_ended_counts_as_the_versions_try(self) -> None:
        store_move.write_state(self.root, State(tried=VERSION, result="running"))
        self.assertIs(self.decide(), Action.NONE)

    def test_the_next_version_tries_again(self) -> None:
        store_move.write_state(self.root, State(tried="4.1.0", result="failed", failure="python"))
        self.assertIs(self.decide(), Action.MOVE)

    def test_the_button_asks_for_another_try_in_the_same_version(self) -> None:
        store_move.write_state(self.root, State(tried=VERSION, result="failed", failure="python"))
        self.assertTrue(store_move.ask_to_retry(self.root))
        self.assertIs(self.decide(), Action.MOVE)

    def test_the_button_only_works_after_a_failure(self) -> None:
        self.assertFalse(store_move.ask_to_retry(self.root))
        store_move.write_state(self.root, State(tried=VERSION, result="moved", moved_to="x"))
        self.assertFalse(store_move.ask_to_retry(self.root))

    def test_a_start_that_follows_a_move_goes_to_the_new_python(self) -> None:
        python = self.base / "python.exe"
        python.write_text("", encoding="utf-8")
        store_move.write_state(self.root, State(tried=VERSION, result="moved", moved_to=str(python)))
        self.assertIs(self.decide(), Action.FORWARD)

    def test_a_python_that_is_gone_is_moved_again(self) -> None:
        store_move.write_state(self.root, State(tried="4.1.0", result="moved", moved_to=str(self.base / "gone.exe")))
        self.assertIs(self.decide(), Action.MOVE)

    def test_a_damaged_state_file_is_no_state(self) -> None:
        (self.root / store_move.STATE_FILE).write_text("{not json", encoding="utf-8")
        self.assertEqual(store_move.read_state(self.root), State())
        self.assertIs(self.decide(), Action.MOVE)


class _Fake:
    """Ports that record what AirGrabber would have run."""

    def __init__(self, folder: _Folder) -> None:
        self.folder = folder
        self.python: str | None = None  # what the lookup finds now
        self.python_after_winget: str | None = NEW_PYTHON
        self.winget_path: str | None = "winget.exe"
        self.exit_codes: dict[str, int | None] = {}  # "winget" / "pip" / "adopt" → exit code
        self.run_log: list[tuple[str, list[str], list[list[str]], str]] = []
        self.started: list[tuple[list[str], Path]] = []
        self.start_error: OSError | None = None
        self.private: Path | None = None

    def kind(self, command: Sequence[str]) -> str:
        if "winget" in Path(command[0]).name.lower():
            return "winget"
        return "adopt" if "--moved-from-store" in command else "pip"

    def run(self, commands: Sequence[Sequence[str]], optional: Sequence[Sequence[str]], heading: str) -> int | None:
        first = list(commands[0])
        kind = self.kind(first)
        self.run_log.append((kind, first, [list(command) for command in optional], heading))
        if kind == "winget":
            self.python = self.python_after_winget
        return self.exit_codes.get(kind, 0)

    def start(self, command: Sequence[str], folder: Path) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started.append((list(command), folder))

    def ports(self) -> Ports:
        return Ports(
            find_python=lambda: self.python,
            winget=lambda: self.winget_path,
            run=self.run,
            start=self.start,
            private_data=lambda root: self.private,
        )

    @property
    def kinds(self) -> list[str]:
        return [kind for kind, *_ in self.run_log]


class AttemptTests(_Folder):
    def setUp(self) -> None:
        super().setUp()
        self.fake = _Fake(self)

    def attempt(self, argv: Sequence[str] = ("--tray",)) -> State:
        return store_move.attempt(
            self.root, self.install, argv, VERSION, self.fake.ports(), requirements=self.requirements
        )

    def test_an_installed_python_is_used_without_winget(self) -> None:
        self.fake.python = NEW_PYTHON
        state = self.attempt()
        self.assertEqual(self.fake.kinds, ["pip", "adopt"])
        self.assertEqual((state.result, state.moved_to), ("moved", NEW_PYTHON))

    def test_no_python_gets_one_from_winget_user_scope_silent(self) -> None:
        self.attempt()
        self.assertEqual(self.fake.kinds, ["winget", "pip", "adopt"])
        winget = self.fake.run_log[0][1]
        self.assertEqual(
            winget[1:],
            [
                "install", "--id", "Python.Python.3.13", "--exact", "--source", "winget", "--scope", "user",
                "--silent", "--accept-package-agreements", "--accept-source-agreements",
            ],
        )

    def test_requirements_go_into_the_new_python_the_optional_ones_apart(self) -> None:
        self.attempt()
        _kind, pip, optional, _heading = self.fake.run_log[1]
        self.assertEqual(pip[:4], [NEW_PYTHON, "-P", "-m", "pip"])
        self.assertIn("httpx>=0.27", pip)
        self.assertNotIn("guessit>=3.8", pip)
        self.assertEqual([command[-1] for command in optional], ["guessit>=3.8"])

    def test_the_library_is_brought_over_by_the_new_python_from_the_stores_folder(self) -> None:
        self.fake.private = self.base / "private"
        self.attempt()
        adopt = self.fake.run_log[2][1]
        self.assertEqual(
            adopt, [NEW_PYTHON, str(self.install / "main.py"), "--moved-from-store", str(self.fake.private)]
        )

    def test_no_private_library_is_a_move_of_the_python_alone(self) -> None:
        self.attempt()
        self.assertEqual(self.fake.run_log[2][1][-1], "")

    def test_the_restart_is_one_start_on_the_new_pythonw_with_the_same_arguments(self) -> None:
        self.fake.python = NEW_PYTHON
        state = self.attempt(("--tray",))
        [(command, folder)] = self.fake.started
        # No pythonw.exe beside it on this PC (the folder is made up): the python itself.
        self.assertEqual(command, [NEW_PYTHON, str(self.install / "main.py"), "--tray"])
        self.assertEqual(folder, self.install)
        self.assertEqual(state.result, "moved")

    def test_pythonw_is_used_when_it_is_beside_the_python(self) -> None:
        python = self.base / "py" / "python.exe"
        python.parent.mkdir()
        python.write_text("", encoding="utf-8")
        python.with_name("pythonw.exe").write_text("", encoding="utf-8")
        self.fake.python = str(python)
        self.attempt(("--server",))
        [(command, _folder)] = self.fake.started
        self.assertEqual(command[0], str(python.with_name("pythonw.exe")))
        self.assertEqual(command[-1], "--server")

    def test_the_state_says_running_while_it_works_and_moved_after(self) -> None:
        seen: list[str | None] = []
        original = self.fake.run

        def run(commands: Sequence[Sequence[str]], optional: Sequence[Sequence[str]], heading: str) -> int | None:
            seen.append(store_move.read_state(self.root).result)
            return original(commands, optional, heading)

        self.fake.run = run  # type: ignore[method-assign]
        self.attempt()
        self.assertEqual(seen, ["running"] * 3)
        self.assertEqual(store_move.read_state(self.root).result, "moved")

    def test_no_winget_and_no_python_is_a_failure_that_changes_nothing(self) -> None:
        self.fake.winget_path = None
        state = self.attempt()
        self.assertEqual((state.result, state.failure), ("failed", Failure.PYTHON))
        self.assertEqual(self.fake.run_log, [])
        self.assertEqual(self.fake.started, [])

    def test_winget_that_installs_nothing_is_a_failure(self) -> None:
        self.fake.python_after_winget = None
        state = self.attempt()
        self.assertEqual((state.failure, self.fake.kinds), (Failure.PYTHON, ["winget"]))

    def test_winget_that_fails_is_a_failure(self) -> None:
        self.fake.exit_codes["winget"] = 1
        self.assertEqual(self.attempt().failure, Failure.PYTHON)

    def test_a_cancelled_step_is_a_failure(self) -> None:
        self.fake.python = NEW_PYTHON
        self.fake.exit_codes["pip"] = None
        self.assertEqual(self.attempt().failure, Failure.PACKAGES)

    def test_packages_that_cannot_be_installed_stop_before_the_library_moves(self) -> None:
        self.fake.python = NEW_PYTHON
        self.fake.exit_codes["pip"] = 1
        state = self.attempt()
        self.assertEqual((state.result, state.failure), ("failed", Failure.PACKAGES))
        self.assertEqual(self.fake.kinds, ["pip"])
        self.assertEqual(self.fake.started, [])

    def test_what_the_new_python_says_names_the_failure(self) -> None:
        self.fake.python = NEW_PYTHON
        for code, failure in (
            (store_move.EXIT_PACKAGES, Failure.PACKAGES),
            (store_move.EXIT_DATA, Failure.DATA),
            (store_move.EXIT_DATA_EXISTS, Failure.DATA_EXISTS),
            (1, Failure.OTHER),
            (None, Failure.OTHER),
        ):
            with self.subTest(code=code):
                self.fake.exit_codes["adopt"] = code
                self.fake.started.clear()
                self.assertEqual(self.attempt().failure, failure)
                self.assertEqual(self.fake.started, [])

    def test_a_restart_that_cannot_start_is_a_failure_that_remembers_the_python(self) -> None:
        self.fake.python = NEW_PYTHON
        self.fake.start_error = OSError("no")
        state = self.attempt()
        self.assertEqual((state.result, state.failure), ("failed", Failure.START))
        self.assertEqual(state.moved_to, NEW_PYTHON)

    def test_a_failure_is_remembered_for_the_version(self) -> None:
        self.fake.winget_path = None
        self.attempt()
        self.assertIs(
            store_move.decide(self.root, VERSION, store=True, windows=True, in_image=False, development=False, test_copy=False),
            Action.NONE,
        )

    def test_the_state_file_holds_no_path_but_the_pythons(self) -> None:
        self.fake.python = NEW_PYTHON
        self.fake.private = self.base / "private"
        self.attempt()
        text = (self.root / store_move.STATE_FILE).read_text(encoding="utf-8")
        self.assertNotIn("private", text)
        self.assertEqual(set(json.loads(text)), {"tried", "result", "failure", "moved_to", "told"})

    def test_a_retry_forgets_its_marker(self) -> None:
        store_move.write_state(self.root, State(tried=VERSION, result="failed", failure="python"))
        store_move.ask_to_retry(self.root)
        self.fake.python = NEW_PYTHON
        self.attempt()
        self.assertFalse(store_move.retry_asked(self.root))


class ForwardTests(_Folder):
    def test_a_start_goes_on_to_the_python_the_move_chose(self) -> None:
        python = self.base / "python.exe"
        python.write_text("", encoding="utf-8")
        store_move.write_state(self.root, State(tried=VERSION, result="moved", moved_to=str(python)))
        started: list[list[str]] = []
        done = store_move.forward(self.root, self.install, ["--forge", "a.mkv"], lambda command, folder: started.append(list(command)))
        self.assertTrue(done)
        self.assertEqual(started, [[str(python), str(self.install / "main.py"), "--forge", "a.mkv"]])

    def test_a_start_that_cannot_be_forwarded_runs_here(self) -> None:
        python = self.base / "python.exe"
        python.write_text("", encoding="utf-8")
        store_move.write_state(self.root, State(tried=VERSION, result="moved", moved_to=str(python)))

        def start(command: Sequence[str], folder: Path) -> None:
            raise OSError("no")

        self.assertFalse(store_move.forward(self.root, self.install, [], start))

    def test_nothing_to_forward_without_a_move(self) -> None:
        self.assertFalse(store_move.forward(self.root, self.install, [], lambda command, folder: None))


class AtStartTests(_Folder):
    """What main.py calls: `forwarded` first, `moved` at a plain start; nothing real runs."""

    def setUp(self) -> None:
        super().setUp()
        self.paths = AppPaths(self.root)
        self.paths.ensure()
        self.fake = _Fake(self)
        for patcher in (
            mock.patch("app.config.store_python", return_value=True),
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(store_move, "real_ports", return_value=self.fake.ports()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def moved(self, **kwargs: bool) -> bool:
        arguments = {"visible": True, "development": False, **kwargs}
        return store_move.moved(self.paths, self.install, ["--tray"], VERSION, **arguments)

    def test_a_start_that_moved_ends_this_process(self) -> None:
        self.fake.python = NEW_PYTHON
        (self.paths.logs / store_move.LOG_FILE).write_text("pip's words", encoding="utf-8")
        self.assertTrue(self.moved())
        self.assertEqual(len(self.fake.started), 1)
        self.assertFalse((self.paths.logs / store_move.LOG_FILE).exists())  # nothing to look at

    def test_a_failed_move_goes_on_as_before_and_keeps_pips_words_to_look_at(self) -> None:
        self.fake.python = NEW_PYTHON
        self.fake.exit_codes["pip"] = 1
        (self.paths.logs / store_move.LOG_FILE).write_text("pip's words", encoding="utf-8")
        self.assertFalse(self.moved())
        self.assertTrue((self.paths.logs / store_move.LOG_FILE).exists())

    def test_the_second_start_of_a_version_does_not_try_again(self) -> None:
        self.fake.winget_path = None
        self.assertFalse(self.moved())
        self.fake.run_log.clear()
        with mock.patch.object(store_move, "attempt", side_effect=AssertionError("one try per version")):
            self.assertFalse(self.moved())

    def test_a_normal_python_is_never_asked_anything(self) -> None:
        with mock.patch("app.config.store_python", return_value=False):
            self.assertFalse(self.moved())
        self.assertEqual(self.fake.run_log, [])
        self.assertEqual(store_move.read_state(self.root), State())

    def test_a_development_copy_is_never_moved(self) -> None:
        self.assertFalse(self.moved(development=True))
        self.assertEqual(self.fake.run_log, [])

    def test_nothing_that_breaks_reaches_the_start(self) -> None:
        with mock.patch.object(store_move, "attempt", side_effect=RuntimeError("boom")):
            self.assertFalse(self.moved())

    def test_a_forwarded_start_goes_to_the_new_python(self) -> None:
        python = self.base / "python.exe"
        python.write_text("", encoding="utf-8")
        store_move.write_state(self.root, State(tried=VERSION, result="moved", moved_to=str(python)))
        self.assertTrue(store_move.forwarded(self.paths, self.install, ["--play", "a.mkv"], VERSION, development=False))
        [(command, _folder)] = self.fake.started
        self.assertEqual(command[-2:], ["--play", "a.mkv"])

    def test_a_start_on_a_normal_python_forgets_a_tries_marker(self) -> None:
        marker = self.paths.root / store_move.MARKER_FILE
        marker.write_text('{"items": []}', encoding="utf-8")
        with mock.patch("app.config.store_python", return_value=False):
            self.assertFalse(store_move.forwarded(self.paths, self.install, [], VERSION, development=False))
        self.assertFalse(marker.exists())

    def test_a_start_on_the_stores_python_keeps_it(self) -> None:
        marker = self.paths.root / store_move.MARKER_FILE
        marker.write_text('{"items": []}', encoding="utf-8")
        self.assertFalse(store_move.forwarded(self.paths, self.install, [], VERSION, development=False))
        self.assertTrue(marker.exists())

    def test_nothing_is_forwarded_before_a_move(self) -> None:
        self.assertFalse(store_move.forwarded(self.paths, self.install, [], VERSION, development=False))
        self.assertEqual(self.fake.started, [])


class StdlibOnlyTests(unittest.TestCase):
    def test_it_runs_before_the_package_check_so_it_needs_no_package(self) -> None:
        import ast

        tree = ast.parse(Path(store_move.__file__).read_text(encoding="utf-8"))
        outside: set[str] = set()
        app_modules: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                outside.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                if node.module.split(".")[0] == "app":
                    app_modules.add(node.module)
                    app_modules.update(f"{node.module}.{alias.name}" for alias in node.names)
                else:
                    outside.add(node.module.split(".")[0])
        outside -= {"__future__"}
        self.assertEqual(outside - set(sys.stdlib_module_names), set())
        # Only the modules that run before the package check themselves (CLAUDE.md's list).
        self.assertLessEqual(
            app_modules,
            {"app", "app.bootstrap", "app.config", "app.db_guard", "app.i18n", "app.identity"}
            | {"app.config.AppPaths", "app.i18n.N_", "app.i18n.t"}
            | {"app.bootstrap", "app.db_guard", "app.identity"},
        )


class WordsTests(_Folder):
    def test_a_failed_move_is_told_in_words_with_a_way_to_try_again(self) -> None:
        store_move.write_state(self.root, State(tried=VERSION, result="failed", failure="packages"))
        report = store_move.report(self.root)
        assert report is not None
        self.assertIn("Python", report.text)
        self.assertEqual(report.failure, Failure.PACKAGES)

    def test_every_failure_has_its_words(self) -> None:
        for failure in Failure:
            with self.subTest(failure):
                self.assertTrue(store_move.failure_words(failure))

    def test_nothing_to_tell_without_a_failure(self) -> None:
        self.assertIsNone(store_move.report(self.root))
        store_move.write_state(self.root, State(tried=VERSION, result="moved", moved_to="x"))
        self.assertIsNone(store_move.report(self.root))

    def test_it_is_told_once_per_try(self) -> None:
        store_move.write_state(self.root, State(tried=VERSION, result="failed", failure="python"))
        report = store_move.report(self.root)
        assert report is not None and not report.told
        store_move.mark_told(self.root)
        again = store_move.report(self.root)
        assert again is not None
        self.assertTrue(again.told)


class LibraryTests(_Folder):
    def setUp(self) -> None:
        super().setUp()
        packages = self.base / "Packages" / "PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0" / "LocalCache" / "Local"
        self.source = packages / "AirGrabber"
        self.source.mkdir(parents=True)
        self.target = self.base / "Local" / "AirGrabber"
        self.target.parent.mkdir()

    def database(self, path: Path, rows: int = 3) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE t (n INTEGER)")
        connection.executemany("INSERT INTO t VALUES (?)", [(n,) for n in range(rows)])
        connection.commit()
        connection.close()

    def count(self, path: Path) -> int:
        connection = sqlite3.connect(path)
        try:
            return int(connection.execute("SELECT count(*) FROM t").fetchone()[0])
        finally:
            connection.close()

    def snapshot(self, folder: Path) -> dict[str, bytes]:
        return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}

    def bring(self) -> Data:
        return store_move.bring_data_over(self.source, self.target, stamp="20261222")

    def test_the_store_folder_is_told_by_its_shape(self) -> None:
        self.assertTrue(store_move.is_store_data_dir(self.source, "AirGrabber"))
        self.assertFalse(store_move.is_store_data_dir(self.base / "Local" / "AirGrabber", "AirGrabber"))
        self.assertFalse(store_move.is_store_data_dir(self.source.parent / "Other", "AirGrabber"))

    def test_another_folder_is_never_taken_for_the_stores(self) -> None:
        other = self.base / "elsewhere"
        other.mkdir()
        self.assertIs(store_move.bring_data_over(other, self.target, stamp="x"), Data.BAD_SOURCE)
        self.assertFalse(self.target.exists())

    def test_the_library_comes_over_with_its_databases_whole(self) -> None:
        self.database(self.source / "airgrabber.db", rows=5)
        self.database(self.source / "forge" / "forge.db", rows=2)
        (self.source / "posters").mkdir()
        (self.source / "posters" / "a.jpg").write_bytes(b"poster")
        (self.source / "settings.json").write_text("{}", encoding="utf-8")
        self.assertIs(self.bring(), Data.BROUGHT)
        self.assertEqual(self.count(self.target / "airgrabber.db"), 5)
        self.assertEqual(self.count(self.target / "forge" / "forge.db"), 2)
        self.assertEqual((self.target / "posters" / "a.jpg").read_bytes(), b"poster")
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), "{}")

    def test_the_stores_own_copy_is_never_changed(self) -> None:
        self.database(self.source / "airgrabber.db")
        (self.source / "posters").mkdir()
        (self.source / "posters" / "a.jpg").write_bytes(b"poster")
        before = self.snapshot(self.source)
        self.bring()
        self.assertEqual(self.snapshot(self.source), before)

    def test_a_running_copys_lock_and_a_journal_never_come_along(self) -> None:
        self.database(self.source / "airgrabber.db")
        (self.source / "airgrabber.lock").write_text("1", encoding="utf-8")
        (self.source / "airgrabber.db-wal").write_bytes(b"wal")
        (self.source / "airgrabber.db-shm").write_bytes(b"shm")
        self.bring()
        self.assertEqual(
            sorted(p.name for p in self.target.iterdir()), ["airgrabber.db", store_move.MARKER_FILE]
        )

    def test_nothing_in_the_real_folder_is_ever_written_over(self) -> None:
        self.database(self.source / "airgrabber.db")
        (self.source / "settings.json").write_text('{"private": true}', encoding="utf-8")
        self.target.mkdir()
        (self.target / "settings.json").write_text('{"real": true}', encoding="utf-8")
        self.assertIs(self.bring(), Data.BROUGHT)
        self.assertEqual((self.target / "settings.json").read_text(encoding="utf-8"), '{"real": true}')

    def test_another_library_in_the_real_folder_stops_the_move(self) -> None:
        self.database(self.source / "airgrabber.db", rows=5)
        self.database(self.target / "airgrabber.db", rows=1)
        before = self.snapshot(self.target)
        self.assertIs(self.bring(), Data.EXISTS)
        self.assertEqual(self.snapshot(self.target), before)

    def test_without_a_private_library_there_is_nothing_to_bring(self) -> None:
        self.assertIs(store_move.bring_data_over(None, self.target, stamp="x"), Data.NOTHING)

    def test_a_folder_without_a_library_brings_nothing_either(self) -> None:
        self.assertIs(self.bring(), Data.NOTHING)

    def test_a_try_that_stopped_halfway_is_set_aside_and_done_again(self) -> None:
        self.database(self.source / "airgrabber.db", rows=5)
        self.bring()
        # Later the Store python went on writing: this is what a second try must bring.
        (self.source / "airgrabber.db").unlink()
        self.database(self.source / "airgrabber.db", rows=9)
        self.assertIs(self.bring(), Data.BROUGHT)
        self.assertEqual(self.count(self.target / "airgrabber.db"), 9)
        aside = [p.name for p in self.target.iterdir() if "replaced" in p.name]
        self.assertEqual(aside, ["airgrabber.db.replaced-20261222"])
        self.assertEqual(self.count(self.target / "airgrabber.db.replaced-20261222"), 5)

    def test_a_set_aside_database_takes_its_journal_files_along(self) -> None:
        self.database(self.source / "airgrabber.db", rows=5)
        self.bring()
        (self.target / "airgrabber.db-wal").write_bytes(b"wal")
        (self.target / "airgrabber.db-shm").write_bytes(b"shm")
        self.assertIs(self.bring(), Data.BROUGHT)
        names = sorted(p.name for p in self.target.iterdir())
        self.assertNotIn("airgrabber.db-wal", names)
        self.assertIn("airgrabber.db-wal.replaced-20261222", names)
        self.assertIn("airgrabber.db-shm.replaced-20261222", names)

    def test_a_finished_move_forgets_its_marker_so_a_later_try_never_sets_the_library_aside(self) -> None:
        self.database(self.source / "airgrabber.db", rows=5)
        self.bring()
        store_move.finish(self.target)  # the normal Python started on the library
        self.assertFalse((self.target / store_move.MARKER_FILE).exists())
        self.assertIs(self.bring(), Data.EXISTS)
        self.assertEqual(self.count(self.target / "airgrabber.db"), 5)
        store_move.finish(self.target)  # nothing to forget: no error

    def test_a_damaged_database_is_not_brought_over_as_if_sound(self) -> None:
        (self.source / "airgrabber.db").write_bytes(b"this is not a database" * 100)
        self.assertIs(self.bring(), Data.FAILED)
        self.assertFalse((self.target / "airgrabber.db").exists())


class SearchPathTests(unittest.TestCase):
    """The lookups never run a program from the current folder or a relative PATH entry."""

    def test_the_probe_runs_isolated_from_a_trusted_folder(self) -> None:
        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=1, stdout=b"")
            store_move.probe_python("C:/Python/python.exe", True)
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["C:/Python/python.exe", "-I"])
        self.assertTrue(os.path.isabs(run.call_args.kwargs["cwd"]))

    def test_pip_does_not_put_the_current_folder_on_its_path(self) -> None:
        self.assertIn("-P", store_move.PIP_ARGS)

    def test_a_relative_path_entry_is_never_a_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder)
            (here / "python.exe").write_text("", encoding="utf-8")
            with (
                mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["rel", ".", str(here)]), "LOCALAPPDATA": "", "ProgramFiles": ""}),
                mock.patch("shutil.which", return_value=None),
                mock.patch.object(os.path, "isfile", lambda p: True),
            ):
                found = store_move.candidate_pythons()
        self.assertEqual(found, [os.path.join(str(here), "python.exe")])

    def test_which_only_searches_absolute_path_entries(self) -> None:
        seen: list[str | None] = []

        def which(name: str, path: str | None = None) -> str | None:
            seen.append(path)
            return "py.exe"  # a relative answer is never trusted

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "rel", folder])}),
            mock.patch("shutil.which", which),
        ):
            self.assertIsNone(store_move._which("py"))
        self.assertEqual(seen, [folder])

    def test_which_with_no_absolute_entry_finds_nothing(self) -> None:
        with (
            mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", "."])}),
            mock.patch("shutil.which", side_effect=AssertionError("nothing to search")),
        ):
            self.assertIsNone(store_move._which("winget"))

    def test_which_looks_without_the_current_folder(self) -> None:
        seen: list[str | None] = []

        def which(name: str, path: str | None = None) -> None:
            seen.append(os.environ.get("NoDefaultCurrentDirectoryInExePath"))

        with mock.patch.dict(os.environ, {"PATH": os.path.abspath(os.sep)}), mock.patch("shutil.which", which):
            os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
            store_move._which("py")
            self.assertNotIn("NoDefaultCurrentDirectoryInExePath", os.environ)
        self.assertEqual(seen, ["1"])


class FindPythonTests(unittest.TestCase):
    def test_the_tested_python_beats_a_newer_one(self) -> None:
        found = {"a.exe": ("3.14", "A"), "b.exe": ("3.13", "B")}
        python = store_move.find_python(["a.exe", "b.exe"], lambda exe, exact: found[exe][1] if (found[exe][0] == "3.13" or not exact) else None)
        self.assertEqual(python, "B")

    def test_a_newer_python_is_used_when_there_is_no_3_13(self) -> None:
        python = store_move.find_python(["a.exe"], lambda exe, exact: None if exact else "A")
        self.assertEqual(python, "A")

    def test_none_when_nothing_qualifies(self) -> None:
        self.assertIsNone(store_move.find_python(["a.exe"], lambda exe, exact: None))

    def test_the_launchers_list_is_read(self) -> None:
        text = " -V:3.13 *        C:\\Users\\x\\AppData\\Local\\Programs\\Python\\Python313\\python.exe\n -V:3.12          C:\\Python312\\python.exe\n"
        self.assertEqual(
            store_move.parse_launcher_list(text),
            [r"C:\Users\x\AppData\Local\Programs\Python\Python313\python.exe", r"C:\Python312\python.exe"],
        )


if __name__ == "__main__":
    unittest.main()
