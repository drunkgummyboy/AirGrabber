"""The torrent-program status line ("✓ qBittorrent found" / "No torrent program found" with an
"Install qBittorrent" button), shared by the first-run welcome and Settings.

With qBittorrent it also sets qBittorrent up for AirGrabber (no "Add new torrent" pop-up for each
download, app/services/qbittorrent_setup.py): "✓ qBittorrent is installed and ready" once it is,
else a "Set up qBittorrent for AirGrabber" button. An "Install qBittorrent" from here sets it up
right after installing; when installing fails, a line under it says why in plain words (from
winget's exit code: no internet, the permission prompt declined, ...) with the next step, and
"Try again" where trying again can help ("Get qBittorrent" stays beside the failure). When
qBittorrent is installed but Windows still won't open torrents with it (AirGrabber links it itself
where it may: app/services/torrent_app.py), the line says so with a link to Windows' Default apps
page for qBittorrent instead. qBittorrent's settings only change while it is closed: while it
runs, the line asks to close it and the setup tries again every few seconds.

Once qBittorrent is set up, an "AirGrabber look in qBittorrent" switch shows under the line (the
setup turns that look on when qBittorrent has no theme yet; not shown while a theme of the user's
own is in use). Switching it changes qBittorrent's settings under the same rule: while qBittorrent
runs the line asks to close it, and the change is tried again every few seconds.

In Settings (`reinstall=True`, not the welcome) a qBittorrent of AirGrabber's choice gets
"Reinstall qBittorrent…" under it all: app/ui/reinstall_dialog.py asks Repair or Clean start, then
TorrentAppService.reinstall_qbittorrent runs and qBittorrent is set up again, as after an install.
While qBittorrent is open nothing happens and the line says to close it, with "Try again".

With another torrent program (Deluge, µTorrent, ...) the line offers "Use qBittorrent instead"
where AirGrabber may be pointed at qBittorrent (TorrentAppService.may_use_qbittorrent_instead):
qBittorrent is installed when it isn't (TorrentAppService.install_for_airgrabber: the install's
failure lines and "Try again"), then set up as after an install, which points AirGrabber at its
Web UI. Windows' own choice stays: the line then says links clicked in a browser still open in
that program, with "Use <program> again" (back to opening each download there). The qBittorrent
AirGrabber uses instead is shown as qBittorrent (its look, "Reinstall qBittorrent…")."""

from __future__ import annotations

import asyncio
import math
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import customtkinter as ctk

from app.i18n import N_, t
from app.models import (
    QBittorrentInstallResult,
    QBittorrentSetupResult,
    QBittorrentState,
    TorrentApp,
)
from app.services import TorrentAppService
# The torrent program's states, shared with Settings' Overview (app/services/settings_overview.py).
from app.services.settings_overview import (
    TorrentStatus as TorrentStatus,
)
from app.ui import theme
from app.ui.dialog_kit import (
    BUTTON_HEIGHT,
    DETAIL_SIZE,
    link_label,
    secondary_button,
    text_label,
)
from app.ui.tasks import spawn
from app.ui.tooltip import add_tooltip

