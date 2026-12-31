"""Settings → Quality & sources, in the Sites box: the Prowlarr panel. A status line (connected / not running / not
installed …), "Install Prowlarr" when it is missing, "Use Prowlarr", "Open Prowlarr", and a link
that shows the fields for a Prowlarr on another computer (rows from `remote_row`, filled by the
Settings dialog)."""

from __future__ import annotations

import asyncio
import tkinter as tk
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import customtkinter as ctk

from app.i18n import N_, t
from app.models import ProwlarrState, ProwlarrStatus
from app.services import ProwlarrSetupService
# The status words, shared with the desktop app's Quality & sources (app/services/prowlarr_setup.py).
from app.services.prowlarr_setup import (
    INSTALL_FAILED_TEXT,
    INSTALLING_TEXT,
    AUTO_TOLD_TEXT,
    USE_OLD_TEXT,
    USE_OWN_NOTE,
    USE_OWN_TEXT,
    ProwlarrTone,
    on_this_pc,
    prowlarr_words,
)
from app.services.prowlarr_setup import host_port as host_port
from app.services.prowlarr_setup import site_count as site_count
from app.ui import theme
from app.ui.dialog_kit import (
    BUTTON_HEIGHT,
    DETAIL_SIZE,
    SMALL_SIZE,
    link_label,
    primary_button,
    secondary_button,
    text_label,
)
from app.ui.tasks import spawn

PROWLARR_URL = "https://prowlarr.com"

# Logical (unscaled) CTk units. The panel sits inside the Sites box (no border or padding of
# its own: not a box inside a box).
PANEL_PAD_X = 0
PANEL_PAD_Y = 0
_LINE_GAP = 10  # between the panel's lines
_REMOTE_GAP = 14  # above the "another computer" fields, and between them
_CONTROL_GAP = 16  # between the controls of one line
_INSTALL_BUTTON_WIDTH = 170
_OPEN_BUTTON_WIDTH = 150
_GETTING_POLL_MS = 3000  # how often the status is read while AirGrabber's own Prowlarr is fetched
_GET_LINK_ROOM = 120  # left of the status text for the "Get Prowlarr" link

# Shown through t(), as the looks' texts (`show_look`).
TITLE_NOTE = N_(" · a free helper program that searches many more sites")
INSTALL_NOTE = N_("Windows will ask for permission once; AirGrabber then sets it up")
TOGGLE_TEXT = N_("Use a Prowlarr on another computer…")

# Makes a checkbox in the Settings dialog's style: (master, text, variable).
CheckboxFactory = Callable[[Any, str, ctk.BooleanVar], ctk.CTkCheckBox]


@dataclass(frozen=True, slots=True)
class ProwlarrLook:
    """What the panel shows: the status line and which controls go with it."""

    text: str
    color: theme.Color
    open_button: bool = False  # "Open Prowlarr"
    install_button: bool = False  # "Install Prowlarr" and its note
    get_link: bool = False  # "Get Prowlarr" (prowlarr.com) after a failed install
    use_own_button: bool = False  # "Use AirGrabber's own": the other Prowlarr isn't answering
    use_old_button: bool = False  # AirGrabber switched to its own (by itself or on a click): "Use the old one again"
    use_old_note: str = ""  # translated: the true sentence beside it (`ProwlarrStatus.use_old_note`)


CHECKING = ProwlarrLook(N_("Checking…"), theme.TEXT_MUTED)
INSTALL_FAILED = ProwlarrLook(INSTALL_FAILED_TEXT, theme.DANGER, get_link=True)
_TONES: dict[ProwlarrTone, theme.Color] = {
    "ok": theme.SUCCESS,
    "warn": theme.WARNING,
    "muted": theme.TEXT_MUTED,
}


def prowlarr_look(status: ProwlarrStatus) -> ProwlarrLook:
    """The status line for `status` (ProwlarrSetupService.status), in the shared words."""
    words = prowlarr_words(status)
    return ProwlarrLook(
        words.text,
        _TONES[words.tone],
        open_button=words.open_button,
        install_button=words.install_button,
        use_own_button=status.use_own,
        use_old_button=status.use_old,
        use_old_note=status.use_old_note,
    )


def shows_remote_fields(url: str) -> bool:
    """The "another computer" fields start open when Settings holds a Prowlarr address that is
    not on this PC."""
    return bool(url.strip()) and not on_this_pc(url)


def _alive(widget: tk.Misc) -> bool:
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:  # the whole application is gone
        return False


