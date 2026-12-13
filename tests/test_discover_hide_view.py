"""Settings → Pages' "Languages to hide" and "Genres to hide" (app/ui/settings_hide.py)."""

from __future__ import annotations

import unittest

from app import i18n
from app.models import Language, Settings
from app.services.discover_hide import genre_groups
from app.ui.settings_hide import (
    columns_for,
    genres_to_store,
    languages_to_store,
    ticked_genres,
)
from app.ui.settings_pages_registry import PAGE_PAGES
from tests.forge.tk import pump_until
from tests.test_settings_registry import RegistryCase

HORROR = 27
FAMILY, KIDS = 10751, 10762
NEWS = 10763


class StoredValueTests(unittest.TestCase):
    def test_a_language_tick_adds_and_takes_away_only_its_own_code(self) -> None:
        offered = ("hi", "ta", "en")
        self.assertEqual(languages_to_store((), offered, {"ta"}), ("ta",))
        self.assertEqual(languages_to_store(("ta",), offered, {"ta", "hi"}), ("ta", "hi"))
        self.assertEqual(languages_to_store(("ta", "hi"), offered, {"hi"}), ("hi",))
        # A code no tick shows stays.
        self.assertEqual(languages_to_store(("xx", "hi"), offered, set()), ("xx",))

    def test_a_genre_tick_covers_films_and_series(self) -> None:
        groups = genre_groups()
        films, shows = genres_to_store(Settings(), groups, {"family"})
        self.assertEqual(films, (FAMILY,))
        self.assertEqual(shows, (FAMILY, KIDS))
        stored = Settings(discover_hide_film_genres=films, discover_hide_show_genres=shows)
        self.assertEqual(ticked_genres(stored, groups), {"family"})
        self.assertEqual(genres_to_store(stored, groups, set()), ((), ()))

    def test_an_untouched_choice_keeps_what_is_stored(self) -> None:
        groups = genre_groups()
        stored = Settings(discover_hide_show_genres=(KIDS, 99999))
        self.assertEqual(ticked_genres(stored, groups), {"family"})
        films, shows = genres_to_store(stored, groups, {"family", "horror"})
        self.assertEqual(films, (HORROR,))
        self.assertEqual(shows, (KIDS, 99999))

    def test_columns(self) -> None:
        self.assertEqual(columns_for(862), 5)  # the widest page: the Indian languages on row one
        self.assertEqual(columns_for(542), 3)
        self.assertEqual(columns_for(100), 2)


class SettingsBoxTests(RegistryCase):
    async def test_the_pages_page_offers_both_lists(self) -> None:
        dialog, _forge = self.window(section=PAGE_PAGES)
        dialog.box(PAGE_PAGES, "Languages to hide")
        dialog.box(PAGE_PAGES, "Genres to hide")
        assert dialog.hidden_languages is not None and dialog.hidden_genres is not None
        self.assertEqual(
            list(dialog.hidden_languages.ticks)[:5], ["hi", "ta", "te", "ml", "kn"]
        )
        self.assertEqual(
            list(dialog.hidden_genres.ticks), [group.key for group in genre_groups()]
        )
        self.assertEqual(dialog.hidden_languages.ticked(), set())

    async def test_a_click_stores_itself(self) -> None:
        dialog, _forge = self.window(section=PAGE_PAGES)
        assert dialog.hidden_languages is not None and dialog.hidden_genres is not None
        service = dialog._settings
        dialog.hidden_languages.ticks["hi"].toggle()
        await pump_until(self.root, lambda: service.current.discover_hide_languages == ("hi",))
        dialog.hidden_genres.ticks["family"].toggle()
        await pump_until(
            self.root, lambda: service.current.discover_hide_show_genres == (FAMILY, KIDS)
        )
        self.assertEqual(service.current.discover_hide_film_genres, (FAMILY,))
        dialog.hidden_languages.ticks["hi"].toggle()
        await pump_until(self.root, lambda: service.current.discover_hide_languages == ())

    async def test_a_change_from_elsewhere_shows(self) -> None:
        dialog, _forge = self.window(section=PAGE_PAGES)
        assert dialog.hidden_languages is not None and dialog.hidden_genres is not None
        languages, genres = dialog.hidden_languages, dialog.hidden_genres
        await dialog._settings.update(
            discover_hide_languages=("ta",), discover_hide_show_genres=(NEWS,)
        )
        await pump_until(self.root, lambda: languages.ticked() == {"ta"})
        self.assertEqual(genres.ticked(), {"news"})

    async def test_the_names_are_dutch_in_dutch(self) -> None:
        i18n.set_language(Language.NL)
        dialog, _forge = self.window(section=PAGE_PAGES)
        dialog.box(PAGE_PAGES, "Talen om te verbergen")
        dialog.box(PAGE_PAGES, "Genres om te verbergen")


if __name__ == "__main__":
    unittest.main()