QBITTORRENT = "qBittorrent"  # TorrentApp.name of qBittorrent (app/services/torrent_app.py)
QBITTORRENT_URL = "https://www.qbittorrent.org/download"
# Windows' Default apps page for qBittorrent (the name its installer registers under
# RegisteredApplications); Windows versions without that page open Default apps itself.
DEFAULT_APPS_URL = "ms-settings:defaultapps?registeredAppMachine=qBittorrent"
INSTALL_BUTTON_WIDTH = 170
RETRY_BUTTON_WIDTH = 120  # at least; wider when "Try again" needs it
# Shown through t().
SETUP_BUTTON_TEXT = N_("Set up qBittorrent for AirGrabber (no pop-up for each download)")
REINSTALL_BUTTON_TEXT = N_("Reinstall qBittorrent…")
INSTEAD_BUTTON_TEXT = N_("Use qBittorrent instead")
INSTEAD_TIP = N_(
    "AirGrabber installs qBittorrent if it isn't there and sends its downloads to it, so the "
    "Downloads page can follow them. Links you click in your browser keep opening in {program}."
)
SWITCHED_TEXT = N_(
    "AirGrabber now sends downloads to qBittorrent. Links you click in your browser still open "
    "in {program}."
)
BACK_BUTTON_TEXT = N_("Use {program} again")
NOT_SWITCHED_TEXT = N_(
    "qBittorrent is set up, but AirGrabber couldn't send its downloads to it, so {program} "
    "stays in use."
)
LOOK_SWITCH_TEXT = N_("AirGrabber look in qBittorrent")
LOOK_TIP = N_(
    "qBittorrent in AirGrabber's colours, light or dark like Windows (qBittorrent 5). "
    "AirGrabber changes it while qBittorrent is closed."
)
LOOK_WAITING_TEXT = N_(
    "Close qBittorrent to finish: AirGrabber changes its look as soon as it's closed."
)
# Why installing failed, with the next step (shown through t()); the problems where trying again
# can help get a "Try again" button.
INSTALL_PROBLEM_TEXTS: dict[QBittorrentInstallResult, str] = {
    QBittorrentInstallResult.NO_WINGET: N_(
        "Windows' app installer (winget) isn't on this PC. Get qBittorrent from its website."
    ),
    QBittorrentInstallResult.OFFLINE: N_(
        "Windows couldn't download it. Check your internet connection, then try again."
    ),
    QBittorrentInstallResult.DECLINED: N_(
        "Windows asked for permission and didn't get it. Try again and choose Yes."
    ),
    QBittorrentInstallResult.BUSY: N_(
        "Another installation is still running. Wait until it's done, then try again."
    ),
    QBittorrentInstallResult.NO_SPACE: N_("The disk is full. Make some room, then try again."),
    QBittorrentInstallResult.BLOCKED: N_(
        "This PC's settings don't allow installing programs. Ask whoever manages it."
    ),
    QBittorrentInstallResult.RESTART: N_(
        "Windows needs a restart first. Restart the PC, then try again."
    ),
    QBittorrentInstallResult.NOT_LINKED: N_(
        "In Default apps, choose qBittorrent for .torrent and MAGNET, then click Try again."
    ),
    QBittorrentInstallResult.RUNNING: N_(
        "qBittorrent is open. Close it (also from the tray), then try again."
    ),
    QBittorrentInstallResult.FAILED: N_(
        "Try again, or get qBittorrent from its website and install it yourself."
    ),
}
_NO_RETRY = frozenset({QBittorrentInstallResult.NO_WINGET, QBittorrentInstallResult.BLOCKED})
RETRY_SECONDS = 3.0  # while qBittorrent runs, try the setup again this often
RETRY_FOR_SECONDS = 20 * 60  # then stop trying and show the button again


# Where "Reinstall qBittorrent…" shows (with `reinstall`): qBittorrent is the torrent program.
_REINSTALLABLE = frozenset(
    {
        TorrentStatus.SETUP_NEEDED,
        TorrentStatus.SETUP_FAILED,
        TorrentStatus.READY,
        TorrentStatus.REINSTALL_FAILED,
    }
)


@dataclass(frozen=True, slots=True)
class TorrentLook:
    text: str
    color: theme.Color
    install_button: bool = False
    download_link: bool = False
    default_apps_link: bool = False  # Windows' Default apps page, for qBittorrent
    setup_button: bool = False
    reason: str = ""  # under the line: why installing failed, and what to do
    retry_button: bool = False  # "Try again" beside the reason
    instead_button: bool = False  # "Use qBittorrent instead" (another program found)
    back_button: bool = False  # "Use <program> again" (qBittorrent used instead of it)


def install_reason(problem: QBittorrentInstallResult | None) -> tuple[str, bool]:
    """(why installing failed with the next step, whether "Try again" is offered); ("", False)
    without a known problem."""
    if problem is None or problem not in INSTALL_PROBLEM_TEXTS:
        return "", False
    return t(INSTALL_PROBLEM_TEXTS[problem]), problem not in _NO_RETRY


