"""Where "Move to …" can send things (app/services/move_places.py): the places list kept in
Settings, what a change refuses, and the first place, "Library", filled in once from MediaForge's
rules (or Plex). Folders are temporary or fake; never the owner's NAS."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from app.database import Database

from app.i18n import Language, set_language
from app.models import MovePlace, Settings
from app.services.move_places import (
    MAX_PLACES,
    ForgeNotReady,
    MovePlaces,
    PlacesRefused,
    RuleFolders,
)
from app.services.settings import SettingsService

SHOWS = "\\\\nas\\Multimedia\\Series"
FILMS = "\\\\nas\\Multimedia\\Movies"
WATCHED = "\\\\nas\\Multimedia\\Series\\1.gezien, te sorteren"
DOWNLOADED_SHOWS = "\\\\nas\\Multimedia\\Downloaded and To See\\series"
DOWNLOADED_FILMS = "\\\\nas\\Multimedia\\Downloaded and To See\\movies"


class Rules:
    """What MediaForge's rules say, as `MovePlaces` reads it."""

    def __init__(self, answer: RuleFolders | None) -> None:
        self.answer = answer
        self.asked = 0

    async def folders(self) -> RuleFolders | None:
        self.asked += 1
        return self.answer


class PlexRoots:
    def __init__(self, shows: Sequence[str] = (), films: Sequence[str] = ()) -> None:
        self.found = {"show": list(shows), "movie": list(films)}

    async def plex_places(self, kind: Literal["show", "movie"]) -> list[str]:
        return self.found[kind]


class PlacesCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_language(Language.EN)
        self.there: set[str] = {SHOWS, FILMS, DOWNLOADED_SHOWS, DOWNLOADED_FILMS, WATCHED}
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.db = await Database.open(Path(tmp.name) / "settings.db")
        self.addAsyncCleanup(self.db.close)
        self.settings = SettingsService(self.db.settings, Settings())
        self.rules = Rules(
            RuleFolders(watched=(WATCHED, DOWNLOADED_SHOWS), shows=(SHOWS,), films=(FILMS,))
        )
        self.plex = PlexRoots()
        self.places = self.make()

    def make(self) -> MovePlaces:
        return MovePlaces(
            self.settings, self.rules, self.plex, is_folder=lambda folder: folder in self.there
        )

    def wanted(self, **changes: Any) -> dict[str, Any]:
        return {"name": "Library", "shows_folder": SHOWS, "films_folder": FILMS, **changes}


