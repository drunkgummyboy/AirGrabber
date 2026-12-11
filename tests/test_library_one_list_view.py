"""The window's side of "Show my library as: Two parts / One list"
(docs/folder-library/2026-12-10-one-list-contract.md, "The window"): the choice on the Library
page and in Settings → Pages (only with both Plex and the folders), the one list without the
shelf switch, the "In both" mark, ▶ Play taking the folder copy first, and Send to phone offering
everything from where it is. On a hidden Tk root with stand-ins; nothing reads a folder or asks
Plex."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.i18n import t
from app.i18n_nl import NL
from app.models import CardSize, LibraryViewChoice
from app.models.plex import PlexEpisode, PlexTitle, PlexVideo
from app.services.phone.sends import PhoneSends
from app.services.playback import ShowTitles
from app.services.plex import PlexUnreachable
from app.services.plex_library import LibraryContents, LibraryKindTab, LibraryShow, Shelf
from app.ui.card_scale import CardScale
from app.ui.main_window import MainWindow
from app.ui.play_control import Play
from app.ui.send_to_phone import (
    HOW_BOTH_TEXT,
    LOADING_BOTH_TEXT,
    NO_EPISODES_BOTH_TEXT,
    PLEX_AWAY_BOTH_TEXT,
    THERE_TEXT,
    InBoth,
    SendToPhoneDialog,
    in_both,
)
from app.ui.settings_pages_registry import PAGE_PAGES
from app.ui.settings_search import search
from tests.plex_link import TOKEN
from tests.test_backup_dialog import texts
from tests.test_library_view import FILES, NOW, FakeService, PageCase
from tests.test_phone_sends import NOW as SENT_AT
from tests.test_phone_sends import FakeCopies, WindowCase
from tests.test_settings_registry import RegistryCase, shown_texts

PLEX_SHOW = PlexTitle(kind="show", key="1001", title="The Ark", tmdb_id=7, seasons=2, episodes=20)
FOLDER_SHOW = PlexTitle(kind="show", key="folder:show:7", title="The Ark", tmdb_id=7)
PLEX_FILM = PlexTitle(kind="movie", key="3001", title="Dune", tmdb_id=9, resolution="720p")
FOLDER_FILM = PlexTitle(kind="movie", key="folder:movie:9", title="Dune", tmdb_id=9)
LONE_FILM = PlexTitle(kind="movie", key="folder:movie:4", title="Nightfall", tmdb_id=4)


class FakePlay:
    def __init__(self) -> None:
        self.films: list[tuple[str, bool]] = []
        self.picked: list[Any] = []

    def resume(self, item: Any) -> None:
        pass

    def film(self, title: PlexTitle, *, both: bool = False) -> None:
        self.films.append((title.key, both))

    def pick(self, master: Any, titles: Any) -> None:
        self.picked.append(titles)

    def close(self) -> None:
        pass


def one_list_service(*, one_list: bool = True) -> FakeService:
    shelves: dict[Shelf, LibraryContents] = {
        "plex": LibraryContents(
            shows=(LibraryShow(PLEX_SHOW),), films=(PLEX_FILM,), checked_at=NOW
        ),
        "downloaded": LibraryContents(
            shows=(LibraryShow(FOLDER_SHOW),), films=(FOLDER_FILM, LONE_FILM), checked_at=NOW
        ),
    }
    service = FakeService(LibraryContents(), shelves)
    service.one_list = one_list
    service.all = LibraryContents(
        shows=(LibraryShow(PLEX_SHOW),),
        films=(PLEX_FILM, LONE_FILM),
        checked_at=NOW,
        twins={"1001": FOLDER_SHOW, "3001": FOLDER_FILM},
    )
    return service


def badge_texts(card: Any) -> list[str]:
    return [badge.text for badge in card._badges]


class ChoiceTests(PageCase):
    async def test_the_choice_shows_only_with_both(self) -> None:
        service = one_list_service(one_list=False)
        both = dict(service.on)
        service.on = {"plex": both["plex"]}
        view = self.view(LibraryContents(), service=service)
        await view.load()
        await self.settle()
        self.assertFalse(view.view_choice_shown)

        service.on = both
        await view.load()
        await self.settle()
        self.assertTrue(view.view_choice_shown)
        self.assertEqual(view.view_menu.get(), t("Two parts"))
        self.assertEqual(view.view_menu.cget("values"), [t("Two parts"), t("One list")])
        self.assertIn("Show my library as", texts(view))
        # In the header, just left of the search box.
        self.assertIs(view.view_choice.master, view.header)
        self.assertLess(
            view.view_choice.grid_info()["column"], view.search.grid_info()["column"]
        )
        self.assertTrue(view.shelf_switch_shown)  # two parts: as before
        for text in ("Show my library as", "Two parts", "One list", "In both"):
            self.assertIn(text, NL)

    async def test_one_list_has_no_switch_and_one_grid(self) -> None:
        service = one_list_service()
        checked: list[str] = []
        read = mock.Mock()
        view = self.view(
            LibraryContents(), service=service, on_checked=checked.append,
            read_downloaded=read, unrecognised=lambda: FILES, on_tidy=lambda paths: None,
            reach=lambda: ["Can't reach it"],
        )
        view.refresh_if_stale()
        await self.settle()
        self.assertEqual(service.asked, ["all"])  # not each shelf too
        self.assertFalse(view.shelf_switch_shown)
        self.assertEqual(view.shelf, "all")
        self.assertEqual(view.view_menu.get(), t("One list"))
        local = NOW.astimezone().strftime("%H:%M")
        self.assertEqual(checked[-1], f"From Plex and your folders · checked {local}")
        self.assertEqual([card.title.key for card in view.cards], ["1001"])
        self.assertEqual(view.kind_tabs[LibraryKindTab.FILMS].count.cget("text").strip(), "2")
        view.set_kind(LibraryKindTab.FILMS)
        await self.settle()
        self.assertEqual(sorted(card.title.key for card in view.cards), ["3001", "folder:movie:4"])
        # The folders' own lines stay: there is no other place for them.
        self.assertIn("Couldn't recognise (3)", texts(view))
        self.assertEqual([label.cget("text") for label in view.reach_labels], ["Can't reach it"])
        self.assertEqual(read.call_count, 1)  # opening it reads the folders again

    async def test_choosing_stores_it_and_the_page_follows(self) -> None:
        service = one_list_service(one_list=False)
        view = self.view(LibraryContents(), service=service)
        view._settings.subscribe(
            lambda new: setattr(service, "one_list", new.library_view is LibraryViewChoice.ONE)
        )
        await view.load()
        await self.settle()
        view.set_shelf("downloaded")
        view.view_menu._dropdown_callback(t("One list"))  # as a pick from the menu
        await self.settle()
        self.assertIs(view._settings.current.library_view, LibraryViewChoice.ONE)
        self.assertEqual(view.shelf, "all")
        view.view_menu._dropdown_callback(t("Two parts"))
        await self.settle()
        self.assertIs(view._settings.current.library_view, LibraryViewChoice.TWO)
        self.assertEqual(view.shelf, "downloaded")  # the shelf chosen before, back

    async def test_continue_watching_is_one_row(self) -> None:
        source = mock.AsyncMock(return_value=[])
        view = self.view(LibraryContents(), service=one_list_service(), continue_watching=source)
        await view.load()
        await self.settle()
        source.assert_awaited_with("all")

    async def test_a_card_in_both_says_so_and_plays_the_folder_copy(self) -> None:
        play = FakePlay()
        view = self.view(LibraryContents(), service=one_list_service(), play=play)
        await view.load()
        await self.settle()
        [show] = view.cards
        self.assertEqual(badge_texts(show), [t("In both")])
        self.assertEqual(show._badges[0].tip, t("In Plex and in your folders"))
        show._on_play()
        [titles] = play.picked
        self.assertEqual(titles, ShowTitles(plex=PLEX_SHOW, folders=FOLDER_SHOW))

        view.set_kind(LibraryKindTab.FILMS)
        await self.settle()
        by_key = {card.title.key: card for card in view.cards}
        dune, lone = by_key["3001"], by_key["folder:movie:4"]
        self.assertEqual(badge_texts(dune)[-1], t("In both"))  # after the amber one
        self.assertEqual(len(badge_texts(dune)), 1)  # no film search: nothing but the mark
        self.assertEqual(badge_texts(lone), [])
        dune._on_play()
        lone._on_play()
        self.assertEqual(play.films, [("3001", True), ("folder:movie:4", False)])

    async def test_two_parts_marks_nothing(self) -> None:
        view = self.view(LibraryContents(), service=one_list_service(one_list=False))
        await view.load()
        await self.settle()
        self.assertEqual([badge_texts(card) for card in view.cards], [[]])

    async def test_pills_that_dont_fit_side_by_side_go_below(self) -> None:
        scale = CardScale.of(CardSize.XS)
        view = self.view(
            LibraryContents(), service=one_list_service(), card_scale=lambda: scale,
            on_upgrade_film=lambda title: None,
        )
        await view.load()
        view.set_kind(LibraryKindTab.FILMS)
        await self.settle()
        [dune] = [card for card in view.cards if card.title.key == "3001"]
        self.assertEqual(badge_texts(dune), [t("⬆ Upgrade"), t("In both")])
        canvas = dune._sheet
        boxes = [canvas.bbox(image) for image, _text in dune._badge_items]
        width = dune._units[0] * dune.scaling
        self.assertTrue(all(right <= width for _left, _top, right, _bottom in boxes))
        upgrade, both = boxes
        self.assertTrue(both[1] >= upgrade[3] or both[0] >= upgrade[2])  # never over each other


class SettingsLineTests(RegistryCase):
    """Settings → Pages has the same choice, only with both."""

    async def test_the_line_shows_only_with_both_and_stores(self) -> None:
        dialog, _forge = self.window()
        dialog.show_section(PAGE_PAGES)
        self.assertNotIn("Show my library as", shown_texts(dialog.page(PAGE_PAGES)))
        self.assertEqual(search("show my library", dialog._search_places()), [])

        await dialog._settings.update(
            plex_token=TOKEN, folder_library_on=True, film_folders=("D:/Films",)
        )
        self.assertIn("Show my library as", shown_texts(dialog.page(PAGE_PAGES)))
        self.assertTrue(search("show my library", dialog._search_places()))
        choice = dialog.library_choice
        assert choice is not None
        self.assertEqual(choice.get(), "Two parts")
        choice.set("One list", from_button_callback=True)  # as a click on it
        await pause()
        self.assertIs(dialog._settings.current.library_view, LibraryViewChoice.ONE)

        # Changed elsewhere (the Library page, a phone): the line follows.
        await dialog._settings.update(library_view=LibraryViewChoice.TWO)
        self.assertEqual(choice.get(), "Two parts")
        await dialog._settings.update(folder_library_on=False)
        self.assertNotIn("Show my library as", shown_texts(dialog.page(PAGE_PAGES)))


async def pause() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


class PlayBothTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_film_in_both_plays_the_folders_copy(self) -> None:
        video = PlexVideo(key="movie:9", title="Dune", file="D:/Films/Dune.mkv")
        playback = SimpleNamespace(
            film=mock.AsyncMock(return_value=FOLDER_FILM),
            film_video=mock.AsyncMock(return_value=video),
        )
        player = mock.Mock()
        play = Play(playback, player, lambda *args, **kwargs: None)  # type: ignore[arg-type]
        play.film(PLEX_FILM, both=True)
        await play.settled()
        playback.film.assert_awaited_once_with(9, None)
        playback.film_video.assert_awaited_once_with(FOLDER_FILM)
        player.play.assert_called_once_with(FOLDER_FILM, video, ask_resume=True)


PLEX_COPY = PlexTitle(kind="show", key="1002", title="The Ark", tmdb_id=7, episodes=1)
BOTH_SHOWS = InBoth(plex=(PLEX_SHOW, PLEX_COPY), folders=FOLDER_SHOW)
THEIR_EPISODES = {
    "1001": [
        PlexEpisode(key="1011", season=1, episode=1, title="One"),
        PlexEpisode(key="1012", season=1, episode=2, title="Two"),
    ],
    "1002": [PlexEpisode(key="1021", season=2, episode=1, title="Later")],
    "folder:show:7": [  # as FolderPlaying orders them: the specials last
        PlexEpisode(key="episode:7:1:2", season=1, episode=2),
        PlexEpisode(key="episode:7:1:3", season=1, episode=3),
        PlexEpisode(key="episode:7:3:1", season=3, episode=1),
        PlexEpisode(key="episode:7:0:1", season=0, episode=1),
    ],
}


class SendBothTests(WindowCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sends = PhoneSends(self.settings, copies=FakeCopies(), now=lambda: SENT_AT)  # type: ignore[arg-type]
        self.plex_answers = True

    async def read(self, title: PlexTitle) -> list[PlexEpisode]:
        if not self.plex_answers and not title.key.startswith("folder:"):
            raise PlexUnreachable("no answer")
        return list(THEIR_EPISODES.get(title.key, []))

    def dialog(self, title: PlexTitle, both: InBoth) -> SendToPhoneDialog:
        dialog = SendToPhoneDialog(
            self.window, title=title, both=both, phones=self.settings.current.phone_devices,
            people=self.profiles.people, current_person=self.profiles.current_id,
            sends=self.sends, episodes=self.read, on_sent=lambda text: None,
        )
        self.addCleanup(dialog.close)
        return dialog

    def keys_on_the_way(self) -> set[str]:
        return {order.key for order in self.sends.orders_for("a")}

    async def test_every_episode_from_where_it_is(self) -> None:
        # 1x02 was sent from Downloaded before the lists became one.
        await self.sends.send_episodes(self.alex, FOLDER_SHOW, THEIR_EPISODES["folder:show:7"][:1])
        dialog = self.dialog(PLEX_SHOW, BOTH_SHOWS)
        self.assertEqual(str(dialog.note.cget("text")), t(LOADING_BOTH_TEXT))
        await dialog.settled()
        await self.settle()
        # Plex's where Plex has it (a second Plex copy's too), the folders' for the rest; by
        # season as Plex orders them.
        self.assertEqual(
            list(dialog.ticks),
            ["episode:7:0:1", "1011", "1012", "episode:7:1:3", "1021", "episode:7:3:1"],
        )
        self.assertEqual(str(dialog.note.cget("text")), t(HOW_BOTH_TEXT))
        self.assertEqual(str(dialog.ticks["1012"].cget("state")), "disabled")  # not sent twice
        for tick in dialog.season_ticks.values():
            tick.toggle()
        dialog.send()
        await dialog.settled()
        self.assertEqual(
            self.keys_on_the_way(),
            {"episode:7:1:2", "episode:7:0:1", "1011", "episode:7:1:3", "1021", "episode:7:3:1"},
        )

    async def test_plex_not_answering_leaves_the_folders_episodes(self) -> None:
        self.plex_answers = False
        dialog = self.dialog(PLEX_SHOW, BOTH_SHOWS)
        await dialog.settled()
        await self.settle()
        self.assertEqual(len(dialog.ticks), 4)
        self.assertIn("episode:7:1:2", dialog.ticks)
        self.assertEqual(str(dialog.note.cget("text")), t(PLEX_AWAY_BOTH_TEXT))

    async def test_a_film_in_both_goes_as_plexs_copy(self) -> None:
        card = PLEX_FILM.model_copy(update={"resolution": "4K"})  # the best of both on the card
        plex = PLEX_FILM.model_copy(update={"resolution": "1080p"})
        both = InBoth(plex=(plex,), folders=FOLDER_FILM)
        dialog = self.dialog(card, both)
        self.assertIsNone(dialog.phone_sized)  # Plex's copy isn't 4K
        dialog.send()
        await dialog.settled()
        self.assertEqual(self.keys_on_the_way(), {"3001"})
        # Opened from the folders' side of it (its Continue watching card): still there.
        again = self.dialog(FOLDER_FILM, both)
        self.assertEqual(str(again.note.cget("text")), t(THERE_TEXT))

    async def test_a_film_sent_from_downloaded_before_isnt_sent_twice(self) -> None:
        await self.sends.send_film(self.alex, FOLDER_FILM)
        dialog = self.dialog(PLEX_FILM, InBoth(plex=(PLEX_FILM,), folders=FOLDER_FILM))
        self.assertEqual(str(dialog.note.cget("text")), t(THERE_TEXT))
        self.assertEqual(str(dialog.send_button.cget("state")), "disabled")

    def test_which_titles_are_in_both(self) -> None:
        pairs = {"folder:show:7": ("1001", "1002")}
        plex, folders = [PLEX_COPY, PLEX_SHOW, PLEX_FILM], [FOLDER_SHOW]
        for title in (PLEX_SHOW, FOLDER_SHOW):
            self.assertEqual(in_both(title, pairs, plex, folders), BOTH_SHOWS)
        self.assertIsNone(in_both(PLEX_FILM, pairs, plex, folders))
        self.assertIsNone(in_both(PLEX_SHOW, None, plex, folders))  # two parts
        for text in (HOW_BOTH_TEXT, LOADING_BOTH_TEXT, PLEX_AWAY_BOTH_TEXT, NO_EPISODES_BOTH_TEXT):
            self.assertIn(text, NL)

    async def test_the_main_window_sends_from_both_in_the_one_list(self) -> None:
        library = SimpleNamespace(
            merged=True, pairs=mock.AsyncMock(return_value={"folder:show:7": ("1001", "1002")})
        )
        window: Any = SimpleNamespace(
            _services=SimpleNamespace(
                phone=SimpleNamespace(
                    available=True, phones=lambda: self.settings.current.phone_devices,
                    people=self.profiles.people,
                ),
                plex_library=library,
                plex=SimpleNamespace(titles=mock.AsyncMock(return_value=[PLEX_SHOW, PLEX_COPY])),
                folder_playing=SimpleNamespace(titles=mock.AsyncMock(return_value=[FOLDER_SHOW])),
            ),
            winfo_exists=lambda: True,
        )
        window._open_send_dialog = mock.Mock()
        window._send_from_both = lambda title, over: MainWindow._send_from_both(window, title, over)
        MainWindow._send_to_phone(window, PLEX_SHOW)
        await self.settle()
        window._open_send_dialog.assert_called_once_with(PLEX_SHOW, BOTH_SHOWS, None)
        # Two parts: at once, with nothing to look up.
        library.merged = False
        window._open_send_dialog.reset_mock()
        MainWindow._send_to_phone(window, PLEX_SHOW)
        window._open_send_dialog.assert_called_once_with(PLEX_SHOW, None, None)


if __name__ == "__main__":
    unittest.main()
