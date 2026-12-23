"""Settings → Phone connection: "Use it away from home" (app/services/away), under the phone boxes.

One box over `AwayService`: a switch, the four steps each with a ✓ once it is true (the helper is
here, signed in, a phone came through it), the sign-in button while Tailscale's page waits (also
"Sign in again" after the sign-in lapsed), and Sign out. What's wrong (Smart App Control, the
phone connection being off) is one plain line. It shows only where the helper exists for this system
and the phone connection is on or can be. The box follows the service (`AwayService.subscribe`) and
stops when it goes. Nothing here is logged: the link, the account's name and the addresses stay on
screen only.
"""

from __future__ import annotations

import asyncio
import tkinter as tk
import webbrowser
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from app.i18n import N_, t
from app.services.away.helper import APPROX_MB
from app.ui import theme
from app.ui.dialog_kit import BUTTON_HEIGHT, DETAIL_SIZE, primary_button, secondary_button
from app.ui.settings_layout import SettingsBox, SettingsPage, box_inner
from app.ui.tasks import spawn

if TYPE_CHECKING:
    from app.services.away.service import AwayService, Fallback

TITLE = N_("Use it away from home")
NOTE = N_(
    "Reach your library when you are not at home, through your own free Tailscale account. "
    "Only a small helper program is added; your phone stays as it is."
)
SWITCH_TEXT = N_("Use it away from home")
STEP_HELPER = N_("Get the connection helper (about {size} MB).")
STEP_SIGN_IN = N_(
    "Sign in in your browser. Pick Google, Microsoft or Apple: the same one you will use on your phone."
)
STEP_PHONE = N_(
    "On your phone: open AirGrabber, go to Use it away from home and sign in with the same account."
)
STEP_TRY = N_("Turn Wi-Fi off on your phone and open AirGrabber: if your library shows, it works.")
GETTING_TEXT = N_("Getting the connection helper… {percent}%")
SIGN_IN_BUTTON = N_("Sign in…")
SIGN_IN_AGAIN_BUTTON = N_("Sign in again…")
EXPIRED_TEXT = N_("Your sign-in has expired. Sign in again to keep using it away from home.")
SIGN_OUT_BUTTON = N_("Sign out")
ACCOUNT_TEXT = N_("Signed in as {name}.")
FALLBACK_TEXT = N_(
    "As a last resort AirGrabber can use Tailscale's own app instead, which Windows trusts. "
    "It is only installed when you click, Windows asks for permission first, and no Windows "
    "protection is changed."
)
INSTALL_APP_BUTTON = N_("Install Tailscale's app…")
INSTALLING_APP_TEXT = N_("Installing Tailscale's app… Windows may ask for permission first.")
SIGN_IN_APP_TEXT = N_(
    "Open the Tailscale app (near the clock) and sign in with the same account as on your phone."
)
RUNNING_APP_TEXT = N_("Away from home works through Tailscale's app.")
FIREWALL_BUTTON = N_("Allow phones through the firewall…")
FIREWALL_NOTE = N_(
    "Adds one Windows Firewall rule that lets only your Tailscale network reach AirGrabber's "
    "phone connection. Windows asks first."
)
FIREWALL_DONE_TEXT = N_("The firewall rule is in place.")
FIREWALL_ASKING_TEXT = N_("Windows is asking for permission…")

DONE_MARK = "✓"
TODO_MARK = "○"
BUTTON_WIDTH = 150


