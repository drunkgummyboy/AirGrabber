"""Fix match in Plex… (a Library film card Plex got wrong: `PlexTitle.needs_fix`, app/services/
plex_film_fixes.py): which film is it? A TMDB search of films, starting from the card's clean name
(and year), the results as rows (title and year); a click asks Plex to match the card to that film
(PlexLibraryService.fix_match). Plex is checked again a little later and the page reloads on its
`library_page` change; until then the dialog closes with a line on the status bar. What fails says
so in the dialog: Plex's own sentence (PlexError's text is plain), TMDB not answering, or Plex
finding no such film. Borderless in AirGrabber's style, like app/ui/reinstall_dialog.py."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import customtkinter as ctk

from app.i18n import N_, t
from app.models import Movie
from app.models.plex import PlexTitle
from app.services.plex import PlexError
from app.services.tmdb import TMDBError
from app.ui import theme
from app.ui.borderless import make_borderless
from app.ui.branding import set_window_icon
from app.ui.dialog_kit import (
    BODY_SIZE,
    CLOSE_CLEARANCE,
    DETAIL_SIZE,
    LINE_GAP,
    NAV_GAP,
    PAD_X,
    PAD_Y,
    activate_later,
    heading_row,
    place_over,
    primary_button,
    secondary_button,
    text_label,
)
from app.ui.tasks import spawn

FIX_TITLE = N_("Fix match in Plex")
FIX_BUTTON = N_("Fix match in Plex…")
FIX_PILL = N_("Fix match")
FIX_TIP = N_("Plex took this file for another film: pick the right one.")
FIX_INTRO = N_("Which film is this? Plex uses the one you pick for its title and poster.")
SEARCH_TEXT = N_("Search")
SEARCHING_TEXT = N_("Searching…")
NOTHING_FOUND = N_("TMDB found no film by that name. Try fewer words.")
SEARCH_FAILED = N_("TMDB didn't answer, so try again in a moment.")
FIXING_TEXT = N_("Asking Plex…")
NOT_MATCHED = N_("Plex couldn't match it to that film. Try another one.")
FIXED_TEXT = N_("Plex is fixing {name}. Its card updates in a moment.")
WIDTH = 480
RESULTS = 8
ROW_WIDTH = 440

Search = Callable[[str], Awaitable[Sequence[Movie]]]
Fix = Callable[[PlexTitle, int], Awaitable[bool]]


def search_words(title: PlexTitle) -> str:
    """Where the search starts: the card's clean name, with its year when it has one."""
    return f"{title.title} {title.year}" if title.year else title.title


def film_line(movie: Movie) -> str:
    return f"{movie.title} ({movie.release_date.year})" if movie.release_date else movie.title


class FixMatchDialog(ctk.CTkToplevel):
    """`on_fixed(text)`: Plex took it (the status bar's line)."""

    def __init__(
        self,
        master: Any,
        title: PlexTitle,
        *,
        search: Search,
        fix: Fix,
        on_fixed: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(master, fg_color=theme.BG)
        self.title(t(FIX_TITLE))
        set_window_icon(self)
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._film = title
        self._search = search
        self._fix = fix
        self._on_fixed = on_fixed
        self._tasks: list[asyncio.Task[Any]] = []
        self.rows: list[ctk.CTkButton] = []
        self.results: list[Movie] = []
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=PAD_X, pady=PAD_Y)
        ctk.CTkFrame(body, width=WIDTH, height=1, fg_color="transparent").pack()
        heading = heading_row(body, t(FIX_TITLE), right_room=CLOSE_CLEARANCE)
        heading.pack(fill="x")
        text_label(body, t(FIX_INTRO), size=BODY_SIZE, color=theme.TEXT_MUTED, wraplength=WIDTH).pack(
            anchor="w", pady=(LINE_GAP, 0)
        )
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=(LINE_GAP + 8, 0))
        self.query = ctk.CTkEntry(row, width=WIDTH - 130, font=theme.font(BODY_SIZE))
        self.query.insert(0, search_words(title))
        self.query.pack(side="left")
        self.query.bind("<Return>", lambda _event: self.start_search())
        self.search_button = secondary_button(row, t(SEARCH_TEXT), self.start_search, width=120)
        self.search_button.pack(side="right")
        self.line = text_label(body, "", size=DETAIL_SIZE, color=theme.TEXT_MUTED, wraplength=WIDTH)
        self.line.pack(anchor="w", pady=(LINE_GAP, 0))
        self._list = ctk.CTkFrame(body, fg_color="transparent")
        self._list.pack(fill="x", pady=(4, 0))
        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(fill="x", pady=(NAV_GAP, 0))
        self.cancel_button = primary_button(buttons, t("Cancel"), self.close, width=130)
        self.cancel_button.pack(side="right")
        self.bind("<Escape>", lambda _event: self.close())
        self.borderless = make_borderless(self, drag_widgets=(self, body, heading, buttons))
        place_over(self, master)
        activate_later(self)
        self.start_search()

    def _say(self, text: str, colour: theme.Color = theme.TEXT_MUTED) -> None:
        self.line.configure(text=text, text_color=colour)

    def start_search(self) -> None:
        words = self.query.get().strip()
        if not words:
            return
        self._say(t(SEARCHING_TEXT))
        self._tasks.append(spawn(self._run_search(words), name="fix-match-search"))

    async def _run_search(self, words: str) -> None:
        try:
            found = list(await self._search(words))[:RESULTS]
        except TMDBError:
            if self.winfo_exists():
                self._say(t(SEARCH_FAILED), theme.DANGER)
            return
        if not self.winfo_exists():
            return
        self._show(found)
        self._say("" if found else t(NOTHING_FOUND))

    def _show(self, found: list[Movie]) -> None:
        for row in self.rows:
            row.destroy()
        self.results = found
        self.rows = []
        for movie in found:
            row = secondary_button(
                self._list, film_line(movie), self._chooser(movie), width=ROW_WIDTH
            )
            row.configure(anchor="w")
            row.pack(anchor="w", pady=(4, 0))
            self.rows.append(row)

    def _chooser(self, movie: Movie) -> Callable[[], None]:
        return lambda: self.choose(movie)

    def choose(self, movie: Movie) -> None:
        for row in self.rows:
            row.configure(state="disabled")
        self._say(t(FIXING_TEXT))
        self._tasks.append(spawn(self._run_fix(movie), name="fix-match"))

    async def _run_fix(self, movie: Movie) -> None:
        try:
            matched = await self._fix(self._film, movie.id)
            problem = None if matched else t(NOT_MATCHED)
        except PlexError as exc:  # its text is plain: no address, no token
            problem = str(exc) or t(NOT_MATCHED)
        except TMDBError:
            problem = t(SEARCH_FAILED)
        if not self.winfo_exists():
            return
        if problem is not None:
            self._say(problem, theme.DANGER)
            for row in self.rows:
                row.configure(state="normal")
            return
        if self._on_fixed is not None:
            self._on_fixed(t(FIXED_TEXT, name=movie.title))
        self.close()

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self.winfo_exists():
            self.destroy()
