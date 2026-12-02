"""Fix match in Plex… (app/ui/fix_match_dialog.py) for a Library film card Plex got wrong
(`needs_fix`), its "Fix match" pill on the card, the page read again when Plex's cards change,
and a poster that is never a wide picture (ImageCache.poster). Fakes and MockTransport only."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any
from unittest import mock

from app.models import Movie
from app.models.plex import PlexTitle
from app.services.images import ImageCache
from app.services.plex import PlexError
from app.services.tmdb import TMDBError
from app.ui.fix_match_dialog import (
    NOT_MATCHED,
    NOTHING_FOUND,
    FixMatchDialog,
    film_line,
    search_words,
)
from tests.test_backup_dialog import DialogTestCase
from tests.test_images import CacheCase, encode, url_for

WRONG = PlexTitle(kind="movie", key="501", title="The Lion the Witch", year=2005, needs_fix=True)
NARNIA = Movie(id=411, title="The Chronicles of Narnia", release_date=date(2005, 12, 7))
OTHER = Movie(id=412, title="Narnia (a documentary)")


class WordsTests(DialogTestCase):
    def test_the_search_and_the_rows(self) -> None:
        self.assertEqual(search_words(WRONG), "The Lion the Witch 2005")
        self.assertEqual(search_words(PlexTitle(kind="movie", key="1", title="X")), "X")
        self.assertEqual(film_line(NARNIA), "The Chronicles of Narnia (2005)")
        self.assertEqual(film_line(OTHER), "Narnia (a documentary)")


class DialogTests(DialogTestCase):
    async def make(self, found: list[Movie], fix: Any) -> tuple[FixMatchDialog, list[str], list[str]]:
        asked: list[str] = []
        said: list[str] = []

        async def search(words: str) -> list[Movie]:
            asked.append(words)
            return found

        dialog = FixMatchDialog(self.root, WRONG, search=search, fix=fix, on_fixed=said.append)
        self.keep(dialog)
        await self.settle()
        return dialog, asked, said

    async def until(self, check: Any) -> None:
        for _ in range(100):
            await self.settle()
            if check():
                return
        self.fail("never happened")

    async def test_picks_the_film_and_plex_takes_it(self) -> None:
        fixed: list[tuple[str, int]] = []

        async def fix(title: PlexTitle, tmdb_id: int) -> bool:
            fixed.append((title.key, tmdb_id))
            return True

        dialog, asked, said = await self.make([NARNIA, OTHER], fix)
        self.assertEqual(asked, ["The Lion the Witch 2005"])  # from the card's clean name
        self.assertEqual([row.cget("text") for row in dialog.rows], [film_line(NARNIA), film_line(OTHER)])
        dialog.rows[0].invoke()
        await self.until(lambda: not dialog.winfo_exists())
        self.assertEqual(fixed, [("501", 411)])
        self.assertEqual(said, ["Plex is fixing The Chronicles of Narnia. Its card updates in a moment."])

    async def test_what_fails_says_so_and_another_can_be_picked(self) -> None:
        answers: list[Any] = [False, PlexError("Plex didn't answer, so try again in a moment.")]

        async def fix(title: PlexTitle, tmdb_id: int) -> bool:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return bool(answer)

        dialog, _asked, said = await self.make([NARNIA], fix)
        dialog.rows[0].invoke()
        await self.until(lambda: dialog.line.cget("text") == NOT_MATCHED)
        self.assertEqual(dialog.rows[0].cget("state"), "normal")
        dialog.rows[0].invoke()
        await self.until(lambda: "didn't answer" in dialog.line.cget("text"))
        self.assertTrue(dialog.winfo_exists())
        self.assertEqual(said, [])

    async def test_nothing_found_or_tmdb_away(self) -> None:
        async def fix(title: PlexTitle, tmdb_id: int) -> bool:
            return True

        dialog, _asked, _said = await self.make([], fix)
        self.assertEqual(dialog.line.cget("text"), NOTHING_FOUND)

        async def away(words: str) -> list[Movie]:
            raise TMDBError("away")

        dialog._search = away
        dialog.start_search()
        await self.until(lambda: "TMDB" in dialog.line.cget("text") and dialog.line.cget("text") != NOTHING_FOUND)


class CardTests(DialogTestCase):
    async def test_a_wrong_film_gets_the_pill_and_it_opens_the_dialog(self) -> None:
        from app.services.plex_library import LibraryContents, LibraryKindTab
        from tests.test_continue_watching import FakeService
        from app.ui.views.library_view import LibraryView

        right = PlexTitle(kind="movie", key="502", title="Right Film", year=2020)
        fix = mock.AsyncMock(return_value=True)
        search = mock.AsyncMock(return_value=[NARNIA])
        view = LibraryView(
            self.root,
            service=FakeService(LibraryContents(films=(WRONG, right))),  # type: ignore[arg-type]
            posters=mock.Mock(get=mock.AsyncMock(return_value=None), poster=mock.AsyncMock(return_value=None)),
            settings=self.settings(),
            status=lambda text, clear_after_ms=None: None,
            on_open_show=mock.AsyncMock(return_value=True),
            on_open_film=lambda found: None,
            fix_match=fix,
            search_films=search,
        )
        view.pack(fill="both", expand=True)
        self.keep(view)
        view.set_kind(LibraryKindTab.FILMS)
        await view.load()
        await self.settle()
        cards = {card.title.key: card for card in view.cards}
        self.assertTrue(cards["501"].can_fix)
        self.assertFalse(cards["502"].can_fix)
        with mock.patch("app.ui.fix_match_dialog.FixMatchDialog") as dialog:
            cards["501"].press_fix()
        self.assertIs(dialog.call_args.args[1], WRONG)

    def test_the_page_is_read_again_when_plexs_cards_change(self) -> None:
        from app.ui.main_window import MainWindow, Mode

        for mode in (Mode.LIBRARY, Mode.MOVIES):
            window = mock.Mock(_mode=mode)
            MainWindow._on_library_page_changed(window)
            window._library_view.invalidate.assert_called_once()
            self.assertEqual(window._library_view.refresh_quietly.call_count, 1 if mode is Mode.LIBRARY else 0)


class OpenTests(DialogTestCase):
    def test_a_wrong_film_opens_by_tmdbs_guess_else_the_picker(self) -> None:
        from app.ui import main_window
        from app.ui.main_window import MainWindow

        window = mock.Mock()
        guessed = WRONG.model_copy(update={"guess_tmdb_id": 411})
        with mock.patch.object(main_window, "spawn") as spawn:
            MainWindow._open_plex_film(window, guessed)
        window._movie_windows.open_movie_id.assert_called_once()
        self.assertEqual(window._movie_windows.open_movie_id.call_args.args[0], 411)
        spawn.assert_called_once()
        window = mock.Mock()
        MainWindow._open_plex_film(window, WRONG)  # no ids, no guess: the picker
        window._library_view.fix_match.assert_called_once_with(WRONG)


class PosterTests(CacheCase):
    async def test_a_wide_picture_is_never_a_poster(self) -> None:
        wide, tall = url_for(1), url_for(2)
        self.server.serve(wide, encode(size=(320, 180)))  # a video frame
        self.server.serve(tall, encode(size=(200, 300)))
        cache = self.make_cache()
        self.assertIsNone(await cache.poster(wide, (102, 150)))
        self.assertIsNotNone(await cache.poster(tall, (102, 150)))
        self.assertIsNotNone(await cache.get(wide, (102, 150)))  # elsewhere it may still show
        requests = len(self.server.requests)
        self.assertIsNone(await cache.poster(wide, (102, 150)))  # remembered
        self.assertEqual(len(self.server.requests), requests)
        self.assertIsInstance(cache, ImageCache)
        await asyncio.sleep(0)
