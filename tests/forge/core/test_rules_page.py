"""The rules as the app's Settings page shows and changes them (app/forge/core/rules_page.py), on
a real forge.db through RuleService: the page, a save as Settings › Sorting does it, and every
refusal storing nothing."""

from __future__ import annotations

import logging
from typing import Any

from app.forge.core.rules import RULE_REFUSED, REFUSE_IN_LIBRARY
from app.forge.core.rules_page import (
    BAD_VALUE,
    KEEP_AIRGRABBERS,
    NOT_A_SETTING,
    NOT_THE_PCS,
    SAVE_FAILED,
    RulesPageService,
)
from app.forge.core.presets_service import PresetService
from app.forge.core.rules_service import RuleService
from app.forge.core.settings import ForgeSettingsService
from app.forge.db.presets import PresetRepo
from app.forge.db.rules import RuleRepo
from app.forge.db.settings import SettingsRepo
from app.forge.models.rules import Rule
from app.i18n import Language, set_language, t
from tests.forge.db.base import ForgeDbTestCase

DOWNLOADS = r"D:\Downloads"
SERIES = r"E:\Series"
MOVIES = r"E:\Movies"


class RulesPageCase(ForgeDbTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.settings = await ForgeSettingsService.load(SettingsRepo(self.db))
        await self.settings.update(
            watch_folders=[DOWNLOADS], series_folder=SERIES, movies_folder=MOVIES
        )
        self.rules = RuleService(RuleRepo(self.db), self.settings)
        await self.rules.load()
        await self.rules.first_look_done([rule.id for rule in self.rules.current])
        repo = PresetRepo(self.db)
        await repo.seed_defaults_if_empty()
        self.presets = PresetService(repo)
        self.away: list[str] = []
        self.page = RulesPageService(
            self.rules, self.settings, self.presets, unreachable=lambda: self.away
        )

    def own(self) -> Rule:
        return next(rule for rule in self.rules.current if not rule.airgrabber)

    def with_own(self, **update: Any) -> list[Rule]:
        return [
            rule if rule.airgrabber else rule.model_copy(update=update)
            for rule in self.rules.current
        ]


class PageTest(RulesPageCase):
    async def test_the_page_has_the_rules_their_notes_presets_and_settings(self) -> None:
        page = await self.page.page()
        self.assertEqual(page.rules, self.rules.current)
        self.assertEqual(len(page.notes), len(page.rules))
        self.assertIn("Series (Folder)", [p.name for p in page.presets])
        self.assertEqual((page.series_folder, page.movies_folder), (SERIES, MOVIES))
        self.assertEqual(page.automatic, "off")
        self.assertTrue(page.clean_downloads)

    async def test_a_folder_the_last_look_couldnt_reach_is_a_warning(self) -> None:
        self.away.append(DOWNLOADS)
        page = await self.page.page()
        mine = page.rules.index(self.own())
        self.assertIn("warn", [note.level for note in page.notes[mine]])


class SaveTest(RulesPageCase):
    async def test_a_save_stores_the_rules_and_settings_as_settings_does(self) -> None:
        saved = await self.page.save(self.with_own(mode="auto"), {"automatic": "on"})
        self.assertTrue(saved.saved, saved.problem)
        self.assertEqual(self.own().mode, "auto")
        self.assertEqual(self.settings.current.automatic, "on")
        assert saved.page is not None
        self.assertEqual(saved.page.rules, self.rules.current)

    async def test_settings_alone(self) -> None:
        saved = await self.page.save(None, {"daily_summary": False})
        self.assertTrue(saved.saved)
        self.assertFalse(self.settings.current.daily_summary)

    async def test_a_new_rule_gets_its_id_and_waits_once(self) -> None:
        new = Rule(id=987, folder=r"D:\Other", mode="auto")  # an id the PC never stored
        saved = await self.page.save([new, *self.rules.current], {})
        self.assertTrue(saved.saved, saved.problem)
        first = self.rules.current[0]
        self.assertEqual(first.folder, r"D:\Other")
        self.assertNotEqual(first.id, 987)
        self.assertTrue(first.fresh)  # its first look queues what is there as Manual once

    async def test_the_app_never_sets_fresh(self) -> None:
        saved = await self.page.save(self.with_own(fresh=True, name="Mine"), {})
        self.assertTrue(saved.saved)
        self.assertFalse(self.own().fresh)  # as stored: its first look was done

    async def test_a_moved_rule_waits_once(self) -> None:
        await self.page.save(self.with_own(folder=r"D:\Elsewhere"), {})
        self.assertTrue(self.own().fresh)


class RefusedTest(RulesPageCase):
    async def refused(self, rules: list[Rule] | None, changes: dict[str, object]) -> str:
        before_rules, before = self.rules.current, self.settings.current
        saved = await self.page.save(rules, changes)
        self.assertFalse(saved.saved)
        self.assertIsNone(saved.page)
        self.assertEqual(self.rules.current, before_rules)  # nothing stored
        self.assertEqual(self.settings.current, before)
        return saved.problem

    async def test_a_setting_not_on_the_page(self) -> None:
        self.assertEqual(await self.refused(None, {"series_folder": r"X:\\"}), t(NOT_A_SETTING))

    async def test_a_value_it_cant_have(self) -> None:
        self.assertEqual(await self.refused(None, {"automatic": "always"}), t(BAD_VALUE))

    async def test_a_rule_that_would_find_its_own_files_again(self) -> None:
        problem = await self.refused(self.with_own(folder=SERIES), {})
        number = [r.airgrabber for r in self.rules.current].index(False) + 1
        self.assertEqual(problem, t(RULE_REFUSED, n=number, why=t(REFUSE_IN_LIBRARY)))

    async def test_a_rule_twice(self) -> None:
        self.assertEqual(
            await self.refused([self.own(), *self.rules.current], {}), t(NOT_THE_PCS)
        )

    async def test_airgrabbers_rule_made_into_another(self) -> None:
        rules = [
            rule.model_copy(update={"airgrabber": False, "folder": r"D:\X"})
            if rule.airgrabber
            else rule
            for rule in self.rules.current
        ]
        self.assertEqual(await self.refused(rules, {}), t(NOT_THE_PCS))

    async def test_a_second_airgrabber_rule(self) -> None:
        extra = Rule(id=0, airgrabber=True)
        self.assertEqual(
            await self.refused([*self.rules.current, extra], {}), t(NOT_THE_PCS)
        )

    async def test_forge_db_that_cant_be_written(self) -> None:
        async def broken(*_args: object) -> tuple[Rule, ...]:
            raise OSError("disk full")

        self.rules.save = broken  # type: ignore[method-assign, assignment]
        with self.assertLogs("app.forge.core.rules_page", logging.ERROR) as logs:
            problem = await self.refused(self.with_own(mode="auto"), {})
        self.assertEqual(problem, t(SAVE_FAILED))
        self.assertNotIn("disk full", "\n".join(logs.output))


class LogTest(RulesPageCase):
    async def test_the_log_names_no_folder_or_rule(self) -> None:
        with self.assertLogs("app.forge.core.rules_page", logging.INFO) as logs:
            await self.page.save(self.with_own(name="My secret rule"), {"daily_summary": False})
        text = "\n".join(logs.output)
        self.assertIn("daily_summary", text)
        for secret in ("My secret rule", "Downloads", "Series"):
            self.assertNotIn(secret, text)


class DutchTest(RulesPageCase):
    async def test_dutch(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        saved = await self.page.save(None, {"automatic": "always"})
        self.assertEqual(saved.problem, "Die waarde kan deze instelling niet hebben.")


class OneRuleTest(RulesPageCase):
    def ids(self) -> list[int]:
        return [rule.id for rule in self.rules.current]

    async def test_switch_and_mode(self) -> None:
        own = self.own()
        self.assertTrue((await self.page.set_on(own.id, False)).saved)
        self.assertFalse(self.own().on)
        self.assertTrue((await self.page.set_mode(own.id, "auto")).saved)
        self.assertEqual(self.own().mode, "auto")

    async def test_airgrabbers_switch_is_its_setting(self) -> None:
        theirs = next(rule for rule in self.rules.current if rule.airgrabber)
        await self.page.set_on(theirs.id, not theirs.on)
        self.assertEqual(self.settings.current.airgrabber_on, not theirs.on)

    async def test_move(self) -> None:
        first, second = self.ids()
        saved = await self.page.move(second, 0)
        self.assertTrue(saved.saved)
        self.assertEqual(self.ids(), [second, first])
        await self.page.move(second, 99)  # past the end: last
        self.assertEqual(self.ids(), [first, second])

    async def test_delete_but_never_airgrabbers(self) -> None:
        theirs = next(rule for rule in self.rules.current if rule.airgrabber)
        refused = await self.page.delete(theirs.id)
        self.assertEqual((refused.saved, refused.problem), (False, t(KEEP_AIRGRABBERS)))
        self.assertTrue((await self.page.delete(self.own().id)).saved)
        self.assertEqual(self.ids(), [theirs.id])

    async def test_a_rule_that_isnt_there(self) -> None:
        saved = await self.page.set_on(424242, False)
        self.assertEqual((saved.saved, saved.problem), (False, t(NOT_THE_PCS)))

    async def test_a_change_that_leaves_a_refusal_stores_nothing(self) -> None:
        await self.settings.update(series_folder=DOWNLOADS)  # now the rule watches a library folder
        before = self.rules.current
        saved = await self.page.set_mode(self.own().id, "auto")
        self.assertFalse(saved.saved)
        self.assertEqual(self.rules.current, before)

    async def test_two_changes_at_once_both_land(self) -> None:
        import asyncio

        own = self.own()
        await asyncio.gather(self.page.set_on(own.id, False), self.page.set_mode(own.id, "auto"))
        self.assertEqual((self.own().on, self.own().mode), (False, "auto"))
