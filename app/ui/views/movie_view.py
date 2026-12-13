"""Movie discovery: the user's watchlist first (stored data, no TMDB needed), then TMDB's
shelves: just dropped digitally, trending, upcoming digital releases, each with See more."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from app.i18n import N_, t
from app.models import Movie
from app.services import DiscoveryService, ImageCache, SettingsService, WatchlistService
from app.services.library_source import has_library
from app.ui import library_words, theme
from app.ui.card_scale import FULL, CardScale
from app.ui.download_control import DownloadActions
from app.ui.media_cards import MovieCard
from app.ui.shelf_filter import MOVIE_GENRES, Genre, genres_of
from app.ui.views.base import StatusReporter
from app.ui.views.shelves import MoreItems, Shelf, ShelvesView
from app.ui.watchlist_cards import WatchlistShelf
from app.ui.widgets import destroy_tree


class MovieView(ShelvesView[Movie]):
    """The watchlist shelf and TMDB's film shelves under a header with a Refresh button.

    The watchlist shelf stays across reloads (and while TMDB loads or fails) and follows the
    watchlist by itself; it hides while the list is empty. The filter bar leaves it alone: it
    filters TMDB's shelves only, and "Hide what I already have" (offered only while there is a
    library: Plex, the folder library, or both, app/services/library_source.py; the only thing
    that counts as had) hides the films in it (their cards' library mark).

    TMDB's shelves have See more (ShelvesView's): the next films of the shelf's list
    (`DiscoveryService.more_movies`), the watchlist shelf none.
    """

    _see_more = True

    _body_pady = (0, 5)
    _hide_owned_setting = "hide_owned_movies"
    _hide_owned_tip = N_("Hides the films you have in Plex (your watchlist always stays)")
    _hide_owned_folders_tip = N_(
        "Hides the films you have in your library (your watchlist always stays)"
    )
    _all_owned_text = N_("You already have every film here.")
    # Whether there is a library (Plex or the folder library; `MovieDashboard.plex_connected`),
    # as the last load found it (the hide switch is offered); read by the base class while it
    # builds the filter bar, before the first load.
    _plex_connected = False

    def __init__(
        self,
        master: Any,
        *,
        discovery: DiscoveryService,
        images: ImageCache,
        status: StatusReporter,
        settings: SettingsService,
        on_open_settings: Callable[[], None],
        movie_actions: DownloadActions[Movie],
        watchlist: WatchlistService,
        card_scale: Callable[[], CardScale] = lambda: FULL,
        on_open_movie: Callable[[Movie], None] | None = None,
        **kwargs: Any,
    ) -> None:
        """`on_open_movie`: what a click on a film card's cover or title does (its info
        window)."""
        super().__init__(
            master,
            images=images,
            status=status,
            settings=settings,
            on_open_settings=on_open_settings,
            card_scale=card_scale,
            **kwargs,
        )
        self._discovery = discovery
        self._movie_actions = movie_actions  # the cards' Download and ⋯ buttons
        self._watchlist = watchlist
        self._on_open_movie = on_open_movie
        # The last load's films had: the main source's, and beside Plex the folders' own.
        self._in_plex: frozenset[int] = frozenset()
        self._in_folders: frozenset[int] = frozenset()
        # The same for the films See more added, as their pages said (a quiet reload asks
        # the dashboard about them again), and the dashboard's lists they go on from.
        self._more_in_plex: frozenset[int] = frozenset()
        self._more_in_folders: frozenset[int] = frozenset()
        self._listing = 0
        self.watchlist_shelf = WatchlistShelf(
            self._body,
            watchlist=watchlist,
            images=images,
            actions=movie_actions,
            card_scale=card_scale,
            on_open=on_open_movie,
            plex=discovery.plex_films,
            has_library=lambda: has_library(settings.current),
        )

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=15, pady=5)
        ctk.CTkLabel(
            header, text=t("Movie Discovery"), font=theme.font(22, bold=True), text_color=theme.TEXT
        ).pack(side="left")
        ctk.CTkButton(
            header,
            text=t("↻ Refresh"),
            width=90,
            height=28,
            fg_color="transparent",
            hover_color=theme.SURFACE,
            text_color=theme.BUTTON_TEXT,
            border_width=1,
            border_color=theme.EDGE,
            command=self.reload,
        ).pack(side="right")

    async def _fetch_shelves(self, *, force: bool) -> list[Shelf[Movie]]:
        # A quiet reload keeps what See more added: whether those are had too.
        added = [movie.id for movie in self._added_items()]
        dashboard = await self._discovery.movie_dashboard(force=force, also=added)
        self._plex_connected = dashboard.plex_connected
        self._in_plex = dashboard.in_plex
        self._in_folders = dashboard.in_folders
        self._listing = dashboard.listing
        # The dashboard said it of `added` now; a page added meanwhile keeps its own.
        self._more_in_plex -= set(added)
        self._more_in_folders -= set(added)
        failed = set(dashboard.failed)
        return [
            Shelf(
                "📀",
                t("Just Dropped (Digital)"),
                theme.SECTION_NEW,
                dashboard.just_dropped,
                "just_dropped" in failed,
                "just_dropped",
                "just_dropped" in dashboard.more,
            ),
            Shelf(
                "🔥",
                t("Trending Movies"),
                theme.SECTION_HOT,
                dashboard.trending,
                "trending" in failed,
                "trending",
                "trending" in dashboard.more,
            ),
            Shelf(
                "📅",
                t("Upcoming Digital"),
                theme.TEXT_MUTED,
                dashboard.upcoming,
                "upcoming" in failed,
                "upcoming",
                "upcoming" in dashboard.more,
            ),
        ]

    async def _fetch_more(self, shelf: Shelf[Movie], page: int) -> MoreItems[Movie]:
        result = await self._discovery.more_movies(shelf.key, page, listing=self._listing)

        def accept() -> None:
            self._more_in_plex |= result.in_plex
            self._more_in_folders |= result.in_folders

        return MoreItems(result.movies, result.more, accept)

    def _forget_added(self) -> None:
        self._more_in_plex = frozenset()
        self._more_in_folders = frozenset()

    def _from_folders(self, item: Movie) -> bool:
        return item.id in self._in_folders or item.id in self._more_in_folders

    def _left_out(self, item: Movie) -> bool:
        return self._discovery.left_out(item)

    def _identity(self, item: Movie) -> object:
        return item.id

    async def load(self) -> None:
        self.watchlist_shelf.start()  # shown at once: stored data, no TMDB needed
        await super().load()

    def _genres(self, item: Movie) -> frozenset[Genre]:
        return genres_of(item.genre_ids, MOVIE_GENRES)

    def _is_owned(self, item: Movie) -> bool:
        """Had, in Plex or in the folders: the only thing that counts as had."""
        return item.id in self._in_plex or item.id in self._more_in_plex or self._from_folders(item)

    def _hide_owned_offered(self) -> bool:
        """Only with a library: without one nothing counts as had, so there is nothing to
        hide."""
        return self._plex_connected

    def _hide_owned_tip_text(self) -> str:
        """The switch's tip in the library's words (Plex's, or "your library" whenever the
        folders count)."""
        return t(library_words.by_library(self._hide_owned_tip, self._hide_owned_folders_tip))

    def _clear_body(self) -> None:
        for child in self._body.winfo_children():
            if child is not self.watchlist_shelf:
                destroy_tree(child)

    def _card(self, master: Any, item: Movie) -> None:
        MovieCard(
            master,
            item,
            images=self._images,
            details=self._discovery.movie_details,
            actions=self._movie_actions,
            watchlist=self._watchlist,
            scale=self._scale,
            on_open=self._on_open_movie,
            in_plex=self._is_owned(item),
            from_folders=self._from_folders(item),
        )
