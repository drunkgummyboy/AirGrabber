"""The queue's preset card without the window (app/forge/core/hand_queue.py): each file's extras
and Custom rule, the chip, a change on the card for every file of its kind, Use for all, Save to
preset, Save as preset, Preview and a done file's CC ▾; the real queue, presets, executor and
journal on a temporary forge.db and temporary files."""

from __future__ import annotations

import logging
from collections.abc import Hashable

from app.forge.core.hand_queue import (
    NAME_TAKEN,
    NO_SUCH_EXTRA,
    NO_NAME,
    NOT_IN_QUEUE,
    NOTHING_READY,
    PREVIEW_TITLE,
    HandFile,
    HandQueue,
)
from app.forge.core.queue import ItemStatus
from app.forge.core.subtitle_requests import CcState, file_key_of
from app.forge.core.undo import UndoService
from app.forge.db.presets import PresetRepo
from app.forge.models.media import MediaKind, TypeHint
from app.forge.models.preset import Preset, PresetOptions
from app.i18n import Language, set_language, t
from tests.forge.core.test_auto_renamer import NoTrailerTools
from tests.forge.core.test_hand_queue import EPISODE, FILM, HandQueueCase

ENCANTO = "Encanto.2021.1080p.BluRay.mkv"  # TMDB (the fake) agrees on its year: ready


class FakeCc:
    def __init__(self) -> None:
        self.asked: list[Hashable] = []

    def look(self, key: Hashable, *, gone: bool = False) -> CcState | None:
        self.asked.append(key)
        return CcState(note="Found: EN")


