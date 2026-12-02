"""The Library page's "Continue watching" row (app/ui/views/library_view.py, at the top of the
page's scrolling body, above the tabs: it scrolls with the rest): what Plex says to go on with
(PlexLibraryService.continue_watching), at most CONTINUE_SIZE cards in Plex's order, side by side
in a strip that scrolls sideways (its scrollbar only while they don't fit; Shift + the wheel
scrolls it too).

A card is the page's poster card at the smallest card size (ROW_SIZE, so the row leaves the
grid room): the show's or film's poster (PlexService.poster through the page's ImageCache, at
physical pixels like every PosterCard), its title, an episode's "S02E03 · Title" or a film's
year, and the episode picker's thin progress line (`watched_share`: begun and below 90 %). As
the Library grid's cards (the owner, 2026-12-01): a click opens the show's window or the film's
info window (`on_open`); on hover "▶ Play" shows on the cover (app/ui/hover_play.py) and only it
plays, where Plex left it, without the Resume prompt (`on_play`: play_control's `Play.resume`);
and a round "⋯" in the cover's top-right corner, like a right-click anywhere on the card, opens
"Mark as watched" (`on_watched`) and "Remove from Continue watching" (`on_remove`). The row hides
itself when it has nothing to show (`show([])`).
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable, Sequence
from typing import Any

import customtkinter as ctk
from PIL import ImageTk

from app.i18n import N_, t
from app.models import CardSize
from app.models.plex import PlexContinue
from app.services import ImageCache
from app.services.plex import CONTINUE_SIZE, poster_url
from app.services.plex_library import continue_line
from app.ui import theme
from app.ui.card_scale import CardScale
from app.ui.hover_play import HoverPlayCard
from app.ui.missing_control import MenuItem, popup_menu
from app.ui.play_control import PROGRESS_HEIGHT, watched_share
from app.ui.poster_card import (
    BADGE_HEIGHT,
    BADGE_INSET,
    card_size,
    pill_image,
    rgb,
    row_height,
)
from app.ui.scrollable import ScrollableFrame

TITLE = N_("Continue watching")
WATCHED_TEXT = N_("Mark as watched")
REMOVE_TEXT = N_("Remove from Continue watching")
MORE_GLYPH = "⋯"
MORE_TAG = "more"  # the ⋯'s canvas items
MORE_FONT_SIZE = 18  # the ⋯ (at XL; the row's cards are XS): big enough to read as dots
MORE_FONT_MIN = 14
MORE_SIDE_MIN = 26  # its circle at least this wide (CTk units)
ROW_SIZE = CardSize.XS  # the row's cards: the smallest, so the grid below keeps its room
CARD_GAP = 8  # between two cards
STRIP_SLACK = 4  # the strip's height beyond a card's

ItemAction = Callable[[PlexContinue], object]


class ContinueCard(HoverPlayCard):
    """One thing to go on with (see the module docstring); `progress` is its progress line
    (None when Plex has no place in it)."""

    def __init__(
        self,
        master: Any,
        item: PlexContinue,
        *,
        posters: ImageCache,
        scale: CardScale,
        on_play: ItemAction,
        on_open: ItemAction | None = None,
        on_watched: ItemAction | None = None,
        on_remove: ItemAction | None = None,
    ) -> None:
        """`on_open`: a click on the card (None: the click plays, as before 3.33.0).
        `on_watched` / `on_remove`: the ⋯ menu's two entries (neither: no ⋯, no menu)."""
        url = poster_url(item.title)
        super().__init__(
            master,
            title=item.title.title,
            meta=continue_line(item),
            poster=lambda _width: url,
            images=posters,
            # No action row: the progress line's room instead, so every card's text lines up.
            extra_height=PROGRESS_HEIGHT - row_height(scale),
            scale=scale,
            meta_row=True,
        )
        self.item = item
        self._on_watched = on_watched
        self._on_remove = on_remove
        self.more_items: tuple[int, int] | None = None  # the ⋯'s circle and text
        self._more_photo: ImageTk.PhotoImage | None = None
        self._more_on = False  # the ⋯ is shown (the pointer is on the card)
        if on_open is not None:
            self._set_open(lambda: on_open(item))
            self._hover_play(lambda: on_play(item))
        else:
            self._set_open(lambda: on_play(item))
        if self.menu_items():
            self._more_button()
            for widget in (self, self._sheet):
                tk.Misc.bind(widget, "<Button-3>", self._right_clicked, "+")
        self.progress: ctk.CTkProgressBar | None = None
        share = watched_share(item.video)
        if share is not None:  # the episode picker's line
            bar = ctk.CTkProgressBar(
                self,
                height=PROGRESS_HEIGHT,
                corner_radius=1,
                border_width=0,
                fg_color=theme.PLACEHOLDER,
                progress_color=theme.ACCENT,
            )
            bar.set(share)
            self._pack_action(bar)
            self.progress = bar

    # -- the ⋯ menu ------------------------------------------------------------------------------

    def menu_items(self) -> list[MenuItem]:
        """"Mark as watched" and "Remove from Continue watching" (those it was given)."""
        items: list[MenuItem] = []
        for text, action in ((WATCHED_TEXT, self._on_watched), (REMOVE_TEXT, self._on_remove)):
            if action is not None:
                items.append((t(text), self._entry(action)))
        return items

    def _entry(self, action: ItemAction) -> Callable[[], None]:
        def chosen() -> None:
            action(self.item)

        return chosen

    def _more_button(self) -> None:
        """The round ⋯ in the cover's top-right corner (as the Library cards' follow mark),
        shown while the pointer is on the card."""
        canvas = self._sheet
        self._more_font = theme.font(self.scale.font(MORE_FONT_SIZE, MORE_FONT_MIN))  # bold draws dashes
        self.more_items = (
            canvas.create_image(0, 0, anchor="nw", state="hidden", tags=(MORE_TAG,)),
            canvas.create_text(0, 0, anchor="center", text=MORE_GLYPH, state="hidden", tags=(MORE_TAG,)),
        )
        canvas.tag_bind(MORE_TAG, "<Button-1>", self._more_pressed)
        canvas.tag_bind(MORE_TAG, "<Enter>", lambda _event: canvas.configure(cursor="hand2"))
        canvas.tag_bind(MORE_TAG, "<Leave>", lambda _event: canvas.configure(cursor=""))
        self._follow_scale(self._draw_more)  # a new scaling, light ↔ dark
        self._draw_more()
        if self.play_items is None:  # no ▶ Play to bring hovering: the card's own
            tk.Misc.bind(self, "<Enter>", lambda _event: self.hover(True), "+")
            tk.Misc.bind(self, "<Leave>", lambda _event: self.after(60, self._left), "+")
            canvas.bind("<Enter>", lambda _event: self.hover(True), add="+")

    def _draw_more(self) -> None:
        items = self.more_items
        if items is None:
            return
        canvas, scaling, scale = self._sheet, self.scaling, self.scale
        units = max(MORE_SIDE_MIN, scale.text_height(BADGE_HEIGHT, int(self._more_font.cget("size"))))
        side = max(1, round(units * scaling))
        inset = round(scale.px(BADGE_INSET) * scaling)
        x = round(self._units[0] * scaling) - inset - side
        circle = pill_image(
            (side, side), max(1, round(scaling)), rgb(self, theme.BG), rgb(self, theme.CHIP_HOVER)
        )
        self._more_photo = ImageTk.PhotoImage(circle, master=canvas)
        image, label = items
        canvas.coords(image, x, inset)
        canvas.itemconfigure(image, image=self._more_photo)
        canvas.coords(label, x + side / 2, inset + side / 2)
        canvas.itemconfigure(
            label, fill=theme.pick(theme.TEXT), font=self._more_font.create_scaled_tuple(scaling)
        )

    @property
    def more_shown(self) -> bool:
        return self.more_items is not None and self._more_on

    def hover(self, inside: bool) -> None:
        super().hover(inside)
        items = self.more_items
        if items is None:
            return
        self._more_on = inside
        for part in items:
            self._sheet.itemconfigure(part, state="normal" if inside else "hidden")
        if inside:
            self._sheet.tag_raise(MORE_TAG)

    def _left(self) -> None:
        """The pointer left a part: ▶ Play and ⋯ go once it is off the card."""
        if self.play_items is not None:
            super()._left()
            return
        try:
            if not self.winfo_exists():
                return
            x, y = self.winfo_pointerxy()
            left, top = self.winfo_rootx(), self.winfo_rooty()
            inside = left <= x < left + self.winfo_width() and top <= y < top + self.winfo_height()
        except tk.TclError:
            return
        if not inside:
            self.hover(False)

    def _over_parts(self) -> bool:
        items = self.more_items
        if items is None or not self.more_shown:
            return False
        return bool(set(self._sheet.find_withtag("current")) & set(items))

    def _more_pressed(self, _event: Any = None) -> None:
        """The ⋯: the menu under it."""
        items = self.more_items
        if items is None:
            return
        try:
            box = self._sheet.bbox(items[0])
        except tk.TclError:
            return
        under = None
        if box:
            x0, y0, x1, y1 = box
            under = (
                self._sheet.winfo_rootx() + x0, self._sheet.winfo_rooty() + y0, x1 - x0, y1 - y0
            )
        popup_menu(self, self.menu_items(), under=under)

    def _right_clicked(self, event: Any) -> None:
        popup_menu(self, self.menu_items(), point=(event.x_root, event.y_root))