def torrent_look(
    status: TorrentStatus,
    name: str = "",
    problem: QBittorrentInstallResult | None = None,
    *,
    may_switch: bool = False,
    instead: str | None = None,
    note: str = "",
) -> TorrentLook:
    """The status line under "Open in my torrent program" (`problem`: why installing failed;
    `may_switch`: "Use qBittorrent instead" is offered beside another program; `instead`: the
    program AirGrabber uses qBittorrent instead of; `note`: a line under another program's)."""
    if status is TorrentStatus.FOUND:
        return TorrentLook(
            t("✓ {name} found", name=name), theme.SUCCESS, reason=note, instead_button=may_switch
        )
    if status is TorrentStatus.READY and instead:
        return TorrentLook(
            t("✓ qBittorrent is installed and ready"),
            theme.SUCCESS,
            reason=t(SWITCHED_TEXT, program=instead),
            back_button=True,
        )
    if status is TorrentStatus.MISSING:
        return TorrentLook(t("No torrent program found"), theme.WARNING, install_button=True)
    if status is TorrentStatus.INSTALLING:
        return TorrentLook(t("Installing… Windows may ask for permission"), theme.TEXT_MUTED)
    if status is TorrentStatus.INSTALLED:
        return TorrentLook(t("✓ qBittorrent installed"), theme.SUCCESS)
    if status is TorrentStatus.FAILED:
        reason, retry = install_reason(problem)
        if problem is QBittorrentInstallResult.NOT_LINKED:
            return TorrentLook(
                t("Windows doesn't open torrents with qBittorrent yet."),
                theme.DANGER,
                default_apps_link=True,
                reason=reason,
                retry_button=retry,
            )
        return TorrentLook(
            t("Couldn't install it automatically."),
            theme.DANGER,
            download_link=True,
            reason=reason,
            retry_button=retry,
        )
    if status is TorrentStatus.SETUP_NEEDED:
        return TorrentLook(
            t("✓ {name} found", name=QBITTORRENT), theme.SUCCESS, setup_button=True
        )
    if status is TorrentStatus.SETTING_UP:
        return TorrentLook(t("Setting up qBittorrent…"), theme.TEXT_MUTED)
    if status is TorrentStatus.SETUP_WAITING:
        return TorrentLook(
            t("Close qBittorrent to finish: AirGrabber sets it up as soon as it's closed."),
            theme.WARNING,
        )
    if status is TorrentStatus.SETUP_FAILED:
        return TorrentLook(
            t("Couldn't change qBittorrent's settings."), theme.DANGER, setup_button=True
        )
    if status is TorrentStatus.READY:
        return TorrentLook(t("✓ qBittorrent is installed and ready"), theme.SUCCESS)
    if status is TorrentStatus.REINSTALLING:
        return TorrentLook(t("Reinstalling… Windows may ask for permission"), theme.TEXT_MUTED)
    if status is TorrentStatus.REINSTALL_FAILED:
        reason, retry = install_reason(problem)
        return TorrentLook(
            t("Couldn't reinstall qBittorrent."), theme.DANGER, reason=reason, retry_button=retry
        )
    return TorrentLook("", theme.TEXT_MUTED)


def found_status(
    app: TorrentApp | None, qbittorrent: QBittorrentState | None, *, instead: bool = False
) -> TorrentStatus:
    """What a look for the torrent program found: none, another program, or qBittorrent set up
    for AirGrabber or not (`qbittorrent`: its settings file; None when it couldn't be read;
    `instead`: AirGrabber uses qBittorrent instead of the program Windows has)."""
    if instead:
        quiet = qbittorrent is not None and qbittorrent.quiet
        return TorrentStatus.READY if quiet else TorrentStatus.SETUP_NEEDED
    if app is None:
        return TorrentStatus.MISSING
    if app.name != QBITTORRENT:
        return TorrentStatus.FOUND
    if qbittorrent is not None and qbittorrent.quiet:
        return TorrentStatus.READY
    return TorrentStatus.SETUP_NEEDED


def setup_status(result: QBittorrentSetupResult) -> TorrentStatus:
    """The line after a setup try."""
    if result in (QBittorrentSetupResult.DONE, QBittorrentSetupResult.ALREADY):
        return TorrentStatus.READY
    if result is QBittorrentSetupResult.RUNNING:
        return TorrentStatus.SETUP_WAITING
    return TorrentStatus.SETUP_FAILED


