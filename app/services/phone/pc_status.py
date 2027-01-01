"""The PC's status and updates in the app (docs/companion/2026-11-30-pc-status-contract.md;
`/v1/hello` says `"pc_status": true`): what Settings › Updates & backup shows (the version, the
last check, "Update automatically", "Go back to version …") and its What's new.

- `GET /v1/pc` (any device);
- `POST /v1/pc/check-update` (managers): asks GitHub now (`UpdateService.check`);
- `POST /v1/pc/install-update` (managers): downloads the newer version and makes it ready
  (`UpdateService.stage`, the same path as the automatic updates: the update guard keeps what it
  replaced and puts it back after two starts that never got going, CLAUDE.md). It is installed
  when AirGrabber next closes; on a Windows PC's hidden server it restarts at once
  (`ServerControl`). Never in the Docker image (`installable` False there: a new image is pulled)
  nor in a development copy;
- `POST /v1/pc/go-back` (managers): "Go back to version …" (`UpdateService.go_back`, the update
  guard's own way back; that version is then skipped), at the next start, or at once on a
  Windows PC's hidden server. When that version is from before the desktop app, the answer says
  `"opens_window": true` (its window comes back: the app closes), and Start with Windows is the tray again;
- `PUT /v1/pc/auto-update` {on} (managers): "Update automatically";
- `PUT /v1/pc/channel` {"channel": "release" | "beta"} (a manager's device on this PC only): "Which versions do you get?"
  (docs/companion/2026-12-31-release-and-beta-contract.md): the choice is stored, then a check runs straight after (both
  branches for a beta); `GET /v1/pc`'s `channel` says where it stands and the sentence a beta copy back on Release shows.

Installing and going back only ever happen on a manager's tap. Logs: versions and the device's id.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app import __version__
from app.bootstrap import version_tuple
from app.config import in_image
from app.i18n import N_, t
from app.models import UpdateInfo
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    is_loopback,
    manager_only,
)
from app.services.phone.server_control import ServerControl
from app.services.phone.way_back import keep_tray
from app.services.settings import SettingsService
from app.services.updates import UpdateError
from app.whats_new import FEATURES, NOTES, Feature

log = logging.getLogger(__name__)

NOT_INSTALLABLE_TEXT = N_(
    "This AirGrabber can't update itself, so update it another way (a new image, or the PC)."
)
NOTHING_NEWER_TEXT = N_("There's no newer AirGrabber to install.")
NO_WAY_BACK_TEXT = N_("There's no earlier version to go back to.")
GO_BACK_FAILED_TEXT = N_("AirGrabber couldn't note that it should go back, so try again.")
CHANNEL_TITLE = N_("Which versions do you get?")
CHANNEL_RELEASE_TEXT = N_("Tried by others first.")
CHANNEL_BETA_TEXT = N_("New things first, sometimes with rough edges.")
CHANNEL_KEEPS_TEXT = N_("You keep version {version} until a newer release comes out.")
CHANNEL_NOT_OFFERED_TEXT = N_("This AirGrabber can't change which versions it gets.")
CHANNEL_FAILED_TEXT = N_("AirGrabber couldn't store that choice, so nothing was changed.")
CHANNEL_NOT_LOCAL_TEXT = N_("Only the AirGrabber app on this PC can change which versions it gets.")


class Updates(Protocol):
    @property
    def current(self) -> str: ...

    @property
    def installable(self) -> bool: ...

    @property
    def previous_version(self) -> str | None: ...

    @property
    def returns_to_window(self) -> bool: ...

    @property
    def channel(self) -> str: ...

    @property
    def channel_offered(self) -> bool: ...

    @property
    def keeps(self) -> str | None: ...

    async def set_channel(self, word: str) -> bool: ...

    async def check(self) -> UpdateInfo: ...

    async def stage(self) -> str: ...

    async def go_back(self) -> bool: ...


def whats_new_now(version: str = __version__) -> dict[str, Any]:
    """The newest release's notes at most `version` (what its dialog said), translated; the
    features' pictures stay on the PC."""
    wanted = version_tuple(version)
    best: tuple[tuple[int, ...], str] | None = None
    for one in (*NOTES, *FEATURES):
        key = version_tuple(one)
        if key is None or wanted is None or key > wanted:
            continue
        if best is None or key > best[0]:
            best = key, one
    if best is None:
        return {"version": None, "lines": [], "features": []}
    chosen = best[1]
    features: tuple[Feature, ...] = FEATURES.get(chosen, ())
    return {
        "version": chosen,
        "lines": [t(line) for line in NOTES.get(chosen, ())],
        "features": [{"title": t(one.title), "text": t(one.text)} for one in features],
    }