class ContinueRow(ctk.CTkFrame):
    """The heading and the strip of cards (see the module docstring). Placed by its page;
    `show` fills it, and hides it (grid_remove) when there is nothing."""

    def __init__(
        self,
        master: Any,
        *,
        posters: ImageCache,
        on_play: ItemAction,
        on_open: ItemAction | None = None,
        on_watched: ItemAction | None = None,
        on_remove: ItemAction | None = None,
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._posters = posters
        self._on_play = on_play
        self._on_open = on_open
        self._on_watched = on_watched
        self._on_remove = on_remove
        self._scale = CardScale.of(ROW_SIZE)
        self._inset = 0  # its left and right edge from the page's: the grid's cards' (`set_inset`)
        self._items: tuple[PlexContinue, ...] = ()
        self.cards: list[ContinueCard] = []
        self.grid_columnconfigure(0, weight=1)
        self.heading = ctk.CTkLabel(
            self, text=t(TITLE), font=theme.font(14, bold=True), text_color=theme.TEXT, anchor="w"
        )
        self.heading.grid(row=0, column=0, sticky="w", padx=3, pady=(0, 4))
        self._strip = ScrollableFrame(
            self,
            orientation="horizontal",
            height=card_size(self._scale)[1] + STRIP_SLACK,
            corner_radius=0,
            fg_color="transparent",
            scrollbar_button_color=theme.SURFACE,
            scrollbar_button_hover_color=theme.EDGE,
        )
        self._strip.grid(row=1, column=0, sticky="ew")
        self._strip.bind("<Configure>", lambda _event: self._fit_scrollbar(), add="+")
        self._strip._parent_canvas.bind(
            "<Configure>", lambda _event: self._fit_scrollbar(), add="+"
        )
        self._strip._scrollbar.grid_remove()

    @property
    def shown(self) -> bool:
        """The row is on its page (it has cards)."""
        return bool(self.winfo_manager())

    @property
    def inset(self) -> int:
        return self._inset

    def set_inset(self, units: float) -> None:
        """Its left and right edges `units` in from the page's (CTk units): where the Library
        grid's first card starts (FlexGrid.on_inset), so the row and its title line up with the
        cards below (the owner, 2026-12-01). Hidden, it is kept for the next `show`."""
        inset = max(0, round(units))
        if inset == self._inset:
            return
        self._inset = inset
        if self.winfo_manager():
            self.grid(padx=(inset, inset))  # CTk's grid scales it; grid_configure doesn't

    def show(self, items: Sequence[PlexContinue]) -> None:
        """Cards for `items` (the first CONTINUE_SIZE, in their order), made anew only when
        they changed; none hides the row."""
        items = tuple(items[:CONTINUE_SIZE])
        if not items:
            self._clear()
            self.grid_remove()
            return
        if items != self._items or not self.cards:
            self._clear()
            self._items = items
            for column, item in enumerate(items):
                card = ContinueCard(
                    self._strip, item, posters=self._posters, scale=self._scale,
                    on_play=self._on_play, on_open=self._on_open,
                    on_watched=self._on_watched, on_remove=self._on_remove,
                )
                card.grid(row=0, column=column, padx=(0 if column == 0 else CARD_GAP, 0))
                self.cards.append(card)
        self.grid(padx=(self._inset, self._inset))
        self.after_idle(self._fit_scrollbar)

    def _clear(self) -> None:
        for card in self.cards:
            card.destroy()
        self.cards = []
        self._items = ()

    def _fit_scrollbar(self) -> None:
        """The strip's scrollbar only while its cards don't fit (as the release panel's rows)."""
        try:
            strip = self._strip
            width = strip._parent_canvas.winfo_width()
            overflow = width > 1 and strip.winfo_reqwidth() > width
            bar = strip._scrollbar
            if overflow and not bar.winfo_manager():
                bar.grid()
            elif not overflow and bar.winfo_manager():
                bar.grid_remove()
        except tk.TclError:
            pass  # going