def look_line(result: QBittorrentSetupResult) -> TorrentLook | None:
    """The line after switching AirGrabber's look in qBittorrent; None = "installed and ready"."""
    if result is QBittorrentSetupResult.RUNNING:
        return TorrentLook(t(LOOK_WAITING_TEXT), theme.WARNING)
    if result is QBittorrentSetupResult.FAILED:
        return TorrentLook(t("Couldn't change qBittorrent's settings."), theme.DANGER)
    return None


def _alive(widget: tk.Misc) -> bool:
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:  # the whole application is gone
        return False


class TorrentAppStatus(ctk.CTkFrame):
    """The status text, plus "Install qBittorrent" when none was found (or a "Get qBittorrent"
    link when installing failed, and under it why, with "Try again" where it can help; "Open
    Default apps" instead when qBittorrent is there but Windows won't open torrents with it), and
    under it "Set up qBittorrent for AirGrabber" while
    qBittorrent still opens a pop-up for each download, or once it is set up the "AirGrabber
    look in qBittorrent" switch. `refresh()` looks for the program (again)."""

    def __init__(
        self,
        master: Any,
        *,
        torrent_app: TorrentAppService,
        wraplength: int,
        reinstall: bool = False,
    ) -> None:
        """`reinstall`: offer "Reinstall qBittorrent…" (Settings)."""
        super().__init__(master, fg_color="transparent")
        self._torrent_app = torrent_app
        self._reinstall_offered = reinstall
        self._reinstall_clean: bool | None = None  # the last reinstall's choice, for Try again
        self._status = TorrentStatus.LOOKING
        self._name = ""  # the program found ("" before one is)
        # Hears every status shown (Settings' Overview card follows it).
        self.on_status: Callable[[], None] | None = None
        self._find_task: asyncio.Task[None] | None = None
        self._install_task: asyncio.Task[None] | None = None
        self._setup_task: asyncio.Task[None] | None = None
        self._look_task: asyncio.Task[None] | None = None
        self._look: bool | None = None  # AirGrabber's look in qBittorrent; None = no switch
        self._look_wanted = False  # the switch's latest position while it is being applied
        self._install_problem: QBittorrentInstallResult | None = None  # the last failed install
        self._may_switch = False  # "Use qBittorrent instead" is offered (another program found)
        self._instead: str | None = None  # the program AirGrabber uses qBittorrent instead of
        self._switching = False  # "Use qBittorrent instead" runs (its install, then its setup)
        self._note = ""  # under another program's line: why switching didn't happen
        line = self._line = ctk.CTkFrame(self, fg_color="transparent")
        line.pack(fill="x")
        self._label = text_label(line, "", size=DETAIL_SIZE, wraplength=wraplength)
        self._label.pack(side="left")
        self._install_button = secondary_button(
            line, t("Install qBittorrent"), self._install, width=INSTALL_BUTTON_WIDTH
        )
        self._get_link = link_label(line, t("Get qBittorrent"), QBITTORRENT_URL)
        self._apps_link = link_label(line, t("Open Default apps"), DEFAULT_APPS_URL)
        self._reason_row = ctk.CTkFrame(self, fg_color="transparent")
        retry_text = t("Try again")
        retry_width = max(RETRY_BUTTON_WIDTH, math.ceil(theme.font(15).measure(retry_text)) + 32)
        self._reason = text_label(
            self._reason_row,
            "",
            size=DETAIL_SIZE,
            color=theme.TEXT,
            wraplength=max(120, wraplength - retry_width - 16),
        )
        self._reason.pack(side="left", anchor="w")
        self._retry_button = secondary_button(
            self._reason_row, retry_text, self._retry, width=retry_width
        )
        self._setup_button = secondary_button(self, t(SETUP_BUTTON_TEXT), self._set_up)
        self._instead_button = secondary_button(self, t(INSTEAD_BUTTON_TEXT), self.use_instead)
        self._instead_tip = add_tooltip(self._instead_button, "")
        self._back_button = secondary_button(self, "", self.use_again)
        self._look_var = tk.BooleanVar(self, value=False)
        # As tall as the setup button at most, so "ready" is never taller than "set up needed"
        # (the welcome and Settings fix their size with the button showing).
        self._look_switch = ctk.CTkSwitch(
            self,
            text=t(LOOK_SWITCH_TEXT),
            variable=self._look_var,
            command=self._look_toggled,
            height=BUTTON_HEIGHT,
            font=theme.font(DETAIL_SIZE),
            progress_color=theme.ACCENT,
        )
        add_tooltip(self._look_switch, t(LOOK_TIP))
        self.reinstall_button = secondary_button(
            self, t(REINSTALL_BUTTON_TEXT), self.ask_reinstall
        )

    @property
    def status(self) -> TorrentStatus:
        return self._status

    @property
    def name(self) -> str:
        """The torrent program the last look found ("" before one is)."""
        return self._name

    @property
    def install_problem(self) -> QBittorrentInstallResult | None:
        """Why the last install from here failed (None before one failed)."""
        return self._install_problem

    def _busy(self) -> bool:
        if self._look_task is not None and not self._look_task.done():
            return True
        return self._status in (
            TorrentStatus.INSTALLING,
            TorrentStatus.REINSTALLING,
            TorrentStatus.SETTING_UP,
            TorrentStatus.SETUP_WAITING,
        )

    def refresh(self) -> None:
        """Look again: a program may have been installed (or set up) meanwhile. Not while
        installing, setting up or switching the look."""
        if self._busy():
            return
        if self._find_task is not None and not self._find_task.done():
            return
        self._find_task = spawn(self._find(), name="torrent-app-find")

    async def _find(self) -> None:
        app = await self._torrent_app.find()
        other = app is not None and app.name != QBITTORRENT  # another program than qBittorrent
        instead = self._torrent_app.instead_of(app) if other else None
        # AirGrabber's own qBittorrent (its Web UI) is what this line is about, whatever Windows
        # opens links with (`is True`: a stand-in service in tests answers anything).
        own = self._torrent_app.uses_own_qbittorrent() is True
        state = None
        if own or instead is not None or (app is not None and app.name == QBITTORRENT):
            state = await self._torrent_app.qbittorrent_state()
        status = found_status(app, state, instead=own or instead is not None)
        if own and status is TorrentStatus.READY and await self._torrent_app.own_web_ui_missing() is True:
            status = TorrentStatus.SETUP_NEEDED  # its Web UI isn't in qBittorrent's settings
        look = None
        if status is TorrentStatus.READY:
            look = await self._torrent_app.qbittorrent_look()
        if not _alive(self) or self._busy():
            return
        self._look = look
        self._instead = instead
        self._may_switch = other and self._torrent_app.may_use_qbittorrent_instead(app)
        self._note = ""
        name = QBITTORRENT if own or instead is not None else (app.name if app is not None else "")
        self.show(status, name)

    def _install(self) -> None:
        if self._install_task is not None and not self._install_task.done():
            return
        self.show(TorrentStatus.INSTALLING)
        # Not cancelled with the widget: stopping winget halfway could leave a broken install.
        self._install_task = spawn(self._run_install(), name="qbittorrent-install")

    async def _run_install(self) -> None:
        result = await self._torrent_app.install_qbittorrent()
        if not _alive(self):
            return
        if not result.installed:
            self._install_problem = result
            self.show(TorrentStatus.FAILED)
            return
        self._install_problem = None
        self.show(TorrentStatus.INSTALLED)
        self._set_up()  # a fresh qBittorrent: no pop-up for each download from the start

    def _retry(self) -> None:
        """"Try again": the reinstall that failed, "Use qBittorrent instead", else the install."""
        if self._status is TorrentStatus.REINSTALL_FAILED and self._reinstall_clean is not None:
            self.reinstall(clean=self._reinstall_clean)
        elif self._switching:
            self.use_instead()
        else:
            self._install()

    def use_instead(self) -> None:
        """"Use qBittorrent instead": installed when it isn't, then set up (which points
        AirGrabber at it); Windows' own choice stays."""
        if self._busy() or (self._install_task is not None and not self._install_task.done()):
            return
        if self._store_refused():
            return
        self._switching = True
        self._note = ""
        self.show(TorrentStatus.INSTALLING)
        # Not cancelled with the widget, like an install.
        self._install_task = spawn(self._run_use_instead(), name="qbittorrent-instead")

    async def _run_use_instead(self) -> None:
        result = await self._torrent_app.install_for_airgrabber()
        if not _alive(self):
            return
        if not result.installed:
            self._install_problem = result
            self.show(TorrentStatus.FAILED)  # its "Try again" tries this again
            return
        self._install_problem = None
        self._set_up()

    def use_again(self) -> None:
        """"Use <program> again": each download opens in Windows' torrent program again."""
        if self._busy():
            return
        self._switching = False
        spawn(self._run_use_again(), name="torrent-app-again")

    async def _run_use_again(self) -> None:
        await self._torrent_app.use_windows_program_again()
        if not _alive(self) or self._busy():
            return
        await self._find()

    async def _setup_ended(self, status: TorrentStatus | None) -> None:
        """The setup's end (`status`; None: it gave up waiting for qBittorrent to close). After
        "Use qBittorrent instead": what AirGrabber uses now, and when that's still the other
        program, why (unless it only gave up waiting)."""
        if not self._switching:
            self.show(status or TorrentStatus.SETUP_NEEDED, QBITTORRENT)
            return
        self._switching = False
        self._status = TorrentStatus.LOOKING  # not busy: the look below shows what's true now
        await self._find()
        if not _alive(self) or self._instead is not None or self._status is not TorrentStatus.FOUND:
            return
        if status is TorrentStatus.SETUP_FAILED:
            self._note = t("Couldn't change qBittorrent's settings.")
        elif status is TorrentStatus.READY:
            self._note = t(NOT_SWITCHED_TEXT, program=self._name)
        if self._note:
            self.show(TorrentStatus.FOUND)

    def ask_reinstall(self) -> None:
        """Repair or Clean start (app/ui/reinstall_dialog.py)."""
        from app.ui.reinstall_dialog import ReinstallDialog

        if self._busy():
            return
        ReinstallDialog(self.winfo_toplevel(), on_choice=lambda clean: self.reinstall(clean=clean))

    def reinstall(self, *, clean: bool) -> None:
        if not _alive(self) or self._busy():
            return
        if self._install_task is not None and not self._install_task.done():
            return
        if self._store_refused():
            return
        self._reinstall_clean = clean
        self.show(TorrentStatus.REINSTALLING)
        # Not cancelled with the widget, like an install.
        self._install_task = spawn(self._run_reinstall(clean), name="qbittorrent-reinstall")

    async def _run_reinstall(self, clean: bool) -> None:
        result = await self._torrent_app.reinstall_qbittorrent(clean=clean)
        if not _alive(self):
            return
        if not result.installed:
            self._install_problem = result
            self.show(TorrentStatus.REINSTALL_FAILED, QBITTORRENT)
            return
        self._install_problem = None
        self.show(TorrentStatus.INSTALLED)
        self._set_up()  # as after an install; after a clean start, from an empty settings file

    def _store_refused(self) -> bool:
        """The Microsoft Store's Python: qBittorrent's settings can't be changed from here; the
        line says so in plain words, and nothing is tried (`isinstance`: a stand-in service in
        tests answers anything)."""
        reason = self._torrent_app.blocked_reason()
        if not isinstance(reason, str):
            return False
        self._switching = False
        self._label.configure(text=reason, text_color=theme.DANGER)
        return True

    def _set_up(self) -> None:
        if self._setup_task is not None and not self._setup_task.done():
            return
        if self._store_refused():
            return
        self.show(TorrentStatus.SETTING_UP)
        self._setup_task = spawn(self._run_setup(), name="qbittorrent-setup")

    async def _run_setup(self) -> None:
        """Set qBittorrent up; while it runs, ask to close it and try again every few seconds
        (for a while; then the button shows again, for next time)."""
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + RETRY_FOR_SECONDS
        while True:
            result = await self._torrent_app.set_up_qbittorrent()
            if not _alive(self):
                return
            status = setup_status(result)
            if status is not TorrentStatus.SETUP_WAITING:
                if status is TorrentStatus.READY:  # the setup may have turned the look on
                    self._look = await self._torrent_app.qbittorrent_look()
                    if not _alive(self):
                        return
                await self._setup_ended(status)
                return
            if loop.time() >= give_up_at:
                await self._setup_ended(None)
                return
            self.show(status, QBITTORRENT)
            await asyncio.sleep(RETRY_SECONDS)
            if not _alive(self):
                return

    def _look_toggled(self) -> None:
        """The switch moved: apply it (one change at a time; a move while one runs is picked up
        by that one)."""
        if self._store_refused():
            self._look_var.set(not self._look_var.get())  # nothing changed: the switch says so
            return
        self._look_wanted = bool(self._look_var.get())
        if self._look_task is None or self._look_task.done():
            self._look_task = spawn(self._run_look(), name="qbittorrent-look")

    async def _run_look(self) -> None:
        """Change qBittorrent's look to the switch's position; while qBittorrent runs, ask to
        close it and try again every few seconds (for a while). Then the switch shows what
        qBittorrent's settings say."""
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + RETRY_FOR_SECONDS
        while True:
            wanted = self._look_wanted
            result = await self._torrent_app.set_qbittorrent_look(wanted)
            if not _alive(self):
                return
            if wanted != self._look_wanted:
                continue  # switched back meanwhile
            if result is not QBittorrentSetupResult.RUNNING or loop.time() >= give_up_at:
                break
            self._show_line(look_line(result))
            await asyncio.sleep(RETRY_SECONDS)
            if not _alive(self):
                return
        look = await self._torrent_app.qbittorrent_look()
        if not _alive(self):
            return
        self._look = look
        self.show(TorrentStatus.READY, QBITTORRENT)
        if result is QBittorrentSetupResult.FAILED:
            self._show_line(look_line(result))

    def _show_line(self, line: TorrentLook | None) -> None:
        if line is not None:
            self._label.configure(text=line.text, text_color=line.color)

    def show(self, status: TorrentStatus, name: str = "") -> None:
        self._status = status
        if name:
            self._name = name
        look = torrent_look(
            status,
            name or self._name,
            self._install_problem,
            may_switch=self._may_switch,
            instead=self._instead,
            note=self._note,
        )
        self._label.configure(text=look.text, text_color=look.color)
        if look.install_button:
            self._install_button.pack(side="right")
        else:
            self._install_button.pack_forget()
        if look.download_link:
            self._get_link.pack(side="left", padx=(12, 0))
        else:
            self._get_link.pack_forget()
        if look.default_apps_link:
            self._apps_link.pack(side="left", padx=(12, 0))
        else:
            self._apps_link.pack_forget()
        if look.reason:
            self._reason.configure(text=look.reason)
            self._reason_row.pack(fill="x", pady=(10, 0), after=self._line)
        else:
            self._reason_row.pack_forget()
        if look.retry_button:
            self._retry_button.pack(side="right", padx=(16, 0))
        else:
            self._retry_button.pack_forget()
        if look.setup_button:
            self._setup_button.pack(anchor="w", pady=(10, 0))
        else:
            self._setup_button.pack_forget()
        if status is TorrentStatus.READY and self._look is not None:
            self._look_var.set(self._look)
            self._look_switch.pack(anchor="w", pady=(10, 0))
        else:
            self._look_switch.pack_forget()
        if look.instead_button:
            self._instead_tip.set_text(t(INSTEAD_TIP, program=self._name))
            self._instead_button.pack(anchor="w", pady=(10, 0))
        else:
            self._instead_button.pack_forget()
        if look.back_button and self._instead:
            self._back_button.configure(text=t(BACK_BUTTON_TEXT, program=self._instead))
            self._back_button.pack(anchor="w", pady=(10, 0))
        else:
            self._back_button.pack_forget()
        if self._reinstall_offered and status in _REINSTALLABLE:
            self.reinstall_button.pack(anchor="w", pady=(10, 0))
        else:
            self.reinstall_button.pack_forget()
        if self.on_status is not None:
            self.on_status()

    def destroy(self) -> None:
        for task in (self._find_task, self._setup_task, self._look_task):
            if task is not None:
                task.cancel()
        super().destroy()
