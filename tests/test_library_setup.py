"""Set up my library (app/services/library_setup.py): the three folders made (or used as they
are), the folder lists and counting, "Finished downloads", MediaForge's library folders and
sorting, and the torrent program's download folder (qBittorrent's Web UI while it runs, its
settings file while closed, "close it" while it runs; a plain line for any other program). Fakes
for the drives, the folder library, MediaForge and qBittorrent; temporary folders only."""

from __future__ import annotations

import logging
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.forge.destinations import DestinationRefused
from app.models import DownloadMode, QBittorrentSetupResult, RemoteKind, Settings, TorrentApp
from app.services.library_setup import (
    LibrarySetup,
    Step,
    StepState,
    plan_for,
)
from app.services.qbittorrent_setup import SAVE_PATH_KEYS, QBittorrentSetup, raw_value
from app.services.remote import RemoteError
from app.services.settings import SettingsService
from tests.test_qbittorrent_local import MemoryRepository

QBIT = TorrentApp(name="qBittorrent")


class FakeFolderLibrary:
    def __init__(self, outcome: str = "on") -> None:
        self.outcome = outcome
        self.asked: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    async def switch_on(self, films: Any, series: Any) -> str:
        self.asked.append((tuple(films), tuple(series)))
        return self.outcome


class FakeTorrentApp:
    def __init__(self, app: TorrentApp | None = QBIT, answer: QBittorrentSetupResult = QBittorrentSetupResult.DONE) -> None:
        self.app = app
        self.answer = answer
        self.save_paths: list[str] = []
        self.blocked: str | None = None  # the Microsoft Store's Python's line

    def blocked_reason(self) -> str | None:
        return self.blocked

    async def find(self) -> TorrentApp | None:
        return self.app

    async def set_qbittorrent_save_path(self, folder: str) -> QBittorrentSetupResult:
        self.save_paths.append(folder)
        return self.answer


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.save_paths: list[str] = []

    async def set_save_path(self, folder: str) -> None:
        if self.fail:
            raise RemoteError("no")
        self.save_paths.append(folder)


class FakeRemote:
    def __init__(self, client: object) -> None:
        self._client = client

    def client(self) -> object:
        return self._client


class FakeForge:
    """ForgeRuntime with started services: the destinations, AirGrabber's rule, the rules page."""

    def __init__(self, *, refuse: str | None = None, rule_on: bool = False) -> None:
        self.stored: list[dict[str, str]] = []
        self.calls: list[tuple[str, object]] = []
        self.refuse = refuse
        rule = SimpleNamespace(id=7, airgrabber=True, on=rule_on, mode="manual")
        self.settings = SimpleNamespace(current=SimpleNamespace(automatic="off"))
        forge = self

        class Destinations:
            async def store(self, folders: dict[str, str]) -> bool:
                if forge.refuse is not None:
                    raise DestinationRefused(forge.refuse)
                forge.stored.append(dict(folders))
                return True

        class Page:
            async def set_on(self, rule_id: int, on: bool) -> object:
                forge.calls.append(("on", (rule_id, on)))
                return SimpleNamespace(saved=True, problem=None)

            async def set_mode(self, rule_id: int, mode: str) -> object:
                forge.calls.append(("mode", (rule_id, mode)))
                return SimpleNamespace(saved=True, problem=None)

            async def save(self, rules: object, changes: dict[str, object]) -> object:
                forge.calls.append(("save", dict(changes)))
                return SimpleNamespace(saved=True, problem=None)

        self.services = SimpleNamespace(
            destinations=Destinations(),
            rules=SimpleNamespace(current=(rule,)),
            rules_page=Page(),
            settings=self.settings,
        )
        self.reason = ""

    async def start(self) -> object:
        return self.services


class OffForge:
    services = None
    reason = "guessit is missing"

    async def start(self) -> None:
        return None


class LibrarySetupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / "Media"

    def make(
        self,
        settings: Settings | None = None,
        *,
        library: FakeFolderLibrary | None = None,
        forge: object | None = None,
        torrent_app: FakeTorrentApp | None = None,
        client: object | None = None,
        runs: bool = False,
        drives: list[tuple[Path, int]] | None = None,
    ) -> LibrarySetup:
        self.settings = SettingsService(
            MemoryRepository(), settings or Settings(download_mode=DownloadMode.APP)  # type: ignore[arg-type]
        )
        self.library = library or FakeFolderLibrary()
        self.forge = forge if forge is not None else FakeForge()
        self.torrent_app = torrent_app or FakeTorrentApp()
        self.client = client if client is not None else FakeClient()
        return LibrarySetup(
            self.settings,
            self.library,
            self.forge,  # type: ignore[arg-type]
            self.torrent_app,
            FakeRemote(self.client),
            drives=lambda: list(drives or []),
            free=lambda _path: 123,
            qbittorrent_runs=lambda: runs,
        )

    def states(self, results: list[Any]) -> dict[Step, StepState]:
        return {result.step: result.state for result in results}

    def test_the_folders_and_their_names(self) -> None:
        plan = plan_for(Path(r"D:\Media"))
        self.assertEqual(
            (plan.downloads, plan.series, plan.movies),
            (Path(r"D:\Media\Downloads"), Path(r"D:\Media\Series"), Path(r"D:\Media\Movies")),
        )

    async def test_the_drive_with_the_most_room_gets_the_suggestion(self) -> None:
        setup = self.make(drives=[(Path("C:\\"), 10), (Path("D:\\"), 500), (Path("E:\\"), 20)])
        suggestion = await setup.suggestion()
        assert suggestion is not None
        self.assertEqual((suggestion.base, suggestion.free), (Path("D:\\") / "Media", 500))
        self.assertIsNone(await self.make(drives=[]).suggestion())
        self.assertEqual(await setup.free_space(self.base), 123)

    async def test_everything_set_for_qbittorrent_on_this_pc(self) -> None:
        (self.base / "Series").mkdir(parents=True)
        kept = self.base / "Series" / "Show" / "episode.mkv"
        kept.parent.mkdir()
        kept.write_bytes(b"video")
        setup = self.make(
            Settings(download_mode=DownloadMode.APP, series_folders=(r"\\nas\tv",))
        )
        with self.assertLogs("app.services.library_setup", logging.INFO) as logs:
            results = await setup.run(self.base)
        self.assertEqual(set(self.states(results).values()), {StepState.DONE})
        for name in ("Downloads", "Series", "Movies"):
            self.assertTrue((self.base / name).is_dir())
        self.assertEqual(kept.read_bytes(), b"video")  # never emptied or overwritten
        current = self.settings.current
        self.assertEqual(current.subtitles_folder, str(self.base / "Downloads"))
        self.assertEqual(
            self.library.asked,
            [((str(self.base / "Movies"),), (r"\\nas\tv", str(self.base / "Series")))],
        )
        self.assertEqual(
            self.forge.stored,  # type: ignore[attr-defined]
            [{"series": str(self.base / "Series"), "film": str(self.base / "Movies")}],
        )
        self.assertEqual(
            self.forge.calls,  # type: ignore[attr-defined]
            [("on", (7, True)), ("mode", (7, "auto")), ("save", {"automatic": "on"})],
        )
        self.assertEqual(self.torrent_app.save_paths, [str(self.base / "Downloads")])
        self.assertNotIn(str(self.root), "\n".join(logs.output))  # steps and counts only

    async def test_each_step_is_told_as_it_finishes_and_timed(self) -> None:
        setup = self.make()
        told: list[Step] = []
        told_before_counting: list[Step] = []
        switch_on = self.library.switch_on

        async def watched(films: Sequence[str], series: Sequence[str]) -> str:
            told_before_counting.extend(told)
            return await switch_on(films=films, series=series)

        self.library.switch_on = watched  # type: ignore[method-assign]
        with self.assertLogs("app.services.library_setup", logging.INFO) as logs:
            results = await setup.run(self.base, lambda result: told.append(result.step))
        self.assertEqual(told_before_counting, [Step.FOLDERS, Step.FINISHED])
        self.assertEqual(told, [result.step for result in results])
        text = "\n".join(logs.output)
        for step in Step:  # which step is slow: its name and its time, never a path
            self.assertRegex(text, rf"Set up my library: {step.value} \w+ in \d+\.\d s")
        self.assertNotIn(str(self.root), text)

    async def test_a_second_run_adds_nothing_twice(self) -> None:
        setup = self.make()
        await setup.run(self.base)
        series = str(self.base / "Series")
        await self.settings.update(series_folders=(series,), film_folders=(str(self.base / "Movies"),))
        await setup.run(self.base)
        self.assertEqual(self.library.asked[-1], ((str(self.base / "Movies"),), (series,)))

    async def test_folders_that_cant_be_made_change_nothing(self) -> None:
        blocker = self.root / "file"
        blocker.write_bytes(b"")
        setup = self.make()
        with self.assertLogs("app.services.library_setup", logging.WARNING):
            results = await setup.run(blocker / "Media")
        self.assertEqual(self.states(results), {Step.FOLDERS: StepState.FAILED})
        self.assertEqual(self.settings.current.subtitles_folder, "")
        self.assertEqual(self.library.asked, [])

    async def test_what_couldnt_be_done_says_why(self) -> None:
        setup = self.make(library=FakeFolderLibrary("unreachable"), forge=OffForge())
        results = await setup.run(self.base)
        states = self.states(results)
        self.assertIs(states[Step.LIBRARY], StepState.FAILED)
        self.assertIs(states[Step.FORGE], StepState.FAILED)
        forge_line = next(result.text for result in results if result.step is Step.FORGE)
        self.assertIn("guessit is missing", forge_line)
        refused = self.make(forge=FakeForge(refuse="A rule watches that folder."))
        results = await refused.run(self.base)
        line = next(result for result in results if result.step is Step.FORGE)
        self.assertEqual((line.state, line.text), (StepState.FAILED, "A rule watches that folder."))

    async def test_airgrabbers_qbittorrent_through_its_web_ui_while_it_runs(self) -> None:
        own = Settings(
            download_mode=DownloadMode.REMOTE,
            remote_kind=RemoteKind.QBITTORRENT,
            remote_url="http://127.0.0.1:50123",
            remote_username="airgrabber",
        )
        setup = self.make(own, runs=True, torrent_app=FakeTorrentApp(TorrentApp(name="Deluge")))
        step = await setup.program_step(plan_for(self.base))
        self.assertIs(step.state, StepState.DONE)
        self.assertEqual(self.client.save_paths, [str(self.base / "Downloads")])  # type: ignore[attr-defined]
        self.assertEqual(self.torrent_app.save_paths, [])
        # Its Web UI says no: its settings file, which waits while qBittorrent runs.
        setup = self.make(
            own,
            runs=True,
            client=FakeClient(fail=True),
            torrent_app=FakeTorrentApp(answer=QBittorrentSetupResult.RUNNING),
        )
        step = await setup.program_step(plan_for(self.base))
        self.assertIs(step.state, StepState.WAITING)
        self.assertIn("Close qBittorrent", step.text)

    async def test_other_programs_get_a_plain_line(self) -> None:
        folder = str(self.base / "Downloads")
        deluge = self.make(torrent_app=FakeTorrentApp(TorrentApp(name="Deluge")))
        step = await deluge.program_step(plan_for(self.base))
        self.assertIs(step.state, StepState.NOTE)
        self.assertIn("Deluge", step.text)
        self.assertIn(folder, step.text)
        self.assertEqual(deluge.__dict__["_torrent_app"].save_paths, [])
        nas = self.make(
            Settings(
                download_mode=DownloadMode.REMOTE,
                remote_kind=RemoteKind.QBITTORRENT,
                remote_url="http://192.168.1.20:8080",
                remote_username="admin",
            )
        )
        step = await nas.program_step(plan_for(self.base))
        self.assertIs(step.state, StepState.NOTE)
        self.assertIn("another device", step.text)

    async def test_save_to_a_folder_uses_downloads_for_the_torrent_files(self) -> None:
        setup = self.make(Settings(download_mode=DownloadMode.FOLDER, download_dir=self.root))
        results = await setup.run(self.base)
        self.assertEqual(self.settings.current.download_dir, self.base / "Downloads")
        program = next(result for result in results if result.step is Step.PROGRAM)
        self.assertIs(program.state, StepState.NOTE)


