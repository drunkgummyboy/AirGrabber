"""▶ Play on a poster card's cover while the pointer is on the card (an accent pill, as the
Download row's filled buttons): the Library grid's cards (app/ui/views/library_view.py) and
Continue watching's (app/ui/continue_watching.py). A click on the pill plays, a click anywhere
else on the cover opens the title (`_over_parts`: other parts drawn on the cover with their own
click). Without `_hover_play` a card has no pill."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from typing import Any

from PIL import ImageTk

from app.i18n import t
from app.ui import theme
from app.ui.play_control import PLAY_TEXT
from app.ui.poster_card import PosterCard, pill_image, rgb, row_font_size, row_height

HOVER_CHECK_MS = 60  # the pointer left the card or one of its parts: still on it by then?
PLAY_AT = 0.42  # ▶ Play's place on the cover, from the card's top
PLAY_PAD_X = 16  # ▶ Play's pill: its room left and right of the text (at the card's scale)
PLAY_TAG = "play"  # ▶ Play's canvas items


class HoverPlayCard(PosterCard):
    """A PosterCard that may show ▶ Play on hover (`_hover_play`)."""

    _on_play: Callable[[], object] | None = None
    play_items: tuple[int, int] | None = None  # ▶ Play's pill and text on the sheet
    _play_photo: ImageTk.PhotoImage | None = None
    _play_hot = False  # the pointer is on the pill
    _play_cursor = ""
    _play_on = False  # shown (its items' state)

    # -- ▶ Play on hover -----------------------------------------------------------------------

    def _hover_play(self, on_play: Callable[[], object]) -> None:
        """"▶ Play" drawn on the cover (an accent pill, as the Download row's filled buttons),
        shown while the pointer is on the card; a click on it plays, not opens."""
        self._on_play = on_play
        canvas = self._sheet
        self._play_font = theme.font(row_font_size(self.scale), bold=True)
        self.play_items = (
            canvas.create_image(0, 0, anchor="center", state="hidden", tags=(PLAY_TAG,)),
            canvas.create_text(
                0, 0, anchor="center", text=t(PLAY_TEXT), state="hidden", tags=(PLAY_TAG,)
            ),
        )
        canvas.tag_bind(PLAY_TAG, "<Button-1>", self._play_pressed)
        canvas.tag_bind(PLAY_TAG, "<Enter>", lambda _event: self._set_play_hot(True))
        canvas.tag_bind(PLAY_TAG, "<Leave>", lambda _event: self._set_play_hot(False))
        self._follow_scale(self._draw_play)  # a new scaling, light ↔ dark
        self._draw_play()
        # The card's own frame: leaving across its border, or the page scrolled under the
        # pointer, reaches it too.
        tk.Misc.bind(self, "<Enter>", lambda _event: self.hover(True), "+")
        tk.Misc.bind(self, "<Leave>", lambda _event: self.after(HOVER_CHECK_MS, self._left), "+")
        canvas.bind("<Enter>", lambda _event: self.hover(True), add="+")

    def _draw_play(self) -> None:
        """The pill at the card's scaling and in the current light / dark colours."""
        if self.play_items is None:
            return
        canvas, scaling, scale = self._sheet, self.scaling, self.scale
        text = t(PLAY_TEXT)
        width = self._play_font.measure(text) + 2 * scale.px(PLAY_PAD_X)
        size = (max(1, round(width * scaling)), max(1, round(row_height(scale) * scaling)))
        fill = rgb(self, theme.ACCENT_HOVER if self._play_hot else theme.ACCENT)
        self._play_photo = ImageTk.PhotoImage(pill_image(size, 1, fill, fill), master=canvas)
        x = round(self._units[0] * scaling) / 2
        y = round(self._units[1] * scaling * PLAY_AT)
        image, label = self.play_items
        canvas.coords(image, x, y)
        canvas.itemconfigure(image, image=self._play_photo)
        canvas.coords(label, x, y)
        canvas.itemconfigure(
            label, font=self._play_font.create_scaled_tuple(scaling),
            fill=theme.pick(theme.ON_ACCENT),
        )

    @property
    def play_shown(self) -> bool:
        """▶ Play is on the cover (the pointer is on the card)."""
        return self._play_on

    def hover(self, inside: bool) -> None:
        """Show or hide "▶ Play" (the pointer came onto the card or left it)."""
        items = self.play_items
        if items is None:
            return
        if not inside:
            self._set_play_hot(False)
        self._play_on = inside
        for item in items:
            self._sheet.itemconfigure(item, state="normal" if inside else "hidden")
        if inside:
            self._sheet.tag_raise(PLAY_TAG)

    def _set_play_hot(self, hot: bool) -> None:
        """The pointer on the pill: the hand and the accent's hover colour."""
        if hot == self._play_hot:
            return
        self._play_hot = hot
        canvas = self._sheet
        if hot:
            self._play_cursor = str(canvas.cget("cursor"))
            canvas.configure(cursor="hand2")
        else:
            canvas.configure(cursor=self._play_cursor)
        self._draw_play()

    def _over_play(self) -> bool:
        items = self.play_items
        if items is None or not self.play_shown:
            return False
        return bool(set(self._sheet.find_withtag("current")) & set(items))

    def _play_pressed(self, _event: Any = None) -> None:
        if self._on_play is not None and self.play_shown:
            self._on_play()

    def _clicked(self, event: Any) -> None:
        """A click on the cover opens the title, except on ▶ Play or another part drawn on it
        (`_over_parts`; each its own tag binding)."""
        if self._over_play() or self._over_parts():
            return
        super()._clicked(event)

    def _over_parts(self) -> bool:
        """The pointer is on another part drawn on the cover that has its own click."""
        return False

    def _left(self) -> None:
        """The pointer left the card or one of its parts: ▶ Play goes once it is off the card."""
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