class PhonePc:
    def __init__(
        self,
        updates: Updates,
        settings: SettingsService,
        control: ServerControl,
        run_mode: Callable[[], str],
        *,
        keep_tray: Callable[[], Awaitable[None]] = keep_tray,
    ) -> None:
        """`control`: the hidden server's restart (offered on a Windows PC's server only);
        `run_mode`: "window" or "server" (PhoneService's)."""
        self._updates = updates
        self._settings = settings
        self._control = control
        self._run_mode = run_mode
        self._keep_tray = keep_tray
        self._last: UpdateInfo | None = None

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/pc"): self._read,
            ("POST", "/v1/pc/check-update"): manager_only(self._check),
            ("POST", "/v1/pc/install-update"): manager_only(self._install),
            ("POST", "/v1/pc/go-back"): manager_only(self._go_back),
            ("PUT", "/v1/pc/auto-update"): manager_only(self._auto_update),
            ("PUT", "/v1/pc/channel"): manager_only(self._channel_here_only),
        }

    def _page(self) -> dict[str, Any]:
        last = self._last
        return {
            "version": self._updates.current,
            "run_mode": self._run_mode(),
            "in_image": in_image(),
            "installable": self._updates.installable,
            "auto_update": self._settings.current.auto_update,
            "previous_version": self._updates.previous_version,
            "restarts_at_once": self._control.offered,
            "update": (
                {"latest": last.latest, "available": last.available, "skipped": last.skipped}
                if last is not None
                else None
            ),
            "whats_new": whats_new_now(self._updates.current),
            "channel": self._channel_box(),
        }

    def _channel_box(self) -> dict[str, Any]:
        """Settings › Updates & backup's "Which versions do you get?" (contract 2026-12-31 §4): the words come from the PC."""
        keeps = self._updates.keeps
        return {
            "offered": self._updates.channel_offered,
            "value": self._updates.channel if self._updates.channel_offered else "release",
            "keeps": keeps,
            "title": t(CHANNEL_TITLE),
            "release_text": t(CHANNEL_RELEASE_TEXT),
            "beta_text": t(CHANNEL_BETA_TEXT),
            "keeps_text": t(CHANNEL_KEEPS_TEXT, version=keeps) if keeps is not None else None,
        }

    async def _read(self, request: Request) -> Reply:
        return Reply(200, self._page())

    async def _check(self, request: Request) -> Reply:
        try:
            self._last = await self._updates.check()
        except UpdateError as exc:  # its message is a plain sentence (no address)
            log.info("A device's update check: GitHub couldn't tell")
            return error_reply(502, "failed", str(exc))
        log.info("Device %s checked for an update: %s", _device(request), self._last.latest)
        return Reply(200, self._page())

    async def _install(self, request: Request) -> Reply:
        if not self._updates.installable:
            return error_reply(409, "failed", t(NOT_INSTALLABLE_TEXT))
        try:
            info = await self._updates.check()
        except UpdateError as exc:
            return error_reply(502, "failed", str(exc))
        self._last = info
        if not info.available:
            return error_reply(409, "failed", t(NOTHING_NEWER_TEXT))
        try:
            version = await self._updates.stage()
        except UpdateError as exc:
            log.warning("A device's update couldn't be downloaded: %s", exc)
            return error_reply(502, "failed", str(exc))
        log.info("Device %s made version %s ready to install", _device(request), version)
        return self._then_restart({"ready": version})

    async def _go_back(self, request: Request) -> Reply:
        earlier = self._updates.previous_version
        if earlier is None or not self._updates.installable:
            return error_reply(409, "failed", t(NO_WAY_BACK_TEXT))
        window = self._updates.returns_to_window
        if not await self._updates.go_back():
            return error_reply(409, "failed", t(GO_BACK_FAILED_TEXT))
        log.info("Device %s asked to go back to version %s", _device(request), earlier)
        body: dict[str, Any] = {"going_back_to": earlier}
        if window:
            body["opens_window"] = True
            try:
                await self._keep_tray()
            except Exception as exc:  # the window comes back all the same
                log.warning("Start with Windows couldn't be set to the tray (%s)", type(exc).__name__)
        return self._then_restart(body)

    def _then_restart(self, body: dict[str, Any]) -> Reply:
        """On a Windows PC's hidden server it restarts now (the answer leaves first); else at
        AirGrabber's next close or start."""
        now = self._control.restart_soon()
        # Added 2026-11-30: true while a player is open on this PC; the restart follows its close.
        waits = self._control.waits_for_player
        return Reply(
            202 if now else 200,
            {**body, "restarts_now": now, "waits_for_player": waits, **self._page()},
        )

    async def _channel_here_only(self, request: Request) -> Reply:
        """A manager's device on this PC (a loopback peer) only: the choice also decides what the phones are offered."""
        if not is_loopback(request.peer_address):
            log.info("A device asked to change which versions are fetched from elsewhere: refused")
            return error_reply(403, "not_local", t(CHANNEL_NOT_LOCAL_TEXT))
        return await self._set_channel(request)

    async def _set_channel(self, request: Request) -> Reply:
        word = request.body.get("channel")
        if request.body.keys() != {"channel"} or word not in ("release", "beta"):
            return bad_request()
        if not self._updates.channel_offered:
            return error_reply(409, "failed", t(CHANNEL_NOT_OFFERED_TEXT))
        if word == self._updates.channel:
            return Reply(200, self._page())
        if not await self._updates.set_channel(word):
            return error_reply(409, "failed", t(CHANNEL_FAILED_TEXT))
        log.info("Device %s chose the %s versions", _device(request), word)
        body: dict[str, Any] = {}
        try:  # "To Beta: it looks for a newer version at once"; a check that fails never undoes the choice
            self._last = await self._updates.check()
        except UpdateError:
            log.info("The check after the choice: GitHub couldn't tell")
            self._last = None
            body["check_failed"] = True
        return Reply(200, {**self._page(), **body})

    async def _auto_update(self, request: Request) -> Reply:
        on = request.body.get("on")
        if not isinstance(on, bool):
            return bad_request()
        await self._settings.update(auto_update=on)
        log.info(
            "Device %s switched automatic updates %s", _device(request), "on" if on else "off"
        )
        return Reply(200, self._page())


def _device(request: Request) -> str:
    return request.phone.id if request.phone is not None else "?"

