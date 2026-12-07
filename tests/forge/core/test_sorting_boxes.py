"""Settings › Sorting's "Ignored" and "AirGrabber's downloads" boxes without the window
(app/forge/core/sorting_boxes.py), and "Add a rule for this folder" stored as Sorting stores it
(app/forge/core/rules_page.py): the real ignore list, rules and settings on a temporary forge.db;
nothing on disk is read or changed."""

from __future__ import annotations

import logging
from pathlib import Path

from app.forge.core.ignored import IgnoreService
from app.forge.core.owner_waits import file_key
from app.forge.core.rules_page import rule_for_folder, watched_by_a_rule
from app.forge.core.sorting_boxes import GONE, SortingBoxes
from app.forge.db.ignored import IgnoredRepo
from app.forge.models.rules import Rule
from app.forge.models.settings import AirGrabberFolder
from app.i18n import Language, set_language, t
from tests.forge.core.test_rules_page import RulesPageCase
from tests.on_windows import WINDOWS_ONLY

DONE = AirGrabberFolder(path=r"D:\Torrents", why="qbittorrent", program="qBittorrent")
SUGGESTED = AirGrabberFolder(
    path=r"\\192.168.1.20\video\tv",
    why="shows",
    program="Download Station",
    suggested=True,
    reachable=True,
)