class CardCase(HandQueueCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.remembered: list[tuple[str, str]] = []
        self.cc = FakeCc()
        self.hand = self.make_hand()

    def make_hand(self, *, subtitles: bool = True) -> HandQueue:
        async def remember(band: str, name: str) -> None:
            self.remembered.append((band, name))

        return HandQueue(
            queue=self.queue,
            presets=PresetRepo(self.db),  # the renamer's (no cache: the same rows)
            settings=lambda: self.settings.current,
            chosen=self.adder.presets,
            executor=self.parts.executor,
            history=self.history,
            undo=UndoService(self.history),
            trailers=NoTrailerTools(),
            run_lock=self.run_lock,
            tmdb=self.tmdb,
            matching=self.queue,
            cc=self.cc,
            remember=remember,
            subtitles_available=lambda: subtitles,
        )

    async def entry(self, item_id: int) -> HandFile:
        return next(e for e in await self.hand.files() if e.id == item_id)

    async def preset(self, name: str) -> Preset:
        return next(p for p in await self.parts.presets.list() if p.name == name)


class FileTest(CardCase):
    async def test_a_file_shows_its_band_options_and_rule(self) -> None:
        item_id = await self.add(FILM)
        entry = await self.entry(item_id)
        folder = await self.preset("Movie (Folder)")
        self.assertEqual(entry.band, "movies|dune|2021")
        self.assertEqual(entry.extras, folder.options)
        self.assertEqual((entry.rule, entry.custom, entry.extras_changed), (folder.rule, None, False))
        self.assertIsNone(entry.cc)  # not done: no CC ▾

    async def test_the_episodes_of_one_show_are_one_band(self) -> None:
        first = await self.add(EPISODE)
        second = await self.add(EPISODE.replace("S01E02.Theseus", "S01E01.No.Strings"))
        self.assertEqual((await self.entry(first)).band, (await self.entry(second)).band)


class CardOptionsTest(CardCase):
    def test_the_buttons_for_films_and_shows(self) -> None:
        films = [b.option for b in self.hand.card_options(MediaKind.MOVIE)]
        shows = [b.option for b in self.hand.card_options(MediaKind.EPISODE)]
        self.assertIn("movie_poster", films)
        self.assertNotIn("season_poster", films)
        self.assertIn("season_poster", shows)
        self.assertEqual(films[0], "move_to_library")
        poster = next(b for b in self.hand.card_options(MediaKind.MOVIE) if b.option == "movie_poster")
        self.assertEqual((poster.group, poster.label), ("Extras", "Poster"))

    def test_subtitles_only_while_this_version_has_a_key(self) -> None:
        self.assertIn("subtitles", [b.option for b in self.hand.card_options(MediaKind.MOVIE)])
        without = self.make_hand(subtitles=False)
        self.assertNotIn("subtitles", [b.option for b in without.card_options(MediaKind.MOVIE)])

    def test_dutch(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        [move, *_] = self.hand.card_options(MediaKind.MOVIE)
        self.assertEqual(move.label, t("To library folder"))
        self.assertNotEqual(move.label, "To library folder")


class ChipTest(CardCase):
    async def test_the_chip_changes_its_band_alone_with_the_presets_options(self) -> None:
        dune = await self.add(FILM)
        encanto = await self.add(ENCANTO)
        await self.hand.change_card([dune], options=PresetOptions(trailer=True))
        self.assertIsNone(await self.hand.set_preset([dune], "Movie (Flat)"))
        flat = await self.preset("Movie (Flat)")
        entry = await self.entry(dune)
        self.assertEqual((entry.preset, entry.extras, entry.extras_changed), (flat.name, flat.options, False))
        self.assertEqual((await self.entry(encanto)).extras, PresetOptions(trailer=True))
        self.assertEqual(self.remembered, [("movies", "Movie (Flat)")])


class ChangeCardTest(CardCase):
    async def test_extras_go_for_every_file_of_that_kind(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        encanto = await self.add(ENCANTO)
        episode = await self.add(EPISODE)
        chosen = PresetOptions(trailer=True, nfo=True)
        self.assertIsNone(await self.hand.change_card([dune], options=chosen))
        entries = {e.id: e for e in await self.hand.files()}
        self.assertEqual(entries[dune].extras, chosen)
        self.assertTrue(entries[dune].extras_changed)
        self.assertEqual((entries[encanto].extras, entries[encanto].preset), (chosen, "Movie (Flat)"))
        self.assertNotEqual(entries[episode].extras, chosen)

    async def test_another_preset_on_the_card(self) -> None:
        dune = await self.add(FILM)
        encanto = await self.add(ENCANTO)
        self.assertIsNone(await self.hand.change_card([dune], preset="Movie (Flat)"))
        self.assertEqual((await self.entry(encanto)).preset, "Movie (Flat)")
        self.assertEqual(self.remembered, [("movies", "Movie (Flat)")])
        self.assertEqual(
            await self.hand.change_card([dune], preset="Series (Flat)"), t("That preset doesn't name this kind of file.")
        )

    async def test_a_custom_rule_and_back(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        await self.hand.change_card([dune], custom="  {t} [{y}]  ")
        entry = await self.entry(dune)
        self.assertEqual((entry.custom, entry.new_name, entry.chosen), ("{t} [{y}]", "Dune [2021].mkv", True))
        self.assertTrue(entry.extras_changed)
        await self.hand.change_card([dune], custom_off=True)
        entry = await self.entry(dune)
        self.assertEqual((entry.custom, entry.new_name), (None, "Dune (2021).mkv"))

    async def test_quality_off_keeps_its_code_out_of_the_name(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        await self.hand.change_card([dune], options=PresetOptions(quality_in_name=True))
        self.assertIn("{", (await self.entry(dune)).rule.split(" - ")[-1])
        await self.hand.change_card([dune], options=PresetOptions())
        entry = await self.entry(dune)
        self.assertEqual(entry.rule, "{ny}")
        self.assertEqual(entry.new_name, "Dune (2021).mkv")

    async def test_finished_or_gone_files_arent_changed(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        self.assertEqual(
            await self.hand.change_card([dune], options=PresetOptions(nfo=True)), t(NOT_IN_QUEUE)
        )
        self.assertEqual(await self.hand.change_card([999], custom="{n}"), t(NOT_IN_QUEUE))


class UseForAllTest(CardCase):
    async def test_all_films(self) -> None:
        dune = await self.add(FILM)
        encanto = await self.add(ENCANTO)
        await self.add(EPISODE)
        await self.hand.set_preset([dune], "Movie (Flat)")
        self.remembered.clear()
        used = await self.hand.use_for_all([dune], "movies")
        self.assertEqual((used.count, used.message), (2, "Used Movie (Flat) for 2 films"))
        self.assertEqual((await self.entry(encanto)).preset, "Movie (Flat)")
        self.assertEqual(self.remembered, [("movies", "Movie (Flat)")])

    async def test_everything_only_where_it_fits(self) -> None:
        dune = await self.add(FILM)
        await self.add(ENCANTO)
        episode = await self.add(EPISODE)
        await self.hand.set_preset([dune], "Movie (Flat)")
        used = await self.hand.use_for_all([dune], "all")
        self.assertEqual((used.count, used.message), (2, "Used Movie (Flat) for 2 items"))
        self.assertNotEqual((await self.entry(episode)).preset, "Movie (Flat)")

    async def test_a_custom_rule_fits_everything(self) -> None:
        dune = await self.add(FILM)
        await self.add(ENCANTO)
        episode = await self.add(EPISODE)
        await self.hand.change_card([dune], custom="{n}")
        used = await self.hand.use_for_all([dune], "all")
        self.assertEqual(used.count, 3)
        self.assertEqual((await self.entry(episode)).custom, "{n}")

    async def test_dutch(self) -> None:
        dune = await self.add(FILM)
        await self.add(ENCANTO)
        await self.hand.set_preset([dune], "Movie (Flat)")
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        used = await self.hand.use_for_all([dune], "movies")
        self.assertEqual(used.message, "Gebruikt Movie (Flat) voor 2 films")

    async def test_nothing_there(self) -> None:
        used = await self.hand.use_for_all([5], "movies")
        self.assertEqual((used.count, used.message), (0, t(NOT_IN_QUEUE)))


class SaveTest(CardCase):
    async def test_save_to_preset(self) -> None:
        dune = await self.add(FILM)
        encanto = await self.add(ENCANTO)
        await self.hand.change_card([dune], options=PresetOptions(move_to_library=True))
        saved = await self.hand.save_to_preset([dune])
        self.assertEqual((saved.saved, saved.message), (True, "Saved to the preset Movie (Folder)"))
        folder = await self.preset("Movie (Folder)")
        self.assertEqual(folder.options, PresetOptions(move_to_library=True))
        for item_id in (dune, encanto):
            entry = await self.entry(item_id)
            self.assertEqual((entry.extras, entry.extras_changed), (folder.options, False))

    async def test_save_to_preset_keeps_the_quality_an_option(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        await self.hand.change_card([dune], options=PresetOptions(quality_in_name=True))
        await self.hand.save_to_preset([dune])
        flat = await self.preset("Movie (Flat)")
        self.assertEqual(flat.format, "{ny}")
        self.assertTrue(flat.options.quality_in_name)

    async def test_save_as_preset(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        await self.hand.change_card([dune], custom="{t} [{y}]")
        saved = await self.hand.save_as_preset([dune], "  My   films ")
        self.assertEqual((saved.saved, saved.message), (True, "Saved the preset My films"))
        mine = await self.preset("My films")
        self.assertEqual((mine.type, mine.format), (TypeHint.MOVIE, "{t} [{y}]"))
        entry = await self.entry(dune)
        self.assertEqual((entry.preset, entry.custom, entry.extras_changed), ("My films", None, False))
        self.assertEqual(self.remembered[-1], ("movies", "My films"))

    async def test_a_name_taken_asks_first(self) -> None:
        dune = await self.add(FILM)
        asked = await self.hand.save_as_preset([dune], "Movie (Flat)")
        self.assertEqual(
            (asked.saved, asked.exists, asked.message),
            (False, True, t(NAME_TAKEN, name="Movie (Flat)")),
        )
        replaced = await self.hand.save_as_preset([dune], "Movie (Flat)", replace=True)
        self.assertTrue(replaced.saved)
        self.assertEqual((await self.preset("Movie (Flat)")).format, "{ny}/{ny}")

    async def test_no_name(self) -> None:
        dune = await self.add(FILM)
        self.assertEqual((await self.hand.save_as_preset([dune], "   ")).message, t(NO_NAME))


class ForgeTest(CardCase):
    async def test_each_band_with_its_own_choice(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        encanto = await self.add(ENCANTO)
        await self.hand.change_card([dune], custom="{t} [{y}]")  # both films
        await self.hand.set_preset([encanto], "Movie (Folder)")  # the chip: Encanto alone
        outcome = await self.hand.forge()
        self.assertEqual((outcome.renamed, outcome.failed), (2, 0))
        self.assertTrue((self.dropped / "Dune [2021].mkv").exists())
        self.assertTrue((self.folders.movies / "Encanto (2021)" / "Encanto (2021).mkv").exists())
        [run] = await self.history.list_runs()
        self.assertEqual(run.preset_name, "✎ Custom + Movie (Folder)")
        self.assertEqual((await self.entry(dune)).status, ItemStatus.DONE)

    async def test_a_done_file_carries_its_cc(self) -> None:
        dune = await self.add(FILM, "Movie (Flat)")
        await self.hand.forge()
        self.assertEqual((await self.entry(dune)).cc, CcState(note="Found: EN"))
        self.assertIn(file_key_of(dune), self.cc.asked)


class PreviewTest(CardCase):
    async def test_names_only_and_nothing_changes(self) -> None:
        await self.add(FILM)
        outcome = await self.hand.preview()
        self.assertEqual(outcome.message, t(PREVIEW_TITLE))
        self.assertIn(f"Rename: {FILM} → Movies/Dune (2021)/Dune (2021).mkv", outcome.lines)
        self.assertNotIn(str(self.tmp), "\n".join(outcome.lines))
        self.assertTrue((self.dropped / FILM).exists())
        self.assertEqual(await self.history.list_runs(), [])

    async def test_nothing_ready(self) -> None:
        self.assertEqual((await self.hand.preview()).message, t(NOTHING_READY))

    async def test_the_log_gives_counts_only(self) -> None:
        dune = await self.add(FILM)
        with self.assertLogs("app.forge.core.hand_queue", logging.INFO) as logs:
            await self.hand.change_card([dune], custom="{n}")
            await self.hand.use_for_all([dune], "all")
            await self.hand.save_as_preset([dune], "Secret name")
            await self.hand.preview()
        text = "\n".join(logs.output)
        for secret in ("Dune", "Secret name", "{n}", str(self.tmp)):
            self.assertNotIn(secret, text)


class NamedExtrasTest(CardCase):
    async def test_only_the_extras_named_change(self) -> None:
        dune = await self.add(FILM)
        folder = await self.preset("Movie (Folder)")
        self.assertIsNone(await self.hand.change_card([dune], extras={"nfo": True}))
        entry = await self.entry(dune)
        self.assertEqual(entry.extras, folder.options.model_copy(update={"nfo": True}))
        await self.hand.change_card([dune], extras={"nfo": False})
        self.assertFalse((await self.entry(dune)).extras_changed)  # back as the preset has them

    async def test_an_unknown_extra_is_refused(self) -> None:
        dune = await self.add(FILM)
        self.assertEqual(await self.hand.change_card([dune], extras={"wings": True}), t(NO_SUCH_EXTRA))
        bad: dict[str, bool] = {"nfo": "yes"}  # type: ignore[dict-item]
        self.assertEqual(await self.hand.change_card([dune], extras=bad), t(NO_SUCH_EXTRA))

    async def test_move_to_library_off_renames_it_where_it_is(self) -> None:
        dune = await self.add(FILM)  # Movie (Folder): to the Movies folder
        await self.hand.change_card([dune], extras={"move_to_library": False})
        entry = await self.entry(dune)
        self.assertEqual((entry.moves, entry.folders), (False, ("Dune (2021)",)))
        await self.hand.forge()
        self.assertTrue((self.dropped / "Dune (2021)" / "Dune (2021).mkv").exists())