class FirstPlaceTests(PlacesCase):
    async def test_the_owners_two_rules_give_the_library_place(self) -> None:
        """The owner's shape: AirGrabber's downloads folders are watched, the two rules sort
        into Multimedia\\Series and \\Movies, and the folder library lists those too (the carry),
        beside the 'Downloaded and To See' ones: the place is the rules' folders."""
        await self.settings.update(
            series_folders=(DOWNLOADED_SHOWS, SHOWS), film_folders=(DOWNLOADED_FILMS, FILMS)
        )
        found = await self.places.places()
        self.assertEqual(
            [(place.name, place.shows_folder, place.films_folder) for place in found],
            [("Library", SHOWS, FILMS)],
        )
        self.assertTrue(self.settings.current.move_places_filled)

    async def test_where_downloads_land_is_never_the_library_place(self) -> None:
        """The owner's three rules: the one for AirGrabber's downloads sends them to 'Downloaded and To See',
        the two others to the library. What is moved comes from the first, so it is no second answer."""
        self.rules.answer = RuleFolders(
            watched=(WATCHED,), shows=(DOWNLOADED_SHOWS, SHOWS), films=(DOWNLOADED_FILMS, FILMS),
            landing=(DOWNLOADED_SHOWS, DOWNLOADED_FILMS),
        )
        found = await self.places.places()
        self.assertEqual([(p.name, p.shows_folder, p.films_folder) for p in found], [("Library", SHOWS, FILMS)])

    async def test_downloads_that_go_to_the_library_at_once_need_no_place(self) -> None:
        self.rules.answer = RuleFolders(watched=(), shows=(SHOWS,), films=(FILMS,), landing=(SHOWS, FILMS))
        self.plex = PlexRoots(shows=[SHOWS], films=[FILMS])
        self.places = self.make()
        self.assertEqual(await self.places.places(), ())  # "Move to Library" would only say it is all there

    async def test_it_is_filled_in_only_once(self) -> None:
        await self.places.places()
        await self.settings.update(move_places=())  # the owner emptied the list, on the PC
        self.rules.answer = RuleFolders(watched=(), shows=(SHOWS,), films=(FILMS,))
        self.assertEqual(await self.places.places(), ())

    async def test_an_emptied_list_stays_empty_after_a_restart(self) -> None:
        await self.places.places()
        await self.places.replace([])
        again = self.make()
        self.assertEqual(await again.places(), ())

    async def test_without_a_clear_answer_from_the_rules_nothing_is_guessed(self) -> None:
        self.rules.answer = RuleFolders(watched=(), shows=(SHOWS, "D:\\More"), films=())
        self.assertEqual(await self.places.places(), ())
        self.assertFalse(self.settings.current.move_places_filled)  # looked at again next time

    async def test_one_kind_with_a_clear_answer_is_enough(self) -> None:
        self.rules.answer = RuleFolders(watched=(), shows=(SHOWS,), films=())
        found = await self.places.places()
        self.assertEqual([(p.shows_folder, p.films_folder) for p in found], [(SHOWS, "")])

    async def test_a_folder_a_rule_watches_is_never_a_place(self) -> None:
        self.rules.answer = RuleFolders(watched=(SHOWS,), shows=(SHOWS,), films=(FILMS,))
        found = await self.places.places()
        self.assertEqual([(p.shows_folder, p.films_folder) for p in found], [("", FILMS)])

    async def test_without_rules_to_read_it_waits(self) -> None:
        self.rules.answer = None  # MediaForge isn't up yet
        self.plex.found = {"show": ["D:\\Plex\\Series"], "movie": ["D:\\Plex\\Films"]}
        self.assertEqual(await self.places.places(), ())
        self.assertFalse(self.settings.current.move_places_filled)

    async def test_plex_fills_what_the_rules_do_not_say(self) -> None:
        self.rules.answer = RuleFolders(watched=(), shows=(), films=())
        self.plex.found = {"show": ["D:\\Plex\\Series"], "movie": ["D:\\Plex\\Films"]}
        found = await self.places.places()
        self.assertEqual(
            [(p.shows_folder, p.films_folder) for p in found], [("D:\\Plex\\Series", "D:\\Plex\\Films")]
        )

    async def test_two_plex_libraries_of_a_kind_are_no_clear_answer(self) -> None:
        self.rules.answer = RuleFolders(watched=(), shows=(), films=())
        self.plex.found = {"show": ["D:\\A", "D:\\B"], "movie": []}
        self.assertEqual(await self.places.places(), ())

    async def test_a_plex_place_that_is_a_downloads_folder_under_another_spelling_is_never_the_library(self) -> None:
        """Plex's library folder mapped through a wrong path pair lands on the downloads folder (other case, other slash)."""
        self.rules.answer = RuleFolders(
            watched=(WATCHED,), shows=(), films=(), landing=(DOWNLOADED_SHOWS, DOWNLOADED_FILMS)
        )
        self.plex.found = {
            "show": ["\\\\NAS\\multimedia\\Downloaded and To See\\Series"],
            "movie": ["\\\\NAS\\Multimedia\\DOWNLOADED and To See\\Movies\\"],
        }
        self.assertEqual(await self.places.places(), ())
        self.assertFalse(self.settings.current.move_places_filled)

    async def test_the_rules_win_over_plex(self) -> None:
        self.plex.found = {"show": ["D:\\Plex\\Series"], "movie": ["D:\\Plex\\Films"]}
        found = await self.places.places()
        self.assertEqual([(p.shows_folder, p.films_folder) for p in found], [(SHOWS, FILMS)])

    async def test_the_name_is_in_the_language_of_the_app(self) -> None:
        set_language(Language.NL)
        try:
            found = await self.places.places()
        finally:
            set_language(Language.EN)
        self.assertEqual(found[0].name, "Bibliotheek")

    async def test_a_saved_list_is_never_filled_over(self) -> None:
        await self.places.replace([self.wanted(name="Keep", films_folder="")])
        self.assertEqual([p.name for p in await self.places.places()], ["Keep"])