class BoxesCase(RulesPageCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ignored = IgnoreService(IgnoredRepo(self.db))
        await self.ignored.load()
        self.boxes = SortingBoxes(self.ignored, self.rules, self.settings, self.page)
        self.heard: list[None] = []
        self.addCleanup(self.boxes.subscribe(lambda: self.heard.append(None)))

    async def airgrabber_folders(self, *folders: AirGrabberFolder, ask: str = "") -> None:
        await self.settings.update(
            airgrabber={"folders": [f.model_dump() for f in folders], "ask": ask}
        )

    async def airgrabber_on(self, on: bool = True) -> None:
        rule = self.rules.airgrabber_rule
        saved = await self.page.set_on(rule.id, on)
        self.assertTrue(saved.saved, saved.problem)


class IgnoredTest(BoxesCase):
    async def test_empty(self) -> None:
        box = self.boxes.ignored_box()
        self.assertEqual((box.rows, box.empty), ((), t("Nothing ignored.")))
        self.assertEqual((box.title, box.stop_label), (t("Ignored"), t("Stop ignoring")))

    @WINDOWS_ONLY
    async def test_entries_by_name_and_stop_with_undo(self) -> None:
        folder = Path(r"D:\Downloads\Samples")
        await self.ignored.ignore(folder, folder=True)
        await self.ignored.ignore(Path(r"D:\Downloads\clip.mkv"), folder=False)
        box = self.boxes.ignored_box()
        texts = sorted(row.text for row in box.rows)
        self.assertEqual(texts, ["clip.mkv", "📁  Samples"])
        self.assertEqual(box.empty, "")
        self.assertNotIn("Downloads", box.model_dump_json())  # names only, never the path
        [row] = [row for row in box.rows if row.folder]
        self.assertEqual(row.id, file_key(folder))
        heard = len(self.heard)
        self.assertTrue((await self.boxes.stop_ignoring(row.id)).done)
        self.assertGreater(len(self.heard), heard)
        self.assertFalse(self.ignored.snapshot().folder_ignored(folder))
        self.assertTrue((await self.boxes.ignore_again(row.id)).done)
        self.assertTrue(self.ignored.snapshot().folder_ignored(folder))
        again = await self.boxes.ignore_again(row.id)  # undone already
        self.assertEqual((again.done, again.problem), (False, t(GONE)))

    async def test_an_id_not_in_the_list(self) -> None:
        refused = await self.boxes.stop_ignoring("0" * 32)
        self.assertEqual((refused.done, refused.problem), (False, t(GONE)))

    async def test_the_log_gives_counts_only(self) -> None:
        await self.ignored.ignore(Path(r"D:\Downloads\secret.mkv"), folder=False)
        [row] = self.boxes.ignored_box().rows
        with self.assertLogs("app.forge", logging.INFO) as logs:
            await self.boxes.stop_ignoring(row.id)
        self.assertNotIn("secret", "\n".join(logs.output))

    async def test_dutch(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        box = self.boxes.ignored_box()
        self.assertEqual(box.empty, t("Nothing ignored."))
        self.assertNotEqual(box.empty, "Nothing ignored.")
        self.assertNotEqual(t(GONE), "That isn't in the list any more.")


class AirGrabberBoxTest(BoxesCase):
    async def test_its_folders_with_why_and_a_suggestion(self) -> None:
        await self.airgrabber_folders(DONE, SUGGESTED)
        await self.airgrabber_on()
        box = self.boxes.airgrabber_box()
        self.assertEqual(box.title, t("AirGrabber's downloads"))
        self.assertEqual([row.path for row in box.rows], [DONE.path, SUGGESTED.path])
        done, suggested = box.rows
        self.assertEqual((done.bright, done.can_add), (True, False))
        self.assertEqual((suggested.bright, suggested.can_add), (False, True))
        self.assertIn("qBittorrent", done.text)
        self.assertTrue(suggested.text)
        self.assertEqual(box.ask, "")

    async def test_muted_while_airgrabbers_rule_is_off(self) -> None:
        await self.airgrabber_folders(DONE)
        await self.airgrabber_on(False)
        [row] = self.boxes.airgrabber_box().rows
        self.assertFalse(row.bright)

    async def test_what_to_choose_while_its_rule_is_on(self) -> None:
        await self.airgrabber_folders(ask="finished")
        await self.airgrabber_on()
        box = self.boxes.airgrabber_box()
        self.assertEqual(box.rows, ())
        self.assertIn("Finished downloads", box.ask)
        await self.airgrabber_on(False)
        self.assertEqual(self.boxes.airgrabber_box().ask, "")

    async def test_add_a_rule_for_a_suggestion(self) -> None:
        await self.airgrabber_folders(SUGGESTED)
        await self.airgrabber_on()
        [row] = self.boxes.airgrabber_box().rows
        before = len(self.rules.current)
        added = await self.boxes.add_rule_for(row.id)
        self.assertTrue(added.done, added.problem)
        self.assertEqual(len(self.rules.current), before + 1)
        new = self.rules.current[-1]
        airgrabber = self.rules.airgrabber_rule
        self.assertEqual((new.folder, new.airgrabber, new.on), (SUGGESTED.path, False, True))
        self.assertEqual((new.take, new.mode), (airgrabber.take, airgrabber.mode))
        self.assertTrue(new.fresh)  # its first look shows what is already there
        [row] = self.boxes.airgrabber_box().rows
        self.assertFalse(row.can_add)
        again = await self.boxes.add_rule_for(row.id)
        self.assertEqual((again.done, again.problem), (False, t(GONE)))
        self.assertEqual(len(self.rules.current), before + 1)

    async def test_a_folder_not_suggested_or_unknown(self) -> None:
        await self.airgrabber_folders(DONE)
        [row] = self.boxes.airgrabber_box().rows
        self.assertFalse((await self.boxes.add_rule_for(row.id)).done)
        self.assertFalse((await self.boxes.add_rule_for("0" * 32)).done)


class PureTest(BoxesCase):
    def test_rule_for_folder(self) -> None:
        airgrabber = Rule(airgrabber=True, name="x", id=9, on=False, mode="manual")
        rule = rule_for_folder(r"E:\In", airgrabber)
        self.assertEqual(
            (rule.id, rule.name, rule.folder, rule.airgrabber, rule.on, rule.mode),
            (0, "", r"E:\In", False, True, "manual"),
        )
        self.assertEqual(rule_for_folder(r"E:\In", None).folder, r"E:\In")

    @WINDOWS_ONLY
    def test_watched_by_a_rule(self) -> None:
        rules = [Rule(folder="E:\\In\\"), Rule(folder=r"F:\Other", airgrabber=True)]
        self.assertTrue(watched_by_a_rule(r"e:\in", rules))
        self.assertFalse(watched_by_a_rule(r"F:\Other", rules))  # AirGrabber's own doesn't count
