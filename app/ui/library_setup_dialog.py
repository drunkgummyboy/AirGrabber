"""Set up my library… (app/services/library_setup.py): one place, three folders, everything set.

First the place: a suggestion (a "Media" folder on the drive with the most free space), its free
space, "Choose…" (any folder, a NAS share too; a drive's root gets the "Media" folder in it) and
what will be made there. "Set up" runs every step; then each step's line, ✓ or why not, and
"Open the folder". While qBittorrent runs its line asks to close it and the step is tried again
every few seconds (for a while). Borderless in AirGrabber's style, like app/ui/reinstall_dialog.py;
Escape, the ✕ and Cancel / Close close it (a setup under way finishes on its own)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog
from typing import Any

import customtkinter as ctk

from app.i18n import N_, t
from app.services.downloads_words import size_text
from app.services.library_setup import (
    MEDIA_NAME,
    LibraryPlan,
    LibrarySetup,
    StepResult,
    StepState,
    plan_for,
)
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

TITLE_TEXT = N_("Set up my library")
BUTTON_TEXT = N_("Set up my library…")
INTRO_TEXT = N_(
    "AirGrabber makes three folders in one place and sets everything up to use them: downloads "
    "arrive in Downloads, and MediaForge sorts them into Series and Movies. Folders that are "
    "there already are used as they are."
)
WHERE_TEXT = N_("Where")
FREE_TEXT = N_("{size} free")
NO_PLACE_TEXT = N_("Choose a place for your library.")
MADE_TEXT = N_("What will be there:")
SET_UP_TEXT = N_("Set up")
WORKING_TEXT = N_("Setting up your library…")
OPEN_TEXT = N_("Open the folder")
WIDTH = 520  # the text's width (CTk units)
BUTTON_WIDTH = 130
RETRY_SECONDS = 3.0  # while qBittorrent runs, its step is tried again this often
RETRY_FOR_SECONDS = 20 * 60

MARKS: dict[StepState, tuple[str, theme.Color]] = {
    StepState.DONE: ("✓", theme.SUCCESS),
    StepState.WAITING: ("…", theme.WARNING),
    StepState.FAILED: ("⚠", theme.DANGER),
    StepState.NOTE: ("→", theme.TEXT),
}


def base_for(chosen: str) -> Path:
    """The library's place for a folder chosen in the picker: the folder itself, or on a drive's
    root (D:\\) a "Media" folder in it."""
    path = Path(chosen)
    return path / t(MEDIA_NAME) if path == Path(path.anchor) else path


def made_lines(plan: LibraryPlan) -> list[str]:
    return [f"📁 {folder}" for folder in (plan.downloads, plan.series, plan.movies)]


def _ask_folder(owner: Any) -> str:
    # Windows' own modal folder picker: the event loop pauses until it closes.
    return filedialog.askdirectory(parent=owner, mustexist=True) or ""


def _open_explorer(path: Path) -> None:
    from app.forge.ui.file_browser import open_explorer  # light; not at AirGrabber's start

    open_explorer(Path(os.path.realpath(path)), select=False)


class LibrarySetupDialog(ctk.CTkToplevel):
    """`on_done()` once a setup ran (the window reloads what it shows)."""

    def __init__(
        self,
        master: Any,
        setup: LibrarySetup,
        *,
        on_done: Callable[[], None] | None = None,
        ask_folder: Callable[[Any], str] = _ask_folder,
        open_folder: Callable[[Path], None] = _open_explorer,
    ) -> None:
        super().__init__(master, fg_color=theme.BG)
        self.title(t(TITLE_TEXT))
        set_window_icon(self)
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._setup = setup
        self._on_done = on_done
        self._ask_folder = ask_folder
        self._open_folder = open_folder
        self.base: Path | None = None
        self.results: list[StepResult] = []
        self._tasks: list[asyncio.Task[Any]] = []
        body = self._body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=PAD_X, pady=PAD_Y)
        ctk.CTkFrame(body, width=WIDTH, height=1, fg_color="transparent").pack()
        heading = heading_row(body, t(TITLE_TEXT), right_room=CLOSE_CLEARANCE)
        heading.pack(fill="x")
        self._content = ctk.CTkFrame(body, fg_color="transparent")
        self._content.pack(fill="x")
        self._buttons = ctk.CTkFrame(body, fg_color="transparent")
        self._buttons.pack(fill="x", pady=(NAV_GAP, 0))
        self._build_choice()
        self.bind("<Escape>", lambda _event: self.close())
        self.borderless = make_borderless(self, drag_widgets=(self, body, heading, self._buttons))
        place_over(self, master)
        activate_later(self)
        self._tasks.append(spawn(self._suggest(), name="library-suggest"))

    # -- the place -------------------------------------------------------------------------------

    def _build_choice(self) -> None:
        content = self._content
        text_label(content, t(INTRO_TEXT), size=BODY_SIZE, color=theme.TEXT_MUTED, wraplength=WIDTH).pack(
            anchor="w", pady=(LINE_GAP + 4, 0)
        )
        text_label(content, t(WHERE_TEXT), size=BODY_SIZE, color=theme.TEXT, bold=True).pack(
            anchor="w", pady=(LINE_GAP + 12, 0)
        )
        row = ctk.CTkFrame(content, fg_color="transparent")
        row.pack(fill="x", pady=(4, 0))
        self.place_label = text_label(
            row, t(NO_PLACE_TEXT), size=BODY_SIZE, color=theme.TEXT, wraplength=WIDTH - BUTTON_WIDTH - 16
        )
        self.place_label.pack(side="left", anchor="w")
        self.choose_button = secondary_button(row, t("Choose…"), self.choose, width=BUTTON_WIDTH)
        self.choose_button.pack(side="right")
        self.free_label = text_label(content, "", size=DETAIL_SIZE, color=theme.TEXT_MUTED)
        self.free_label.pack(anchor="w", pady=(2, 0))
        text_label(content, t(MADE_TEXT), size=BODY_SIZE, color=theme.TEXT, bold=True).pack(
            anchor="w", pady=(LINE_GAP + 12, 0)
        )
        self.made_label = text_label(
            content, "", size=DETAIL_SIZE, color=theme.TEXT_MUTED, wraplength=WIDTH
        )
        self.made_label.pack(anchor="w", pady=(2, 0))
        self.set_up_button = primary_button(
            self._buttons, t(SET_UP_TEXT), self.start, width=BUTTON_WIDTH
        )
        self.set_up_button.pack(side="right", padx=(12, 0))
        self.set_up_button.configure(state="disabled")
        self.cancel_button = secondary_button(self._buttons, t("Cancel"), self.close, width=BUTTON_WIDTH)
        self.cancel_button.pack(side="right")

    async def _suggest(self) -> None:
        suggestion = await self._setup.suggestion()
        if suggestion is None or not self.winfo_exists() or self.base is not None:
            return
        self._show_place(suggestion.base, suggestion.free)

    def choose(self) -> None:
        chosen = self._ask_folder(self)
        if not chosen or not self.winfo_exists():
            return
        base = base_for(chosen)
        self._show_place(base, None)
        self._tasks.append(spawn(self._show_free(base), name="library-free"))

    async def _show_free(self, base: Path) -> None:
        free = await self._setup.free_space(base)
        if self.winfo_exists() and self.base == base:
            self._show_free_text(free)

    def _show_place(self, base: Path, free: int | None) -> None:
        self.base = base
        self.place_label.configure(text=str(base))
        self._show_free_text(free)
        self.made_label.configure(text="\n".join(made_lines(plan_for(base))))
        self.set_up_button.configure(state="normal")

    def _show_free_text(self, free: int | None) -> None:
        self.free_label.configure(text=t(FREE_TEXT, size=size_text(free)) if free is not None else "")

    # -- setting up ------------------------------------------------------------------------------

    def start(self) -> None:
        if self.base is None:
            return
        self.set_up_button.configure(state="disabled")
        self.choose_button.configure(state="disabled")
        self.place_label.configure(text=t(WORKING_TEXT))
        # Not cancelled with the dialog: a setup halfway is finished on its own.
        spawn(self._run(self.base), name="library-setup")

    async def _run(self, base: Path) -> None:
        results = await self._setup.run(base)
        if self._on_done is not None:
            self._on_done()
        if not self.winfo_exists():
            return
        self.results = results
        self._show_results(base)
        waiting = [index for index, result in enumerate(results) if result.state is StepState.WAITING]
        if waiting:
            self._tasks.append(spawn(self._retry(base, waiting[0]), name="library-retry"))

    def _show_results(self, base: Path) -> None:
        for child in (*self._content.winfo_children(), *self._buttons.winfo_children()):
            child.destroy()
        self.step_labels: list[ctk.CTkLabel] = []
        for result in self.results:
            label = text_label(self._content, "", size=BODY_SIZE, wraplength=WIDTH)
            label.pack(anchor="w", pady=(LINE_GAP + 4, 0))
            self.step_labels.append(label)
            self._show_step(label, result)
        self.close_button = primary_button(self._buttons, t("Close"), self.close, width=BUTTON_WIDTH)
        self.close_button.pack(side="right", padx=(12, 0))
        self.open_button = secondary_button(
            self._buttons, t(OPEN_TEXT), lambda: self._open_folder(base), width=160
        )
        self.open_button.pack(side="right")

    @staticmethod
    def _show_step(label: ctk.CTkLabel, result: StepResult) -> None:
        mark, color = MARKS[result.state]
        label.configure(text=f"{mark}  {result.text}", text_color=color)

    async def _retry(self, base: Path, index: int) -> None:
        """qBittorrent ran: its step again every few seconds until it is closed (for a while)."""
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + RETRY_FOR_SECONDS
        while loop.time() < give_up_at:
            await asyncio.sleep(RETRY_SECONDS)
            result = await self._setup.program_step(plan_for(base))
            if not self.winfo_exists():
                return
            self.results[index] = result
            self._show_step(self.step_labels[index], result)
            if result.state is not StepState.WAITING:
                return

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self.winfo_exists():
            self.destroy()