class DialogTests(unittest.IsolatedAsyncioTestCase):
    """The dialog: the suggestion and what will be made, then each step's line and "Open the
    folder"; a drive's root chosen gets the "Media" folder in it."""

    def setUp(self) -> None:
        import tkinter as tk

        import customtkinter as ctk

        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:  # no display
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self._destroy_root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def _destroy_root(self) -> None:
        import gc

        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()
        gc.collect()

    async def until(self, check: Any) -> None:
        import asyncio

        for _ in range(300):
            self.root.update()
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail("never happened")

    async def test_suggest_set_up_and_open(self) -> None:
        from app.ui.library_setup_dialog import LibrarySetupDialog, base_for

        self.assertEqual(base_for("D:\\"), Path("D:\\") / "Media")
        self.assertEqual(base_for(r"D:\Stuff"), Path(r"D:\Stuff"))
        settings = SettingsService(MemoryRepository(), Settings(download_mode=DownloadMode.APP))  # type: ignore[arg-type]
        setup = LibrarySetup(
            settings,
            FakeFolderLibrary(),
            FakeForge(),  # type: ignore[arg-type]
            FakeTorrentApp(TorrentApp(name="Deluge")),
            FakeRemote(FakeClient()),
            drives=lambda: [(self.folder, 10 * 1024**3)],
            free=lambda _path: 1,
            qbittorrent_runs=lambda: False,
        )
        opened: list[Path] = []
        done: list[bool] = []
        dialog = LibrarySetupDialog(
            self.root, setup, on_done=lambda: done.append(True), open_folder=opened.append
        )
        await self.until(lambda: dialog.base is not None)
        self.assertEqual(dialog.base, self.folder / "Media")
        self.assertEqual(dialog.free_label.cget("text"), "10 GB free")
        self.assertIn(str(self.folder / "Media" / "Movies"), dialog.made_label.cget("text"))
        dialog.set_up_button.invoke()
        await self.until(lambda: bool(dialog.results))
        self.assertEqual(done, [True])
        lines = [label.cget("text") for label in dialog.step_labels]
        self.assertTrue(lines[0].startswith("✓"))
        self.assertTrue(lines[-1].startswith("→") and "Deluge" in lines[-1])
        dialog.open_button.invoke()
        self.assertEqual(opened, [self.folder / "Media"])
        dialog.close()
        self.assertFalse(dialog.winfo_exists())

class SavePathTests(unittest.TestCase):
    """qBittorrent's default save folder in its settings file, only while it is closed."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "qBittorrent.ini"
        self.path.write_text(
            "[BitTorrent]\nSession\\DefaultSavePath=C:/Users/Alex/Downloads\n", encoding="utf-8"
        )
        self.is_running = False
        self.setup = QBittorrentSetup(self.path, running=lambda: self.is_running)

    def test_set_while_closed_never_while_it_runs(self) -> None:
        self.is_running = True
        self.assertIs(self.setup.set_save_path(r"D:\Media\Downloads"), QBittorrentSetupResult.RUNNING)
        self.is_running = False
        self.assertIs(self.setup.set_save_path(r"D:\Media\Downloads"), QBittorrentSetupResult.DONE)
        text = self.path.read_text(encoding="utf-8")
        for key in SAVE_PATH_KEYS:
            self.assertEqual(raw_value(text, key), "D:/Media/Downloads")  # as qBittorrent writes it
        self.assertEqual(self.setup.state().save_path, r"D:\Media\Downloads")
        self.assertIs(self.setup.set_save_path(r"D:\Media\Downloads"), QBittorrentSetupResult.ALREADY)


if __name__ == "__main__":
    unittest.main()