class AwayBox:
    """The "Use it away from home" box (see the module docstring)."""

    def __init__(self, page: SettingsPage, away: AwayService) -> None:
        self._away = away
        self._tasks: set[asyncio.Task[None]] = set()
        self._login_url = ""
        self.box: SettingsBox = page.box(t(TITLE), t(NOTE), search_title=t(SWITCH_TEXT))
        body = self.box.body
        self.switch = ctk.CTkSwitch(
            body,
            text=t(SWITCH_TEXT),
            height=BUTTON_HEIGHT,
            font=theme.font(DETAIL_SIZE),
            progress_color=theme.ACCENT,
            command=self._switched,
        )
        self.box.add(self.switch, gap=0, sticky="w")
        self.problem = self._line(body, theme.DANGER)
        self.box.add(self.problem, gap=8, sticky="w")
        self.account = self._line(body, theme.TEXT_MUTED)
        self.box.add(self.account, gap=8, sticky="w")
        self.steps = [self._line(body, theme.TEXT_MUTED) for _ in range(4)]
        for step in self.steps:
            self.box.add(step, gap=6, sticky="w")
        # The last resort while Windows blocks the helper (AwayStatus.fallback).
        self.fallback_text = self._line(body, theme.TEXT_MUTED)
        self.box.add(self.fallback_text, gap=10, sticky="w")
        self.fallback_problem = self._line(body, theme.DANGER)
        self.box.add(self.fallback_problem, gap=6, sticky="w")
        self.install_button = secondary_button(
            body, t(INSTALL_APP_BUTTON), self._install_app, width=BUTTON_WIDTH + 40
        )
        self.box.add(self.install_button, gap=8, sticky="w")
        self.firewall_text = self._line(body, theme.TEXT_MUTED)
        self.box.add(self.firewall_text, gap=10, sticky="w")
        self.firewall_button = secondary_button(
            body, t(FIREWALL_BUTTON), self._allow_firewall, width=BUTTON_WIDTH + 60
        )
        self.box.add(self.firewall_button, gap=8, sticky="w")
        self.expired = self._line(body, theme.WARNING)
        self.box.add(self.expired, gap=10, sticky="w")
        self.sign_in_button = primary_button(
            body, t(SIGN_IN_BUTTON), self._sign_in, width=BUTTON_WIDTH
        )
        self.box.add(self.sign_in_button, gap=10, sticky="w")
        self.sign_out_button = secondary_button(
            body, t(SIGN_OUT_BUTTON), self._sign_out, width=BUTTON_WIDTH
        )
        self.box.add(self.sign_out_button, gap=10, sticky="w")
        self.listening = True
        self._unsubscribe = away.subscribe(self.refresh)
        # Tk's own bind: CTkFrame.bind would bind its canvas.
        tk.Misc.bind(self.box.frame, "<Destroy>", self._on_destroy, add="+")
        self.refresh()

    def _line(self, master: Any, colour: theme.Color) -> ctk.CTkLabel:
        return ctk.CTkLabel(
            master,
            text="",
            font=theme.font(DETAIL_SIZE),
            text_color=colour,
            anchor="w",
            justify="left",
            wraplength=box_inner(),
        )

    # -- following the service -------------------------------------------------------------------

    def refresh(self) -> None:
        """Show the service as it is now."""
        if not self.listening:
            return
        status = self._away.status()
        running = status.state == "running"
        on = status.state not in ("off", "unavailable")
        if on:
            self.switch.select()
        else:
            self.switch.deselect()
        _show_text(self.problem, status.problem)
        self.account.configure(text=t(ACCOUNT_TEXT, name=status.account) if status.account else "")
        _show(self.account, bool(status.account))
        helper_here = status.state in ("starting", "needs_login", "running", "expired")
        if status.state == "getting_helper":
            percent = int((status.progress or 0.0) * 100)
            helper_text = t(GETTING_TEXT, percent=percent)
        else:
            helper_text = t(STEP_HELPER, size=APPROX_MB)
        marks = (
            (helper_here or running, helper_text),
            (running, t(STEP_SIGN_IN)),
            (status.connected, t(STEP_PHONE)),  # a phone coming through proves it signed in
            (status.connected, t(STEP_TRY)),
        )
        fallback = status.fallback
        for index, (label, (done, text)) in enumerate(zip(self.steps, marks, strict=True), start=1):
            label.configure(text=f"{DONE_MARK if done else TODO_MARK}  {index}. {text}")
            _show(label, on and fallback.state == "none")
        self._show_fallback(fallback)
        self._login_url = status.login_url
        expired = status.state == "expired"
        _show_text(self.expired, t(EXPIRED_TEXT) if expired else None)
        _show(self.sign_in_button, bool(status.login_url))
        self.sign_in_button.configure(text=t(SIGN_IN_AGAIN_BUTTON if expired else SIGN_IN_BUTTON))
        _show(self.sign_out_button, status.signed_in)

    def _show_fallback(self, fallback: Fallback) -> None:
        said = {
            "offer": FALLBACK_TEXT,
            "installing": INSTALLING_APP_TEXT,
            "needs_signin": SIGN_IN_APP_TEXT,
            "running": RUNNING_APP_TEXT,
        }.get(fallback.state)
        _show_text(self.fallback_text, t(said) if said else None)
        _show_text(self.fallback_problem, fallback.problem)
        _show(self.install_button, fallback.state == "offer")
        rule = {"offer": FIREWALL_NOTE, "asking": FIREWALL_ASKING_TEXT, "done": FIREWALL_DONE_TEXT}
        _show_text(self.firewall_text, t(rule[fallback.firewall]) if fallback.firewall in rule else None)
        _show(self.firewall_button, fallback.firewall == "offer")

    # -- what a click does -----------------------------------------------------------------------

    def _install_app(self) -> None:
        self._start(self._away.install_app(), "away-install-app")

    def _allow_firewall(self) -> None:
        self._start(self._away.allow_firewall(), "away-firewall")

    def _switched(self) -> None:
        self.switch.configure(state="disabled")
        self._start(self._set_on(bool(self.switch.get())), "away-switch")

    async def _set_on(self, on: bool) -> None:
        try:
            await self._away.switch(on)
        finally:
            if self.listening:
                self.switch.configure(state="normal")
                self.refresh()  # also when saving failed: the switch goes back

    def _sign_in(self) -> None:
        """Open Tailscale's page for the link the helper gave (a fresh one when it is gone)."""
        if self._login_url:
            webbrowser.open(self._login_url)
        else:
            self._start(self._away.sign_in(), "away-sign-in")

    def _sign_out(self) -> None:
        self._start(self._away.sign_out(), "away-sign-out")

    def _start(self, coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        task: asyncio.Task[None] = spawn(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def settled(self) -> None:
        """Wait for what a click started (tests)."""
        if self._tasks:
            await asyncio.wait(self._tasks)

    def _on_destroy(self, event: Any) -> None:
        if event.widget is not self.box.frame:
            return
        self.listening = False
        self._unsubscribe()


def _show(widget: Any, shown: bool) -> None:
    if shown:
        widget.grid()
    else:
        widget.grid_remove()


def _show_text(label: ctk.CTkLabel, text: str | None) -> None:
    if text:
        label.configure(text=text)
    _show(label, bool(text))