class ProwlarrPanel(ctk.CTkFrame):
    """The Prowlarr block, in the Sites box under the built-in sites. `refresh()` reads the status (again); `on_status` hears every
    status shown (the dialog then shows a URL and key saved meanwhile)."""

    def __init__(
        self,
        master: Any,
        *,
        prowlarr: ProwlarrSetupService,
        use: ctk.BooleanVar,
        checkbox: CheckboxFactory,
        width: int,
        label_width: int,
        expanded: bool,
        on_status: Callable[[ProwlarrStatus], None] | None = None,
    ) -> None:
        """`width` is the panel's outer width; `label_width` the label column of the
        "another computer" rows (logical units)."""
        super().__init__(master, fg_color="transparent", corner_radius=0)
        self._prowlarr = prowlarr
        self._on_status = on_status
        self._address = ""
        self._expanded = False
        self._installing = False
        self._read_again = False
        self._status_task: asyncio.Task[None] | None = None
        self._install_task: asyncio.Task[None] | None = None
        self._use_own_task: asyncio.Task[None] | None = None
        self._use_old_task: asyncio.Task[None] | None = None
        inner = width - 2 * (PANEL_PAD_X + 1)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=PANEL_PAD_X, pady=PANEL_PAD_Y)
        body.grid_columnconfigure(0, weight=1)

        title = ctk.CTkFrame(body, fg_color="transparent")
        title.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title, text="Prowlarr", font=theme.font(DETAIL_SIZE, bold=True), text_color=theme.TEXT
        ).pack(side="left")
        ctk.CTkLabel(
            title, text=t(TITLE_NOTE), font=theme.font(DETAIL_SIZE), text_color=theme.TEXT_MUTED
        ).pack(side="left")

        line = ctk.CTkFrame(body, fg_color="transparent")
        line.grid(row=1, column=0, sticky="ew", pady=(_LINE_GAP, 0))
        self._label = text_label(line, "", size=DETAIL_SIZE, wraplength=inner - _GET_LINK_ROOM)
        self._label.pack(side="left")
        self._get_link = link_label(line, t("Get Prowlarr"), PROWLARR_URL)

        self._install_row = ctk.CTkFrame(body, fg_color="transparent")
        self._install_button = primary_button(
            self._install_row, t("Install Prowlarr"), self._install, width=_INSTALL_BUTTON_WIDTH
        )
        self._install_button.pack(side="left", anchor="n")
        text_label(
            self._install_row,
            t(INSTALL_NOTE),
            size=SMALL_SIZE,
            color=theme.TEXT_MUTED,
            wraplength=inner - _INSTALL_BUTTON_WIDTH - 12,
        ).pack(side="left", padx=(12, 0))

        self._use_own_row = ctk.CTkFrame(body, fg_color="transparent")
        self._use_own_button = primary_button(
            self._use_own_row, t(USE_OWN_TEXT), self._use_own, width=_INSTALL_BUTTON_WIDTH
        )
        self._use_own_button.pack(side="left", anchor="n")
        text_label(
            self._use_own_row,
            t(USE_OWN_NOTE),
            size=SMALL_SIZE,
            color=theme.TEXT_MUTED,
            wraplength=inner - _INSTALL_BUTTON_WIDTH - 12,
        ).pack(side="left", padx=(12, 0))

        self._use_old_row = ctk.CTkFrame(body, fg_color="transparent")
        self._use_old_button = secondary_button(
            self._use_old_row, t(USE_OLD_TEXT), self._use_old, width=_INSTALL_BUTTON_WIDTH
        )
        self._use_old_button.pack(side="left", anchor="n")
        self._use_old_label = text_label(
            self._use_old_row,
            t(AUTO_TOLD_TEXT),
            size=SMALL_SIZE,
            color=theme.TEXT_MUTED,
            wraplength=inner - _INSTALL_BUTTON_WIDTH - 12,
        )
        self._use_old_label.pack(side="left", padx=(12, 0))

        controls = ctk.CTkFrame(body, fg_color="transparent")
        controls.grid(row=3, column=0, sticky="w", pady=(_LINE_GAP, 0))
        checkbox(controls, t("Use Prowlarr"), use).grid(row=0, column=0, sticky="w")
        self._open_button = secondary_button(
            controls, t("Open Prowlarr"), self._open, width=_OPEN_BUTTON_WIDTH
        )
        self._toggle = ctk.CTkLabel(
            controls,
            text=t(TOGGLE_TEXT),
            font=theme.font(SMALL_SIZE, underline=True),
            text_color=theme.LINK,
            cursor="hand2",
        )
        self._toggle.bind("<Button-1>", lambda _event: self.set_expanded(not self._expanded))
        self._toggle.grid(row=0, column=2, sticky="w", padx=(_CONTROL_GAP, 0))

        self.remote = ctk.CTkFrame(body, fg_color="transparent")
        # Plain Tk grid options are not DPI-scaled by CTk.
        scaling = ctk.ScalingTracker.get_widget_scaling(self)
        self.remote.grid_columnconfigure(0, minsize=round(label_width * scaling))
        self.remote.grid_columnconfigure(1, weight=1)
        self._remote_rows = 0

        self.set_expanded(expanded)
        self.show_look(CHECKING)

    # -- layout --------------------------------------------------------------------------------

    @property
    def expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        """Show or hide the fields for a Prowlarr on another computer."""
        self._expanded = expanded
        if expanded:
            self.remote.grid(row=4, column=0, sticky="ew", pady=(_REMOTE_GAP, 0))
        else:
            self.remote.grid_remove()

    def remote_row(self, label: str) -> ctk.CTkFrame:
        """A labelled row in the "another computer" area; the caller fills the returned cell."""
        row = self._remote_rows
        self._remote_rows += 1
        pady = (0 if row == 0 else _REMOTE_GAP, 0)
        ctk.CTkLabel(
            self.remote,
            text=label,
            height=BUTTON_HEIGHT,
            font=theme.font(DETAIL_SIZE),
            text_color=theme.TEXT_MUTED,
            anchor="w",
        ).grid(row=row, column=0, sticky="nw", pady=pady)
        cell = ctk.CTkFrame(self.remote, fg_color="transparent")
        cell.grid(row=row, column=1, sticky="ew", pady=pady)
        return cell

    def show(self, status: ProwlarrStatus) -> None:
        self._address = status.address
        self.show_look(prowlarr_look(status))
        if self._on_status is not None:
            self._on_status(status)
        if status.state is ProwlarrState.GETTING:  # its own Prowlarr is on its way: look again
            self.after(_GETTING_POLL_MS, self._poll)

    def _poll(self) -> None:
        """Read the status again without the "Checking…" flicker (a download shows its progress)."""
        if not _alive(self) or self._installing:
            return
        if self._status_task is None or self._status_task.done():
            self._status_task = spawn(self._read_status(), name="prowlarr-status")

    def show_look(self, look: ProwlarrLook) -> None:
        # CHECKING and INSTALL_FAILED hold their English text; the others are translated already.
        self._label.configure(text=t(look.text), text_color=look.color)
        if look.get_link:
            self._get_link.pack(side="left", padx=(12, 0))
        else:
            self._get_link.pack_forget()
        if look.install_button:
            self._install_row.grid(row=2, column=0, sticky="w", pady=(_LINE_GAP, 0))
        else:
            self._install_row.grid_remove()
        if look.use_own_button:
            self._use_own_row.grid(row=5, column=0, sticky="w", pady=(_LINE_GAP, 0))
        else:
            self._use_own_row.grid_remove()
        if look.use_old_button:
            self._use_old_label.configure(text=look.use_old_note or t(AUTO_TOLD_TEXT))
            self._use_old_row.grid(row=6, column=0, sticky="w", pady=(_LINE_GAP, 0))
        else:
            self._use_old_row.grid_remove()
        if look.open_button:
            self._open_button.grid(row=0, column=1, sticky="w", padx=(_CONTROL_GAP, 0))
        else:
            self._open_button.grid_remove()

    # -- status and install --------------------------------------------------------------------

    def refresh(self) -> None:
        """Read the status (again): after a test, or when Prowlarr may have changed. Not while
        installing; a read already running reads once more when done."""
        if self._installing:
            return
        self.show_look(CHECKING)
        if self._status_task is not None and not self._status_task.done():
            self._read_again = True
            return
        self._status_task = spawn(self._read_status(), name="prowlarr-status")

    async def _read_status(self) -> None:
        while True:
            self._read_again = False
            status = await self._prowlarr.status()
            if not _alive(self) or self._installing:
                return
            if not self._read_again:
                break
        self.show(status)

    def _install(self) -> None:
        if self._install_task is not None and not self._install_task.done():
            return
        self._installing = True
        self.show_look(ProwlarrLook(INSTALLING_TEXT, theme.TEXT_MUTED))
        # Not cancelled with the panel: stopping winget halfway could leave a broken install.
        self._install_task = spawn(self._run_install(), name="prowlarr-install")

    async def _run_install(self) -> None:
        status: ProwlarrStatus | None = None
        try:
            installed = await self._prowlarr.install(self._progress)
            if installed and _alive(self):
                status = await self._prowlarr.status()
        finally:
            self._installing = False
        if not _alive(self):
            return
        if status is None:
            problem = self._prowlarr.install_problem  # said at once why nothing would start, else the usual failure
            self.show_look(ProwlarrLook(problem, theme.DANGER) if problem else INSTALL_FAILED)
        else:
            self.show(status)

    def _use_own(self) -> None:
        """The offer's click: this PC uses AirGrabber's own Prowlarr; then the status is read again."""
        if self._use_own_task is not None and not self._use_own_task.done():
            return
        self._use_own_task = spawn(self._run_use_own(), name="prowlarr-use-own")

    async def _run_use_own(self) -> None:
        await self._prowlarr.use_own()
        if _alive(self):
            self.refresh()

    def _use_old(self) -> None:
        """"Use the old one again": the address and key AirGrabber replaced come back."""
        if self._use_old_task is not None and not self._use_old_task.done():
            return
        self._use_old_task = spawn(self._run_use_old(), name="prowlarr-use-old")

    async def _run_use_old(self) -> None:
        await self._prowlarr.use_old()
        if _alive(self):
            self.refresh()

    def _progress(self, text: str) -> None:
        if _alive(self):
            self.show_look(ProwlarrLook(text, theme.TEXT_MUTED))

    def _open(self) -> None:
        if self._address:
            webbrowser.open(self._address)

    def destroy(self) -> None:
        if self._status_task is not None:
            self._status_task.cancel()
        super().destroy()
