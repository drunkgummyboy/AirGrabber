"""Pointing AirGrabber's shortcuts at the new Python (app/services/store_move_links.py): only a shortcut
that starts this install's main.py through a Python, never another program's. PowerShell is a fake."""

from __future__ import annotations

import base64
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

from app.services import store_move_links as links
from app.services.powershell import PowerShellResult

NEW = r"C:\Users\x\AppData\Local\Programs\Python\Python313\pythonw.exe"
OLD = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\pythonw.exe"


def read_output(target: str, arguments: str) -> str:
    def line(tag: str, value: str) -> str:
        return tag + base64.b64encode(value.encode("utf-8")).decode("ascii")

    return "\n".join((line("TARGET:", target), line("ARGUMENTS:", arguments)))


class RepointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        base = Path(self._temp.name)
        self.install = base / "install"
        self.install.mkdir()
        self.folders = links.LinkFolders(programs=base / "programs", desktop=base / "desktop", startup=base / "startup")
        for folder in (self.folders.programs, self.folders.desktop, self.folders.startup):
            assert folder is not None
            folder.mkdir()
        self.reads: dict[str, tuple[str, str]] = {}  # file name's path → (target, arguments)
        self.writes: list[Mapping[str, str]] = []
        self.fail_writes = False

    def make(self, folder: Path | None, name: str, target: str, arguments: str) -> Path:
        assert folder is not None
        path = folder / name
        path.write_text("", encoding="utf-8")
        self.reads[str(path)] = (target, arguments)
        return path

    async def powershell(self, script: str, env: Mapping[str, str]) -> PowerShellResult:
        if links.TARGET_ENV in env:
            self.writes.append(dict(env))
            return PowerShellResult(1 if self.fail_writes else 0, "", "boom" if self.fail_writes else "")
        target, arguments = self.reads[env[links.LINK_ENV]]
        return PowerShellResult(0, read_output(target, arguments), "")

    async def repoint(self) -> int:
        return await links.repoint(self.install, NEW, folders=self.folders, run=self.powershell)

    def arguments(self, extra: str = "") -> str:
        return f'"{self.install / "main.py"}"{extra}'

    async def test_the_start_menu_the_desktop_and_the_startup_shortcut_follow_the_new_python(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", OLD, self.arguments())
        self.make(self.folders.programs, "MediaForge.lnk", OLD, self.arguments(" --forge"))
        self.make(self.folders.desktop, "AirGrabber.lnk", OLD, self.arguments())
        self.make(self.folders.startup, "AirGrabber.lnk", OLD, self.arguments(" --tray"))
        self.assertEqual(await self.repoint(), 4)
        self.assertEqual({write[links.TARGET_ENV] for write in self.writes}, {NEW})
        self.assertEqual(len(self.writes), 4)

    async def test_no_shortcut_is_no_work(self) -> None:
        self.assertEqual(await self.repoint(), 0)
        self.assertEqual(self.writes, [])

    async def test_another_copys_shortcut_is_left_alone(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", OLD, '"D:\\other\\main.py"')
        self.assertEqual(await self.repoint(), 0)
        self.assertEqual(self.writes, [])

    async def test_a_shortcut_that_starts_something_else_is_left_alone(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", r"C:\Tools\launcher.exe", self.arguments())
        self.assertEqual(await self.repoint(), 0)
        self.assertEqual(self.writes, [])

    async def test_a_shortcut_that_is_already_there_is_left_alone(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", NEW, self.arguments())
        self.assertEqual(await self.repoint(), 0)
        self.assertEqual(self.writes, [])

    async def test_python_exe_counts_too(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", OLD.replace("pythonw", "python"), self.arguments())
        self.assertEqual(await self.repoint(), 1)

    async def test_a_shortcut_that_cannot_be_written_does_not_stop_the_others(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", OLD, self.arguments())
        self.make(self.folders.desktop, "AirGrabber.lnk", OLD, self.arguments())
        self.fail_writes = True
        self.assertEqual(await self.repoint(), 0)
        self.assertEqual(len(self.writes), 2)

    async def test_powershell_that_cannot_start_is_no_crash(self) -> None:
        self.make(self.folders.programs, "AirGrabber.lnk", OLD, self.arguments())

        async def broken(script: str, env: Mapping[str, str]) -> PowerShellResult:
            raise OSError("no powershell")

        self.assertEqual(await links.repoint(self.install, NEW, folders=self.folders, run=broken), 0)

    async def test_the_write_keeps_the_appusermodelid(self) -> None:
        self.assertIn("Get(", links.WRITE_SCRIPT)
        self.assertIn("Set(", links.WRITE_SCRIPT)

    async def test_a_folder_windows_wont_name_is_skipped(self) -> None:
        none = links.LinkFolders(programs=None, desktop=None, startup=None)
        self.assertEqual(await links.repoint(self.install, NEW, folders=none, run=self.powershell), 0)


if __name__ == "__main__":
    unittest.main()
