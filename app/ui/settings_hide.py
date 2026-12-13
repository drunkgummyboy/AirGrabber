"""Settings → Pages' "Languages to hide" and "Genres to hide" (owner's request, 2026-12-12;
docs/companion/2026-12-12-discover-hide-contract.md): a grid of ticks each, for what the Movies
and Discover lists leave out. The choices are the apps' (app/services/discover_hide.py).

A tick stores only its own change: a stored code or genre id that no tick shows (another
version's) is kept."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import Any

import customtkinter as ctk

from app.models import Settings
from app.services.discover_hide import GenreGroup
from app.ui import theme
from app.ui.dialog_kit import BUTTON_HEIGHT, DETAIL_SIZE
from app.ui.settings_layout import wrap_toggle

# A column's room (logical): five across the widest page, so the first row is the five Indian
# languages; three on the narrowest.
TICK_WIDTH = 170


def columns_for(room: int) -> int:
    return max(2, room // TICK_WIDTH)


def languages_to_store(
    stored: Sequence[str], offered: Sequence[str], ticked: Collection[str]
) -> tuple[str, ...]:
    """The codes to store: what was stored less what is unticked, then what is newly ticked."""
    kept = [code for code in stored if code not in offered or code in ticked]
    return (*kept, *(code for code in offered if code in ticked and code not in kept))


def ticked_genres(current: Settings, groups: Sequence[GenreGroup]) -> set[str]:
    """The choices shown ticked: any of its film or series ids is left out."""
    films = set(current.discover_hide_film_genres)
    shows = set(current.discover_hide_show_genres)
    return {
        group.key
        for group in groups
        if not films.isdisjoint(group.film_ids) or not shows.isdisjoint(group.show_ids)
    }


def genres_to_store(
    current: Settings, groups: Sequence[GenreGroup], ticked: Collection[str]
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(film ids, series ids) to store: a newly ticked choice adds all its ids, an unticked one
    takes them out; a choice left as it was keeps what is stored."""
    films = list(current.discover_hide_film_genres)
    shows = list(current.discover_hide_show_genres)
    was = ticked_genres(current, groups)
    for group in groups:
        if group.key in ticked and group.key not in was:
            films += group.film_ids
            shows += group.show_ids
        elif group.key not in ticked and group.key in was:
            films = [genre for genre in films if genre not in group.film_ids]
            shows = [genre for genre in shows if genre not in group.show_ids]
    return tuple(films), tuple(shows)


class TickGrid(ctk.CTkFrame):
    """The ticks, in rows. A click is one change (`on_change(ticked keys)`, stored at once by
    the window); `show(keys)` shows what is stored (changed elsewhere, or by an Undo)."""

    def __init__(
        self,
        master: Any,
        *,
        choices: Sequence[tuple[str, str]],
        ticked: Collection[str],
        on_change: Callable[[set[str]], object],
        width: int,
    ) -> None:
        """`choices`: (key, name as shown), in order; `width`: the room for a row (logical)."""
        super().__init__(master, fg_color="transparent")
        self._on_change = on_change
        self.variables: dict[str, ctk.BooleanVar] = {}
        self.ticks: dict[str, ctk.CTkCheckBox] = {}
        columns = columns_for(width)
        for column in range(columns):
            self.grid_columnconfigure(column, weight=1, uniform="ticks")
        for index, (key, name) in enumerate(choices):
            variable = ctk.BooleanVar(self, value=key in ticked)
            tick = ctk.CTkCheckBox(
                self,
                text=name,
                variable=variable,
                command=self._clicked,
                width=0,
                height=BUTTON_HEIGHT - 6,
                checkbox_width=22,
                checkbox_height=22,
                corner_radius=6,
                font=theme.font(DETAIL_SIZE),
                text_color=theme.TEXT,
                fg_color=theme.ACCENT,
                hover_color=theme.ACCENT_HOVER,
                border_color=theme.EDGE,
            )
            wrap_toggle(tick, width // columns)
            tick.grid(row=index // columns, column=index % columns, sticky="w", padx=(0, 8))
            self.variables[key] = variable
            self.ticks[key] = tick

    def ticked(self) -> set[str]:
        return {key for key, variable in self.variables.items() if variable.get()}

    def show(self, ticked: Collection[str]) -> None:
        if not self.winfo_exists():
            return
        for key, variable in self.variables.items():
            if variable.get() != (key in ticked):
                variable.set(key in ticked)

    def _clicked(self) -> None:
        self._on_change(self.ticked())
