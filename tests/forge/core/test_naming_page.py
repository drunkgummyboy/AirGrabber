"""MediaForge's naming as the app's Settings page shows and changes it
(app/forge/core/naming_page.py), on a real forge.db: the presets with their samples, adding,
changing, renaming and deleting one (and what follows a rename or a delete), the names language
and the remembered matches."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from unittest import mock

from app.forge.core.matches_service import MatchService
from app.forge.core.naming_page import (
    KEEP_ONE,
    MATCH_GONE,
    NAME_NEEDED,
    NOT_A_LANGUAGE,
    PRESET_GONE,
    NamingService,
    sample,
)
from app.forge.core.presets_service import PresetService
from app.forge.core.rules_service import RuleService
from app.forge.core.settings import ForgeSettingsService
from app.forge.db.matches import MatchRepo
from app.forge.db.presets import PresetRepo
from app.forge.db.rules import RuleRepo
from app.forge.db.settings import SettingsRepo
from app.forge.models.match import RememberedMatch
from app.forge.models.media import MediaKind, TypeHint
from app.forge.models.preset import Preset
from app.forge.models.rules import RuleTarget
from app.i18n import Language, set_language, t
from tests.forge.db.base import ForgeDbTestCase

DUNE = RememberedMatch(
    kind=MediaKind.MOVIE, norm_title="dune", year=2021, tmdb_id=8, label="Dune (2021)"
)


class NamingCase(ForgeDbTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.settings = await ForgeSettingsService.load(SettingsRepo(self.db))
        await self.settings.update(watch_folders=[r"D:\Downloads"])
        self.rules = RuleService(RuleRepo(self.db), self.settings)
        await self.rules.load()
        repo = PresetRepo(self.db)
        await repo.seed_defaults_if_empty()
        self.presets = PresetService(repo)
        self.match_repo = MatchRepo(self.db)
        self.menu_calls: list[tuple[list[str], dict[str, str], list[str]]] = []
        self.naming = NamingService(
            self.presets, self.settings, self.rules, MatchService(self.match_repo), menu=self.menu
        )

    async def menu(
        self, names: Sequence[str], renamed: Mapping[str, str], removed: Sequence[str]
    ) -> None:
        self.menu_calls.append((list(names), dict(renamed), list(removed)))

    async def names(self) -> list[str]:
        return [p.name for p in await self.presets.list()]


class PageTest(NamingCase):
    async def test_the_presets_with_their_samples_the_language_and_matches(self) -> None:
        await self.match_repo.remember(DUNE)
        page = await self.naming.page()
        self.assertEqual([p.name for p in page.presets], await self.names())
        flat = next(p for p in page.presets if p.name == "Movie (Flat)")
        self.assertEqual(flat.sample.lines, ("Dune Part Two (2024).mkv",))
        auto = next(p for p in page.presets if p.type is TypeHint.AUTO)
        self.assertEqual(len(auto.sample.lines), 2)  # Auto names both kinds
        self.assertEqual(page.tmdb_language, "en-US")
        self.assertIn("nl-NL", page.languages)
        [match] = page.matches
        self.assertEqual((match.title, match.year, match.uses_tmdb), ("dune", 2021, True))
        self.assertEqual(match.text, "dune (2021) → Dune (2021) · movie")

    def test_a_sample_flags_codes_it_doesnt_know(self) -> None:
        found = sample("{ny} {nope}", TypeHint.MOVIE)
        self.assertEqual(found.unknown, ("nope",))
        self.assertEqual(sample("", TypeHint.MOVIE).lines, ("Dune Part Two (2024).mkv",))


class PresetTest(NamingCase):
    async def test_add_a_preset_last(self) -> None:
        saved = await self.naming.save_preset(
            Preset(name="  Mine ", type=TypeHint.MOVIE, format="  ")
        )
        self.assertTrue(saved.saved, saved.problem)
        stored = (await self.presets.list())[-1]
        self.assertEqual((stored.name, stored.format), ("Mine", "{ny}"))
        assert saved.page is not None
        self.assertEqual(saved.page.presets[-1].name, "Mine")

    async def test_a_name_needed_and_never_twice(self) -> None:
        before = await self.names()
        nameless = await self.naming.save_preset(Preset(name=" ", type=TypeHint.MOVIE, format="{t}"))
        self.assertEqual((nameless.saved, nameless.problem), (False, t(NAME_NEEDED)))
        twice = await self.naming.save_preset(
            Preset(name="movie (flat)", type=TypeHint.MOVIE, format="{t}")
        )
        self.assertFalse(twice.saved)
        self.assertIn("movie (flat)", twice.problem)
        self.assertEqual(await self.names(), before)

    async def test_change_one_in_place(self) -> None:
        before = await self.names()
        flat = next(p for p in await self.presets.list() if p.name == "Movie (Flat)")
        saved = await self.naming.save_preset(flat.model_copy(update={"format": "{t}"}), "Movie (Flat)")
        self.assertTrue(saved.saved)
        self.assertEqual(await self.names(), before)
        changed = next(p for p in await self.presets.list() if p.name == "Movie (Flat)")
        self.assertEqual(changed.format, "{t}")
        self.assertEqual(self.menu_calls, [])  # nothing renamed or removed: the menu is as it was

    async def test_a_rename_is_followed_by_the_rules_the_choices_and_the_menu(self) -> None:
        own = next(rule for rule in self.rules.current if not rule.airgrabber)
        await self.rules.replace_all(
            [
                own.model_copy(update={"films": RuleTarget(preset="Movie (Flat)")})
                if rule == own
                else rule
                for rule in self.rules.current
            ]
        )
        await self.settings.update(movies_preset="Movie (Flat)", last_film_preset="Movie (Flat)")
        flat = next(p for p in await self.presets.list() if p.name == "Movie (Flat)")
        saved = await self.naming.save_preset(
            flat.model_copy(update={"name": "Films flat"}), "Movie (Flat)"
        )
        self.assertTrue(saved.saved, saved.problem)
        own = next(rule for rule in self.rules.current if not rule.airgrabber)
        self.assertEqual(own.films.preset, "Films flat")
        current = self.settings.current
        self.assertEqual((current.movies_preset, current.last_film_preset), ("Films flat", "Films flat"))
        [(names, renamed, removed)] = self.menu_calls
        self.assertEqual((renamed, removed), ({"Movie (Flat)": "Films flat"}, []))
        self.assertIn("Films flat", names)

    async def test_a_preset_changed_elsewhere_meanwhile_is_gone(self) -> None:
        saved = await self.naming.save_preset(
            Preset(name="X", type=TypeHint.MOVIE, format="{t}"), "Not there"
        )
        self.assertEqual((saved.saved, saved.problem), (False, t(PRESET_GONE)))

    async def test_delete_and_what_follows(self) -> None:
        await self.settings.update(movies_preset="Movie (Flat)", last_film_preset="Movie (Flat)")
        saved = await self.naming.delete_preset("Movie (Flat)")
        self.assertTrue(saved.saved)
        self.assertNotIn("Movie (Flat)", await self.names())
        current = self.settings.current
        self.assertEqual(current.movies_preset, "Movie (Folder)")  # the first of its type
        self.assertEqual(current.last_film_preset, "Movie (Folder)")
        self.assertEqual(self.menu_calls[-1][2], ["Movie (Flat)"])

    async def test_never_the_last_one(self) -> None:
        for name in (await self.names())[1:]:
            self.assertTrue((await self.naming.delete_preset(name)).saved)
        [last] = await self.names()
        refused = await self.naming.delete_preset(last)
        self.assertEqual((refused.saved, refused.problem), (False, t(KEEP_ONE)))
        self.assertEqual((await self.naming.delete_preset("Gone")).problem, t(PRESET_GONE))

    async def test_the_log_names_no_preset(self) -> None:
        with self.assertLogs("app.forge.core.naming_page", logging.INFO) as logs:
            await self.naming.save_preset(Preset(name="Secret name", type=TypeHint.TV, format="{t}"))
        self.assertNotIn("Secret name", "\n".join(logs.output))


class LanguageAndMatchesTest(NamingCase):
    async def test_the_names_language(self) -> None:
        self.assertTrue((await self.naming.set_language("nl-NL")).saved)
        self.assertEqual(self.settings.current.tmdb_language, "nl-NL")
        refused = await self.naming.set_language("xx-XX")
        self.assertEqual((refused.saved, refused.problem), (False, t(NOT_A_LANGUAGE)))

    async def test_forget_one_or_all(self) -> None:
        await self.match_repo.remember(DUNE)
        other = DUNE.model_copy(update={"norm_title": "heat", "year": 1995, "label": "Heat (1995)"})
        await self.match_repo.remember(other)
        page = await self.naming.page()
        key = next(m.key for m in page.matches if m.title == "dune")
        saved = await self.naming.forget_match(key)
        assert saved.page is not None
        self.assertEqual([m.title for m in saved.page.matches], ["heat"])
        self.assertEqual((await self.naming.forget_match(key)).problem, t(MATCH_GONE))
        cleared = await self.naming.forget_all_matches()
        assert cleared.page is not None
        self.assertEqual(cleared.page.matches, ())


class DutchTest(NamingCase):
    async def test_dutch(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        refused = await self.naming.set_language("xx-XX")
        self.assertEqual(refused.problem, "Die taal biedt MediaForge niet aan.")


class MenuTest(NamingCase):
    async def test_the_right_click_menus_choice_follows_and_it_is_rewritten(self) -> None:
        naming = NamingService(
            self.presets, self.settings, self.rules, MatchService(self.match_repo)
        )
        await self.settings.update(context_menu_presets=["Movie (Flat)", "Auto"])
        with mock.patch("app.forge.context_menu.refresh_from", new=mock.AsyncMock()) as refresh:
            await naming.delete_preset("Movie (Flat)")
        self.assertEqual(self.settings.current.context_menu_presets, ["Auto"])
        refresh.assert_awaited_once()
