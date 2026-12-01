"""Settings → Overview (docs/settings/2026-11-19-settings-redesign.md §5;
mockups/settings-reorganized.html): how AirGrabber is set up at a glance, one card per part, in
two columns, each a dot (green: fine, amber: needs you, grey: off), its page's name and one line;
a click opens that page. Quick setup's box follows them (app/ui/settings_dialog.py).

`overview_cards` makes the cards from what is stored and what the window already knows (pure: no
service is asked): the torrent program's last look (`TorrentAppStatus`), Plex's status (read by
the Plex page too), the folder library's status, and MediaForge's facts (`ForgeFacts`) only while
it runs: the Overview never starts MediaForge (it may not have started when Settings opens), and
until it runs the Folders card counts the lists alone and Sorting's says it is getting ready.
`OverviewCards` draws them; the window draws them again when something they show changes and
each time the page is shown.

Light at import: no Forge module (AirGrabber's start imports the Settings window's modules).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import customtkinter as ctk

from app.i18n import t
# The cards themselves (pure), shared with the desktop app's Overview (app/services/settings_overview.py).
from app.services.settings_overview import (
    SORTING_UNAVAILABLE as SORTING_UNAVAILABLE,
    Card as Card,
    CardState as CardState,
    ForgeFacts as ForgeFacts,
    overview_cards as overview_cards,
)
from app.ui import theme
from app.ui.dialog_kit import DETAIL_SIZE, SMALL_SIZE
from app.ui.settings_layout import TEXT_SIZE, SettingsPage, page_width


# -- drawing --------------------------------------------------------------------------------------

CARD_GAP = 12  # between the cards, both ways
CARD_PAD_X = 14
CARD_PAD_Y = 12
CARD_RADIUS = 12
DOTS: dict[CardState, theme.Color] = {
    "ok": theme.SUCCESS,
    "warn": theme.WARNING,
    "off": theme.TEXT_FAINT,
}


def line_wrap() -> int:
    """Where a card's line wraps: inside its half of the page (the open window's)."""
    return (page_width() - CARD_GAP) // 2 - 2 * (CARD_PAD_X + 1)


class CardView(ctk.CTkFrame):
    """One card: the dot and its page's name, its line under them; a click opens the page."""

    reflow_share = 0.5  # two side by side: each gets half of a wider window (app/ui/reflow.py)

    def __init__(self, master: Any, card: Card, on_open: Callable[[str], None]) -> None:
        self._edge: theme.Color = theme.WARNING if card.state == "warn" else theme.PANEL_EDGE
        super().__init__(
            master,
            fg_color=theme.TAB_BG,
            border_width=1,
            border_color=self._edge,
            corner_radius=CARD_RADIUS,
            cursor="hand2",
        )
        self.card = card
        self._on_open = on_open
        self._hovered = False
        # The dot is a coloured "●" (a text: CTk repaints it on a theme switch, and it needs no
        # image of the screen it is on).
        head = ctk.CTkFrame(self, fg_color="transparent", cursor="hand2")
        head.pack(fill="x", padx=CARD_PAD_X, pady=(CARD_PAD_Y, 0))
        self.dot = ctk.CTkLabel(
            head,
            text="●",
            width=14,
            font=theme.font(SMALL_SIZE),
            text_color=DOTS[card.state],
            cursor="hand2",
        )
        self.dot.pack(side="left", padx=(0, 6))
        self.title = ctk.CTkLabel(
            head,
            text=t(card.page),
            font=theme.font(DETAIL_SIZE, bold=True),
            text_color=theme.TEXT,
            anchor="w",
            cursor="hand2",
        )
        self.title.pack(side="left", fill="x", expand=True)
        self.line = ctk.CTkLabel(
            self,
            text=card.line,
            font=theme.font(TEXT_SIZE),
            text_color=theme.TEXT_MUTED,
            anchor="w",
            justify="left",
            wraplength=line_wrap(),
            cursor="hand2",
        )
        self.line.pack(fill="x", padx=CARD_PAD_X, pady=(2, CARD_PAD_Y))
        for widget in (self, head, self.dot, self.title, self.line):
            widget.bind("<Button-1>", lambda _event: self.click(), add="+")
            widget.bind("<Enter>", lambda _event: self._hover(True), add="+")
            widget.bind("<Leave>", lambda _event: self._hover(False), add="+")

    def click(self) -> None:
        self._on_open(self.card.page)

    def show(self, card: Card) -> None:
        """Show `card` (the same page's, changed) in place: its dot, line and edge."""
        if card == self.card:
            return
        self.card = card
        self._edge = theme.WARNING if card.state == "warn" else theme.PANEL_EDGE
        self.configure(border_color=theme.EDGE if self._hovered else self._edge)
        self.dot.configure(text_color=DOTS[card.state])
        self.line.configure(text=card.line)

    def _hover(self, hovered: bool) -> None:
        self._hovered = hovered
        if self.winfo_exists():
            self.configure(border_color=theme.EDGE if hovered else self._edge)


class OverviewCards:
    """The cards in two columns on the Overview page (`show` draws them again)."""

    def __init__(self, page: SettingsPage, *, on_open: Callable[[str], None]) -> None:
        self._on_open = on_open
        self.frame = ctk.CTkFrame(page.frame, fg_color="transparent")
        self.frame.grid_columnconfigure((0, 1), weight=1, uniform="cards")
        page.add(self.frame)
        self.cards: list[Card] = []
        self.views: dict[str, CardView] = {}

    def show(self, cards: Sequence[Card]) -> None:
        """Draw `cards`: nothing changes when they are the same; for the same pages only the
        cards that changed are drawn again, in place (a whole redraw of the ten took 60-160 ms
        on the Tk thread, each status or settings change)."""
        cards = list(cards)
        if cards == self.cards or not self.frame.winfo_exists():
            return
        same_pages = [card.page for card in cards] == [card.page for card in self.cards]
        self.cards = cards
        if same_pages and len(self.views) == len(cards):
            for card in cards:
                self.views[card.page].show(card)
            return
        for view in self.views.values():
            view.destroy()
        self.views = {}
        for index, card in enumerate(cards):
            view = CardView(self.frame, card, self._on_open)
            row, column = divmod(index, 2)
            view.grid(
                row=row,
                column=column,
                sticky="nsew",
                padx=(0, CARD_GAP // 2) if column == 0 else (CARD_GAP // 2, 0),
                pady=(0 if row == 0 else CARD_GAP, 0),
            )
            self.views[card.page] = view

    def card(self, page: str) -> Card | None:
        """The card that opens `page` (tests)."""
        return next((card for card in self.cards if card.page == page), None)
