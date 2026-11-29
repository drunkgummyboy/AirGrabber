"""Settings → Updates & backup → "Move to a server…" (app/services/server_move.py): one row per
folder this PC uses (the folder, and where the server has it), "Posters too", then "Make the
file"; done, where the file is, the next steps and the switch that turns this PC's background
work off (stored through Settings' own commit, `on_client_only`).

A small borderless step dialog like Backup's (app/ui/backup_dialog.py)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog
from typing import Any

import customtkinter as ctk

from app.i18n import N_, t
from app.services.server_move import ServerMoveError, ServerMoveService
from app.services.server_paths import PathPair
from app.ui import theme
from app.ui.backup_dialog import WIDTH, _BackupDialog
from app.ui.dialog_kit import (
    BUTTON_HEIGHT,
    BUTTON_RADIUS,
    DETAIL_SIZE,
    LINE_GAP,
    activate_later,
    place_over,
    secondary_button,
    text_label,
)

_GAP = 16
_SERVER_WIDTH = 200  # the "On the server" entry
_FOLDER_WIDTH = WIDTH - _SERVER_WIDTH - 12
_OPEN_BUTTON_WIDTH = 190

# Shown through t().
HEADING = N_("Move to a server")
INTRO = N_(
    "This makes one file to copy into the server's import folder. The server moves your shows, "
    "watchlists, history and settings in at its first start, and your phones keep working."
)
PAIRS_NOTE = N_(
    "Where does the server find each folder? Fill in its path there, like /media/series. "
    "Leave a folder empty when the server doesn't have it."
)
FOLDER_COLUMN = N_("On this PC")
SERVER_COLUMN = N_("On the server")
SERVER_HINT = N_("/media/…")
LOOKING = N_("Looking at your folders…")
NO_FOLDERS = N_("No folders found. Add the ones the server has.")
ADD_FOLDER = N_("Add a folder…")
POSTERS_CHECK = N_("Posters too (bigger file)")
MAKE_BUTTON = N_("Make the file")
MAKING = N_("Making the file…")
DONE_HEADING = N_("The file is ready")
OPEN_FOLDER = N_("Open the data folder")
NEXT_STEPS = N_("Next:")
STEP_COPY = N_(
    "1. Copy the file into the server's import folder (with Docker: the data folder's import "
    "folder)."
)
STEP_START = N_("2. Start or restart the server.")
STEP_MOVES_IN = N_("3. At its first start the server moves it all in.")
CLIENT_ONLY_SWITCH = N_("Turn this PC's background work off")
CLIENT_ONLY_NOTE = N_(
    "The server then does the automatic downloads and the sorting; this PC keeps the player and "
    "Explorer's extras. Takes effect at the next start; switch it back in Settings → Updates & "
    "backup."
)


class ServerMoveDialog(_BackupDialog):
    """`on_client_only`: store "this PC's background work off" (True) or on (False);
    `client_only`: what is stored now. `open_folder`: Explorer at a file, selected (tests: a
    fake)."""

    def __init__(
        self,
        master: Any,
        *,
        service: ServerMoveService,
        client_only: bool,
        on_client_only: Callable[[bool], object],
        open_folder: Callable[[Path], None] | None = None,
    ) -> None:
        super().__init__(master, t(HEADING))
        self._service = service
        self._on_client_only = on_client_only
        self._open_folder = open_folder if open_folder is not None else _open_explorer
        self.rows: list[tuple[str, ctk.CTkEntry]] = []
        self.posters = ctk.BooleanVar(value=False)
        self.client_only = ctk.BooleanVar(value=client_only)
        self.path: Path | None = None
        self._table: ctk.CTkFrame | None = None
        self._looking: ctk.CTkLabel | None = None
        self._error: ctk.CTkLabel | None = None
        self.make_button: ctk.CTkButton | None = None
        self.show_form()
        place_over(self, master)
        activate_later(self)
        self.run(self.fill(), "server-move-folders")

    # -- the form ------------------------------------------------------------------------------

    def show_form(self) -> None:
        self.step(t(HEADING))
        self.line(t(INTRO), size=DETAIL_SIZE, color=theme.TEXT_MUTED)
        self.line(t(PAIRS_NOTE), size=DETAIL_SIZE, color=theme.TEXT_MUTED)
        table = self._table = ctk.CTkFrame(self.content, fg_color="transparent")
        table.pack(anchor="w", fill="x", pady=(_GAP, 0))
        table.grid_columnconfigure(0, weight=1)
        for column, text in enumerate((t(FOLDER_COLUMN), t(SERVER_COLUMN))):
            text_label(table, text, size=DETAIL_SIZE, bold=True).grid(
                row=0, column=column, sticky="w", padx=(12 if column else 0, 0)
            )
        self._looking = self.line(t(LOOKING), size=DETAIL_SIZE, color=theme.TEXT_MUTED)
        secondary_button(self.content, t(ADD_FOLDER), self.choose_folder, width=160).pack(
            anchor="w", pady=(LINE_GAP, 0)
        )
        ctk.CTkCheckBox(
            self.content,
            text=t(POSTERS_CHECK),
            variable=self.posters,
            width=0,
            height=BUTTON_HEIGHT,
            checkbox_width=22,
            checkbox_height=22,
            corner_radius=6,
            font=theme.font(DETAIL_SIZE),
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            border_color=theme.EDGE,
        ).pack(anchor="w", pady=(_GAP, 0))
        self._error = self.line("", size=DETAIL_SIZE, color=theme.DANGER)
        self._error.pack_forget()
        self.button(t("Cancel"), self.close)
        self.make_button = self.button(t(MAKE_BUTTON), self.make, primary=True)

    async def fill(self) -> None:
        """The folders this PC uses, a row each."""
        folders = await self._service.suggested()
        if not self.winfo_exists() or self._looking is None:
            return
        if folders:
            self._looking.pack_forget()
        else:
            self._looking.configure(text=t(NO_FOLDERS))
        for folder in folders:
            self.add_row(folder)

    def add_row(self, folder: str, server: str = "") -> ctk.CTkEntry:
        """A row: `folder` (this PC's) and its entry for the server's path."""
        table = self._table
        assert table is not None
        row = len(self.rows) + 1
        text_label(
            table, folder, size=DETAIL_SIZE, color=theme.TEXT, wraplength=_FOLDER_WIDTH
        ).grid(row=row, column=0, sticky="w", pady=(LINE_GAP, 0))
        entry = ctk.CTkEntry(
            table,
            width=_SERVER_WIDTH,
            height=BUTTON_HEIGHT,
            corner_radius=BUTTON_RADIUS,
            font=theme.font(DETAIL_SIZE),
            placeholder_text=t(SERVER_HINT),
            fg_color=theme.SURFACE,
            border_color=theme.EDGE,
            text_color=theme.TEXT,
        )
        if server:
            entry.insert(0, server)
        entry.grid(row=row, column=1, sticky="e", padx=(12, 0), pady=(LINE_GAP, 0))
        self.rows.append((folder, entry))
        if self._looking is not None and self._looking.winfo_manager():
            self._looking.pack_forget()
        return entry

    def choose_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title=t(ADD_FOLDER), mustexist=False)
        if chosen and self.winfo_exists():
            self.add_row(str(Path(chosen)))

    def pairs(self) -> list[PathPair]:
        """The rows as typed (the service keeps the usable ones)."""
        return [PathPair(folder, entry.get().strip()) for folder, entry in self.rows]

    def make(self) -> None:
        self.run(self.make_file(), "server-move-make")

    async def make_file(self) -> None:
        self.busy = True
        self.set_buttons("disabled")
        self._show_error(t(MAKING), theme.TEXT_MUTED)
        try:
            path = await self._service.make(self.pairs(), posters=self.posters.get())
        except ServerMoveError as exc:
            if self.winfo_exists():
                self._show_error(str(exc), theme.DANGER)
                self.set_buttons("normal")
            return
        finally:
            self.busy = False
        if self.winfo_exists():
            self.show_done(path)

    def _show_error(self, text: str, color: theme.Color) -> None:
        if self._error is None:
            return
        self._error.configure(text=text, text_color=color)
        self._error.pack(anchor="w", pady=(_GAP, 0))

    # -- done ----------------------------------------------------------------------------------

    def show_done(self, path: Path) -> None:
        self.step(t(DONE_HEADING))
        self.path = path
        self._error = self._looking = self._table = None
        self.make_button = None
        self.line(str(path), size=DETAIL_SIZE, color=theme.TEXT_MUTED)
        self.line(t(NEXT_STEPS), bold=True, gap=_GAP)
        for step in (STEP_COPY, STEP_START, STEP_MOVES_IN):
            # Their own text's height: a CTkLabel is at least 28 high, so a one-line step would
            # stand further from the next than a step that wraps.
            self.line(t(step), size=DETAIL_SIZE).configure(height=1)
        switch = ctk.CTkSwitch(
            self.content,
            text=t(CLIENT_ONLY_SWITCH),
            variable=self.client_only,
            command=self._client_only_changed,
            height=BUTTON_HEIGHT,
            font=theme.font(DETAIL_SIZE),
            progress_color=theme.ACCENT,
            text_color=theme.TEXT,
        )
        switch.pack(anchor="w", pady=(_GAP, 0))
        self.line(t(CLIENT_ONLY_NOTE), size=DETAIL_SIZE, color=theme.TEXT_MUTED, gap=0)
        self.button(t("OK"), self.close, primary=True)
        self.button(t(OPEN_FOLDER), self.open_folder, width=_OPEN_BUTTON_WIDTH)

    def _client_only_changed(self) -> None:
        self._on_client_only(bool(self.client_only.get()))

    def open_folder(self) -> None:
        if self.path is not None:
            self._open_folder(self.path)


def _open_explorer(path: Path) -> None:
    from app.forge.ui.file_browser import open_explorer  # light; not at AirGrabber's start

    open_explorer(path, select=True)