class ChangeTests(PlacesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.settings.update(move_places_filled=True)  # no first fill in the way

    async def test_a_saved_list_keeps_ids_and_gives_new_ones(self) -> None:
        first = await self.places.replace([self.wanted()])
        self.assertEqual([p.id for p in first], [1])
        second = await self.places.replace(
            [
                {"id": 1, **self.wanted()},
                self.wanted(name="Kids", films_folder=DOWNLOADED_FILMS, shows_folder=""),
            ]
        )
        self.assertEqual([(p.id, p.name) for p in second], [(1, "Library"), (2, "Kids")])
        self.assertEqual(self.settings.current.move_places, tuple(second))

    async def test_no_name_a_name_twice_and_no_folder_at_all_are_refused(self) -> None:
        for bad, why in (
            (self.wanted(name="  "), "name"),
            (self.wanted(shows_folder="", films_folder=""), "folder"),
        ):
            with self.subTest(why), self.assertRaises(PlacesRefused):
                await self.places.replace([bad])
        with self.assertRaises(PlacesRefused):
            await self.places.replace([self.wanted(), self.wanted(name=" library ")])
        self.assertEqual(self.settings.current.move_places, ())

    async def test_a_folder_that_is_not_there_is_refused_with_one_sentence(self) -> None:
        with self.assertRaises(PlacesRefused) as raised:
            await self.places.replace([self.wanted(shows_folder="D:\\Nowhere")])
        self.assertEqual(str(raised.exception), "AirGrabber can't find that folder, so choose another one.")

    async def test_a_folder_a_rule_watches_is_refused(self) -> None:
        for folder in (WATCHED, WATCHED + "\\Inside"):
            self.there.add(folder)
            with self.subTest(folder), self.assertRaises(PlacesRefused) as raised:
                await self.places.replace([self.wanted(shows_folder=folder)])
            self.assertIn("watches", str(raised.exception))

    async def test_more_than_the_most_is_refused(self) -> None:
        many = [self.wanted(name=f"Place {n}") for n in range(MAX_PLACES + 1)]
        with self.assertRaises(PlacesRefused):
            await self.places.replace(many)

    async def test_all_or_nothing(self) -> None:
        await self.places.replace([self.wanted()])
        with self.assertRaises(PlacesRefused):
            await self.places.replace([self.wanted(name="Fine"), self.wanted(name="Bad", shows_folder="D:\\x")])
        self.assertEqual([p.name for p in self.settings.current.move_places], ["Library"])

    async def test_without_mediaforge_the_watched_folders_cannot_be_checked(self) -> None:
        self.rules.answer = None
        with self.assertRaises(ForgeNotReady):
            await self.places.replace([self.wanted()])

    async def test_a_share_that_does_not_answer_in_time_is_a_timeout(self) -> None:
        import asyncio
        import time

        def slow(folder: str) -> bool:
            time.sleep(0.3)
            return True

        places = MovePlaces(self.settings, self.rules, self.plex, is_folder=slow, timeout_s=0.05)
        with self.assertRaises(asyncio.TimeoutError):
            await places.replace([self.wanted()])
        self.assertEqual(self.settings.current.move_places, ())

    async def test_wrong_shapes_are_refused(self) -> None:
        for bad in (["x"], [{"name": 1, "shows_folder": SHOWS}], [{"name": "A", "shows_folder": 3}], [{"id": "z", **self.wanted()}]):
            with self.subTest(bad), self.assertRaises(PlacesRefused):
                await self.places.replace(bad)


class ModelTests(unittest.TestCase):
    def test_places_are_a_machine_field_and_not_in_a_backup(self) -> None:
        from app.services.backup import MACHINE_FIELDS, settings_for_backup

        self.assertLessEqual({"move_places", "move_places_filled"}, MACHINE_FIELDS)
        place = MovePlace(id=1, name="Library", shows_folder=SHOWS)
        kept = settings_for_backup(Settings(move_places=(place,)), include_secrets=False)
        self.assertNotIn("move_places", kept)

    def test_a_place_round_trips_through_the_settings(self) -> None:
        place = MovePlace(id=3, name="Kids", films_folder=FILMS)
        again = Settings.model_validate(Settings(move_places=(place,)).model_dump(mode="json"))
        self.assertEqual(again.move_places, (place,))

    def test_a_stored_place_a_newer_version_wrote_is_kept_apart(self) -> None:
        stored = Settings(move_places=(MovePlace(id=1, name="A", shows_folder="x"),)).model_dump(mode="json")
        stored["move_places"][0]["colour"] = "red"  # a field only a newer version knows
        self.assertEqual(Settings.model_validate(stored).move_places[0].name, "A")


if __name__ == "__main__":
    unittest.main()
