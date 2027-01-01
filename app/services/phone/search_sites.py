"""Settings in the app, page 2: the search sites (docs/companion/2026-11-29-search-sites-contract.md;
`/v1/hello` says `"search_sites": true`).

What the PC's Settings → Quality & sources shows below the qualities (those are `/v1/settings`'):
the built-in sites' ticks, Prowlarr (on, its address and API key, "Test connection"), the words
to skip and the release groups to prefer and never to use, with the ones AirGrabber learned.

The sites' ticks and Prowlarr's switch are one setting, `disabled_indexers` (the built-in sites
unticked, `prowlarr` while it is off, then ids this version doesn't know, kept as they were), as
the Settings window stores it. The word and group lists go through the model as the window's
fields do (comma-separated text: trimmed, lower case).

The Prowlarr API key is a secret: it never goes back to a device, only whether one is stored
(`has_key`). A PATCH sets it; "" clears it. The stored key only ever goes to the stored address:
a PATCH that changes the address without a key clears the stored one, and a test of another
address uses only a key sent with it (none: no key), so no device can send it elsewhere.

Reading is for every paired device; changing and testing for library managers (403
`not_manager`). A PATCH is all or nothing: each field checked, then the Settings model, then one
`SettingsService.update` (an open Settings window shows it at once). The page answers with a
library or without one: a fresh server needs its sites before anything can be found.

Prowlarr's panel (added 2026-11-30, hello's `prowlarr_panel`): `GET /v1/search-sites/prowlarr-status` is the
window's status line in its own words (`prowlarr_words`: "✓ Connected to Prowlarr on this PC · 12 sites",
"Prowlarr is installed but isn't answering…", "Prowlarr isn't installed"), whether "Open Prowlarr" and "Install
Prowlarr" show, and the address to open (scheme, host and port only); while an install runs, its progress words.
`POST /v1/search-sites/prowlarr-install` is the panel's Install Prowlarr (winget, then the setup: Windows asks for
permission once), for a manager's device on this PC only and on Windows only, run in the background (202); a
failed one says "Couldn't install it automatically." with the window's Get Prowlarr link.

Logs: the device's id and the names of the fields, never an address, key, word or group.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, Protocol
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.i18n import N_, t
from app.indexers import (
    ApibayIndexer,
    BitsearchIndexer,
    EztvIndexer,
    IndexerError,
    ProwlarrIndexer,
    YtsIndexer,
)
from app.models import ProwlarrState, ProwlarrStatus, Settings
from app.services.phone.pc_settings import _Jobs, here_only, on_windows, windows_only
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    manager_only,
)
from app.services.prowlarr_setup import (
    INSTALL_FAILED_TEXT,
    INSTALLING_TEXT,
    NO_OFFER_TEXT,
    NOTHING_TO_GO_BACK_TEXT,
    host_port,
    prowlarr_words,
)
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

# The built-in sites, in search order (as the Settings window lists them).
BUILT_IN_SITES: tuple[tuple[str, str], ...] = tuple(
    (cls.name, cls.label) for cls in (ApibayIndexer, EztvIndexer, BitsearchIndexer, YtsIndexer)
)
RESTING_TEXT = N_("Didn't answer. Tried again in {minutes} min.")
_SITE_IDS = frozenset(name for name, _label in BUILT_IN_SITES)
_KNOWN = _SITE_IDS | {ProwlarrIndexer.name}
_LISTS = {
    "skip_words": "excluded_keywords",
    "preferred_groups": "preferred_groups",
    "blocked_groups": "blocked_groups",
}
_FIELDS = frozenset({"sites", "prowlarr", *_LISTS})
_SHOWN = frozenset({"learned_groups"})  # in the answer only: sent back, it changes nothing
_PROWLARR_FIELDS = frozenset({"on", "url", "api_key"})
_PROWLARR_SHOWN = frozenset({"has_key", "use_own"})

ADDRESS_TEXT = N_("That isn't a full address like http://192.168.1.10:9696, so check it.")
LIST_TEXT = N_("AirGrabber couldn't use that list, so check it and try again.")
UNUSABLE_TEXT = N_("AirGrabber couldn't use that setting, so try another one.")


class ProwlarrTest(Protocol):
    """`TorrentSearchService.test_prowlarr`."""

    async def test_prowlarr(self, url: str | None = None, api_key: str | None = None) -> str: ...


class _Refused(Exception):
    def __init__(self, reply: Reply, kind: str) -> None:
        super().__init__(kind)
        self.reply = reply
        self.kind = kind


def _bad(kind: str, text: str | None = None) -> _Refused:
    reply = error_reply(400, "bad_request", t(text)) if text is not None else bad_request()
    return _Refused(reply, kind)


def disabled_indexers(
    sites: dict[str, bool], *, use_prowlarr: bool, unknown: tuple[str, ...]
) -> tuple[str, ...]:
    """What `Settings.disabled_indexers` stores (the Settings window's own rule): the unticked
    built-in sites in search order, `prowlarr` when it is off, then the ids this version
    doesn't know."""
    off = [name for name, _label in BUILT_IN_SITES if not sites[name]]
    if not use_prowlarr:
        off.append(ProwlarrIndexer.name)
    return (*off, *unknown)


def _same_address(url: str, stored: str) -> bool | None:
    """Whether `url` is the stored address once both are written as the settings write them
    (None: `url` isn't an address at all; the model refuses it later)."""
    try:
        written = Settings.model_validate({"prowlarr_url": url}).prowlarr_url
    except ValidationError:
        return None
    return written == stored


class ProwlarrPanel(Protocol):
    """ProwlarrSetupService as the panel uses it."""

    @property
    def offered(self) -> bool: ...

    async def status(self) -> ProwlarrStatus: ...

    async def install(self, progress: Callable[[str], None] | None = None) -> bool: ...

    async def use_own(self) -> bool: ...

    async def use_old(self) -> bool: ...

    def own_problem(self) -> str: ...

    @property
    def install_problem(self) -> str: ...


def _open_url(address: str) -> str | None:
    """"Open Prowlarr"'s address: its scheme, host and port only (never a user or a password)."""
    try:
        scheme = urlsplit(address.strip()).scheme
    except ValueError:
        return None
    where = host_port(address)
    return f"{scheme}://{where}" if scheme in ("http", "https") and where else None


class PhoneSearchSites:
    def __init__(
        self,
        settings: SettingsService,
        search: ProwlarrTest,
        prowlarr: ProwlarrPanel | None = None,
        *,
        windows: Callable[[], bool] = on_windows,
        resting: Callable[[], Mapping[str, int]] = dict,
    ) -> None:
        """`prowlarr`: the panel's status and Install (ProwlarrSetupService; None: no panel). `resting`: the sites
        that didn't answer, by name, with the minutes until each is asked again (`note` beside its switch)."""
        self._settings = settings
        self._search = search
        self._prowlarr = prowlarr
        self._windows = windows
        self._resting = resting
        self._installing: str | None = None  # an install's progress words while it runs
        self._install_failed = False
        self.jobs = _Jobs()

    def routes(self) -> dict[tuple[str, str], Handler]:
        routes: dict[tuple[str, str], Handler] = {
            ("GET", "/v1/search-sites"): self._read,
            ("PATCH", "/v1/search-sites"): manager_only(self._change),
            ("POST", "/v1/search-sites/prowlarr-test"): manager_only(self._test),
        }
        if self._prowlarr is not None:
            routes[("GET", "/v1/search-sites/prowlarr-status")] = self._panel
            routes[("POST", "/v1/search-sites/prowlarr-install")] = here_only(
                windows_only(self._install, self._windows)
            )
            routes[("POST", "/v1/search-sites/prowlarr-use-own")] = manager_only(self._use_own)
            routes[("POST", "/v1/search-sites/prowlarr-use-old")] = manager_only(self._use_old)
        return routes

    # -- Prowlarr's panel ------------------------------------------------------------------------

    async def _panel_body(self) -> dict[str, Any]:
        assert self._prowlarr is not None
        if self._installing is not None:
            return {
                "state": "installing",
                "text": self._installing,
                "tone": "muted",
                "open_button": False,
                "install_button": False,
                "open_url": None,
                "install_failed": False,
                "built_in": False,
                "progress": None,
                "use_own": False,
                "use_old": False,
            }
        status = await self._prowlarr.status()
        words = prowlarr_words(status)
        if self._install_failed and status.state is ProwlarrState.NOT_INSTALLED:
            # An Install that said at once why nothing would start (`install_problem`) says that.
            text, tone, install = self._prowlarr.install_problem or t(INSTALL_FAILED_TEXT), "warn", True
        else:
            # The offer below, for an app that doesn't know `use_own` (4.2.x): its "Install Prowlarr"
            # does the same (`ProwlarrSetupService._clear_dead_old`).
            text, tone = words.text, words.tone
            install = words.install_button or self._prowlarr.offered
        body = {
            "state": status.state.value,
            "text": text,
            "tone": tone,
            "open_button": words.open_button,
            # AirGrabber's own Prowlarr installs anywhere it has a build; winget only on Windows.
            "install_button": install and (self._windows() or status.built_in_possible),
            "open_url": _open_url(status.address) if words.open_button else None,
            # The window's "Get Prowlarr" link (prowlarr.com) after a failed install.
            "install_failed": self._install_failed and status.state is ProwlarrState.NOT_INSTALLED,
            # Added 2026-12-09 (contract part 40): the Prowlarr is AirGrabber's own, and while it
            # is fetched (state "getting") how far the download is (0 to 1; null when not known).
            "built_in": status.built_in,
            "progress": status.fraction,
            # Added 2026-12-28: the other Prowlarr on this PC isn't answering (every try refused for
            # about five minutes, or no good answer for an hour), so "Use AirGrabber's own"
            # (POST …/prowlarr-use-own) is offered.
            "use_own": self._prowlarr.offered,
            # Added 2026-12-28: AirGrabber switched to its own, by itself after a day without an
            # answer (the same sentence as its notice, `prowlarr_setup.AUTO_TOLD_TEXT`) or on the
            # person's click: POST …/prowlarr-use-old brings the old address and key back.
            "use_old": status.use_old,
        }
        if status.use_old:
            # Added 2026-12-29: the true sentence beside "Use the old one again" (translated; absent without `use_old`).
            body["use_old_note"] = status.use_old_note
        return body

    async def _panel(self, request: Request) -> Reply:
        return Reply(200, await self._panel_body())

    async def _use_own(self, request: Request) -> Reply:
        """The offer's click: this PC uses AirGrabber's own Prowlarr (202 and the panel's answer),
        or 409 `no_offer` when the other one answers again or was never offered."""
        assert self._prowlarr is not None
        device = request.phone.id if request.phone is not None else "?"
        if not await self._prowlarr.use_own():
            log.info("Prowlarr: no offer to take up (device %s)", device)
            # Said as it is: this PC can't run AirGrabber's own (no build, or its work goes to another computer),
            # else the other one answers again.
            return error_reply(409, "no_offer", self._prowlarr.own_problem() or t(NO_OFFER_TEXT))
        log.info("Prowlarr: AirGrabber's own chosen from device %s", device)
        return Reply(202, await self._panel_body())

    async def _use_old(self, request: Request) -> Reply:
        """"Use the old one again": 202 and the panel's answer, or 409 `no_offer` when AirGrabber
        did not switch to its own (or it was already put back)."""
        assert self._prowlarr is not None
        device = request.phone.id if request.phone is not None else "?"
        if not await self._prowlarr.use_old():
            log.info("Prowlarr: nothing to go back to (device %s)", device)
            return error_reply(409, "no_offer", t(NOTHING_TO_GO_BACK_TEXT))
        log.info("Prowlarr: the old one chosen again from device %s", device)
        return Reply(202, await self._panel_body())

    async def _install(self, request: Request) -> Reply:
        if self._installing is None:
            self._installing = t(INSTALLING_TEXT)
            self._install_failed = False
            self.jobs.start(self._run_install(), "prowlarr-install")
            device = request.phone.id if request.phone is not None else "?"
            log.info("Prowlarr: install started from device %s", device)
        return Reply(202, await self._panel_body())

    async def _run_install(self) -> None:
        assert self._prowlarr is not None

        def progress(text: str) -> None:
            self._installing = text

        installed = False
        try:
            installed = await self._prowlarr.install(progress)
        finally:
            self._installing = None
            self._install_failed = not installed
        log.info("Prowlarr: install from a device %s", "done" if installed else "failed")

    # -- the page --------------------------------------------------------------------------------

    def _page(self) -> Reply:
        current = self._settings.current
        disabled = set(current.disabled_indexers)
        resting = self._resting()
        return Reply(
            200,
            {
                "sites": [
                    {"id": name, "name": label, "on": name not in disabled}
                    | ({"note": t(RESTING_TEXT, minutes=resting[name])} if name in resting and name not in disabled else {})
                    for name, label in BUILT_IN_SITES
                ],
                "prowlarr": {
                    "on": ProwlarrIndexer.name not in disabled,
                    "url": current.prowlarr_url,
                    "has_key": bool(current.prowlarr_api_key.get_secret_value()),
                    "use_own": self._prowlarr is not None and self._prowlarr.offered,
                },
                "skip_words": list(current.excluded_keywords),
                "preferred_groups": list(current.preferred_groups),
                "blocked_groups": list(current.blocked_groups),
                "learned_groups": list(current.learned_groups),
            },
        )

    async def _read(self, request: Request) -> Reply:
        return self._page()

    # -- changing --------------------------------------------------------------------------------

    async def _change(self, request: Request) -> Reply:
        device = request.phone.id if request.phone is not None else "?"
        try:
            changes = self._checked(request.body)
        except _Refused as refused:
            log.info(
                "A device's search sites change was refused (%s): device %s", refused.kind, device
            )
            return refused.reply
        if changes:
            try:
                await self._settings.update(**changes)
            except ValidationError as exc:  # checked above; another change came in between
                log.info(
                    "A device's search sites change didn't validate: device %s, %d error(s)",
                    device,
                    exc.error_count(),
                )
                return error_reply(400, "bad_request", t(UNUSABLE_TEXT))
            log.info("Device %s changed search sites: %s", device, ", ".join(sorted(changes)))
        return self._page()

    def _checked(self, body: dict[str, Any]) -> dict[str, Any]:
        """The body as `SettingsService.update` takes it, each field checked, then all of them
        through the Settings model, as `update` will."""
        unknown = body.keys() - _FIELDS - _SHOWN
        if unknown:
            raise _bad(f"{len(unknown)} unknown field(s)")
        current = self._settings.current
        changes: dict[str, Any] = {}
        disabled = set(current.disabled_indexers)
        sites = {name: name not in disabled for name, _label in BUILT_IN_SITES}
        use_prowlarr = ProwlarrIndexer.name not in disabled
        switched = False
        if "sites" in body:
            wanted = body["sites"]
            if not isinstance(wanted, dict):
                raise _bad("sites not an object")
            for name, on in wanted.items():
                if name not in _SITE_IDS:
                    raise _bad("an unknown site")
                if not isinstance(on, bool):
                    raise _bad("a site not true or false")
                sites[name] = on
            switched = True
        if "prowlarr" in body:
            prowlarr = body["prowlarr"]
            if not isinstance(prowlarr, dict):
                raise _bad("prowlarr not an object")
            extra = prowlarr.keys() - _PROWLARR_FIELDS - _PROWLARR_SHOWN
            if extra:
                raise _bad(f"{len(extra)} unknown field(s) in prowlarr")
            if "on" in prowlarr:
                if not isinstance(prowlarr["on"], bool):
                    raise _bad("prowlarr.on not true or false")
                use_prowlarr = prowlarr["on"]
                switched = True
            for field, name in (("url", "prowlarr_url"), ("api_key", "prowlarr_api_key")):
                if field in prowlarr:
                    if not isinstance(prowlarr[field], str):
                        raise _bad(f"prowlarr.{field} not a text")
                    changes[name] = prowlarr[field].strip()
        if "prowlarr_url" in changes and "prowlarr_api_key" not in changes:
            if _same_address(changes["prowlarr_url"], current.prowlarr_url) is False:
                changes["prowlarr_api_key"] = ""  # the stored key never follows a new address
        if switched:
            unknown_ids = tuple(n for n in current.disabled_indexers if n not in _KNOWN)
            changes["disabled_indexers"] = disabled_indexers(
                sites, use_prowlarr=use_prowlarr, unknown=unknown_ids
            )
        for field, name in _LISTS.items():
            if field in body:
                words = body[field]
                if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
                    raise _bad(f"{field} not a list of texts", LIST_TEXT)
                changes[name] = ", ".join(words)
        if not changes:
            return changes
        try:
            Settings.model_validate({**current.model_dump(), **changes})
        except ValidationError as exc:
            fields = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            text = ADDRESS_TEXT if "prowlarr_url" in fields else UNUSABLE_TEXT
            raise _bad(f"{exc.error_count()} invalid field(s)", text) from None
        return changes

    # -- testing ---------------------------------------------------------------------------------

    async def _test(self, request: Request) -> Reply:
        """Prowlarr's Test connection: the address and key sent (the stored ones for those not
        sent), nothing stored."""
        body = request.body
        current = self._settings.current
        url = body.get("url", current.prowlarr_url)
        if not isinstance(url, str):
            return bad_request()
        stored = current.prowlarr_api_key.get_secret_value()
        # The stored key goes only to the stored address.
        fallback = stored if _same_address(url, current.prowlarr_url) is True else ""
        key = body.get("api_key", fallback)
        if not isinstance(key, str):
            return bad_request()
        try:
            form = Settings.model_validate(
                {**current.model_dump(), "prowlarr_url": url, "prowlarr_api_key": key}
            )
        except ValidationError:
            return Reply(200, {"ok": False, "message": t(ADDRESS_TEXT)})
        try:
            answer = await self._search.test_prowlarr(
                form.prowlarr_url, form.prowlarr_api_key.get_secret_value()
            )
        except IndexerError as exc:
            log.info("Prowlarr test from a device failed (%s)", type(exc).__name__)
            return Reply(200, {"ok": False, "message": str(exc)})
        return Reply(200, {"ok": True, "message": answer})
