"""The filter bar above the Discover and Movies shelves: genre chips and "Hide what I already have".

TMDB tags every title in its lists with genre ids, and films and shows use different ids for
the same kind of story. `MOVIE_GENRES` and `TV_GENRES` map both onto one short list of plain
names (`Genre`); ids outside it (Thriller, Mystery, Reality, News...) get no chip. The bar only
offers the genres that at least one title on the page has (`chip_genres`).

Discover also offers a menu of the services its shows air on (`show_services`), once it knows them.

Picking a chip or flipping the switch only filters what the page already loaded: nothing is
fetched again. The page remembers its chip for the session and its switch in Settings. The
page names its switch (Discover: "Hide shows I follow") and may offer none (Movies without
Plex: nothing counts as had, so there is nothing to hide; `offer_hide`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import customtkinter as ctk

from app.i18n import t
from app.services.shelf_filter import (  # the rules, shared with the phone connection
    ALL_SERVICES as ALL_SERVICES,
    ALL_TEXT as ALL_TEXT,
    HIDE_FOLLOWED_TEXT as HIDE_FOLLOWED_TEXT,
    HIDE_OWNED_TEXT as HIDE_OWNED_TEXT,
    MOVIE_GENRES as MOVIE_GENRES,
    TV_GENRES as TV_GENRES,
    Genre as Genre,
    chip_genres as chip_genres,
    empty_text as empty_text,
    genre_name as genre_name,
    genres_of as genres_of,
    service_empty_text as service_empty_text,
)
from app.ui import theme
from app.ui.tooltip import Tooltip, add_tooltip


CHIP_HEIGHT = 28
CHIP_FONT_SIZE = 13
CHIP_PAD = 12  # inside a chip, left and right of its text
CHIP_GAP = 6  # between two chips
SWITCH_GAP = 16  # between the chips and the switch when they share a line
SWITCH_SIZE = (36, 18)  # the switch's track


def chip_color(selected: bool) -> tuple[theme.Color, theme.Color]:
    """A chip's fill and hover colours: the accent when selected (as the show window's season
    chips)."""
    if selected:
        return theme.ACCENT, theme.ACCENT_HOVER
    return theme.CHIP, theme.CHIP_HOVER


class FilterBar(ctk.CTkFrame):
    """"All" and the page's genre chips on the left, the page's hide switch ("Hide what I
    already have", `hide_text`) on the right (under the chips when the line is too narrow for
    both), while the page offers one (`offer_hide`; made only then).

    A click on a chip selects it at once and calls `on_genre` (None = All); the switch calls
    `on_hide_owned`. The page hands the bar its chips with `show_genres`.
    """

    def __init__(
        self,
        master: Any,
        *,
        hide_owned: bool,
        hide_tip: str,
        on_genre: Callable[[Genre | None], None],
        on_hide_owned: Callable[[bool], None],
        hide_text: str = HIDE_OWNED_TEXT,
        offered: bool = True,
        on_service: Callable[[str | None], None] = lambda service: None,
    ) -> None:
        """`hide_text`: the switch's text in English (shown through t()). `on_service`: a pick in
        the services menu (`show_services`; None = all of them)."""
        super().__init__(master, fg_color="transparent")
        self._on_service = on_service
        self.service_menu: ctk.CTkOptionMenu | None = None
        self._on_genre = on_genre
        self._on_hide_owned = on_hide_owned
        self._hide_text = hide_text
        self._hide_tip = hide_tip
        self._genres: tuple[Genre, ...] | None = None
        self._selected: Genre | None = None
        self._chips: dict[Genre | None, ctk.CTkButton] = {}
        self._chip_font = theme.font(CHIP_FONT_SIZE)
        self._wrapped: bool | None = None  # the switch is on a line of its own

        self.grid_columnconfigure(2, weight=1)
        self._chip_row = ctk.CTkFrame(self, fg_color="transparent")
        self._chip_row.grid(row=0, column=0, sticky="w")
        self._hide_var = ctk.BooleanVar(value=hide_owned)
        self.switch: ctk.CTkSwitch | None = None
        self._switch_tip: Tooltip | None = None
        self.offer_hide(offered)
        self.bind("<Configure>", self._on_resize, add="+")

    def offer_hide(self, offered: bool) -> None:
        """Make the hide switch (placed beside or under the chips), or take it away."""
        if offered and self.switch is None:
            switch_w, switch_h = SWITCH_SIZE
            self.switch = ctk.CTkSwitch(
                self,
                text=t(self._hide_text),
                variable=self._hide_var,
                font=theme.font(CHIP_FONT_SIZE),
                text_color=theme.TEXT_MUTED,
                switch_width=switch_w,
                switch_height=switch_h,
                progress_color=theme.ACCENT,
                command=self._hide_toggled,
            )
            self._switch_tip = add_tooltip(self.switch, self._hide_tip)
            self._wrapped = None
            self._place_switch(wrapped=False)
            self._fit()
        elif not offered and self.switch is not None:
            self.switch.destroy()
            self.switch = None
            self._switch_tip = None
            self._wrapped = None

    def set_hide_tip(self, text: str) -> None:
        """The hide switch's tip from now on (a page whose words follow the library's source)."""
        self._hide_tip = text
        if self._switch_tip is not None:
            self._switch_tip.set_text(text)

    @property
    def genres(self) -> tuple[Genre, ...]:
        """The genre chips on show (after "All")."""
        return self._genres or ()

    @property
    def selected(self) -> Genre | None:
        return self._selected

    @property
    def hide_owned(self) -> bool:
        return bool(self._hide_var.get())

    def show_genres(self, genres: Sequence[Genre], selected: Genre | None) -> None:
        """Offer "All" + `genres`, with `selected` (None = All) highlighted."""
        genres = tuple(genres)
        if genres != self._genres:
            for chip in self._chips.values():
                chip.destroy()
            self._chips = {None: self._chip(t(ALL_TEXT), None)}
            for genre in genres:
                self._chips[genre] = self._chip(genre_name(genre), genre)
            self._genres = genres
        self._selected = selected
        self._paint()
        self._fit()

    def show_services(self, services: Sequence[str], selected: str | None) -> None:
        """A menu beside the chips with "All services" + `services`, on `selected` (None = all).
        Not there with fewer than two to choose from, unless one is selected."""
        if len(services) < 2 and selected is None:
            if self.service_menu is not None:
                self.service_menu.destroy()
                self.service_menu = None
            self._fit()
            return
        if self.service_menu is None:
            self.service_menu = ctk.CTkOptionMenu(
                self,
                height=CHIP_HEIGHT,
                corner_radius=CHIP_HEIGHT // 2,
                font=self._chip_font,
                dropdown_font=self._chip_font,
                command=self._service_picked,
            )
            self.service_menu.grid(row=0, column=1, sticky="w", padx=(CHIP_GAP, 0))
        shown = [*services]
        if selected is not None and selected not in shown:
            shown.append(selected)
        self.service_menu.configure(values=[t(ALL_SERVICES), *shown])
        self.service_menu.set(selected or t(ALL_SERVICES))
        fill, hover = chip_color(selected is not None)
        self.service_menu.configure(
            fg_color=fill,
            button_color=fill,
            button_hover_color=hover,
            text_color=theme.ON_ACCENT if selected else theme.BUTTON_TEXT,
        )
        self._fit()

    def _service_picked(self, value: str) -> None:
        self._on_service(None if value == t(ALL_SERVICES) else value)

    def _chip(self, text: str, genre: Genre | None) -> ctk.CTkButton:
        button = ctk.CTkButton(
            self._chip_row,
            text=text,
            width=round(self._chip_font.measure(text)) + 2 * CHIP_PAD,
            height=CHIP_HEIGHT,
            corner_radius=CHIP_HEIGHT // 2,
            font=self._chip_font,
            command=lambda: self._pick(genre),
        )
        button.pack(side="left", padx=(0, CHIP_GAP))
        return button

    def _paint(self) -> None:
        for genre, chip in self._chips.items():
            selected = genre == self._selected
            fill, hover = chip_color(selected)
            text = theme.ON_ACCENT if selected else theme.BUTTON_TEXT
            chip.configure(fg_color=fill, hover_color=hover, text_color=text)

    def _pick(self, genre: Genre | None) -> None:
        if genre == self._selected:
            return
        self._selected = genre
        self._paint()
        self._on_genre(genre)

    def _hide_toggled(self) -> None:
        self._on_hide_owned(self.hide_owned)

    # -- layout --------------------------------------------------------------------------------

    def _on_resize(self, event: Any) -> None:
        if event.width > 1:
            self._fit(event.width)

    def _fit(self, width: int | None = None) -> None:
        """The switch beside the chips when both fit on one line, else under them."""
        if width is None:
            width = self.winfo_width()
        if width <= 1 or self.switch is None:
            return
        scaling = ctk.ScalingTracker.get_widget_scaling(self)
        menu = self.service_menu.winfo_reqwidth() if self.service_menu is not None else 0
        needed = (
            self._chip_row.winfo_reqwidth()
            + menu
            + self.switch.winfo_reqwidth()
            + round(SWITCH_GAP * scaling)
        )
        self._place_switch(wrapped=needed > width)

    def _place_switch(self, *, wrapped: bool) -> None:
        if wrapped == self._wrapped or self.switch is None:
            return
        self._wrapped = wrapped
        if wrapped:
            self.switch.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        else:
            self.switch.grid(row=0, column=2, sticky="e", padx=(SWITCH_GAP, 0))
