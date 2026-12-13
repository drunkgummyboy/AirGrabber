"""Automatic setup of a Prowlarr on this PC: connect to it, then add a few public sites to it once.

Connecting: when Settings has no Prowlarr yet, read the config.xml in Prowlarr's installer data
folder, wait for Prowlarr to answer, check the key, and save its URL and key in Settings.

Adding sites: once per Prowlarr and per list (`CURATED_SET`), and only for the Prowlarr on this PC
(never one on a NAS the user typed in), add the curated public sites in `CURATED` that it lacks.
Prowlarr tests every site before saving it, so sites that are blocked on this network are simply
not added; a site whose first address is dead (`MIRRORS`) is tried on each of its mirrors. A
Prowlarr seeded with an older list gets the new sites once and loses the sites we added and then
dropped (`RETIRED`: only one that still looks exactly as we added it); everything else (indexers,
app profiles, proxies and tags) is never changed or deleted. A run that could not finish (Prowlarr
gone, key rejected, site definitions not downloaded yet) is tried again.

For Settings: `status` tells where AirGrabber stands with Prowlarr, and `install` brings one: its
own (app/services/builtin_prowlarr.py: switched on and waited for) when this system has a build,
else winget's (no console window; Windows asks for permission once); then it connects as above.
The Prowlarr an installer put on this PC is read first; AirGrabber's own is the one found when
there is none (`attach_builtin`).

Secret hygiene: the API key travels only in the `X-Api-Key` header. Logs name API paths, status
codes and site names: never a URL, the key, a request or response body, or an httpx error text.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from app.i18n import N_, t, tn
from app.models import ProwlarrSetupResult, ProwlarrState, ProwlarrStatus
from app.services.settings import SettingsService

if TYPE_CHECKING:
    from app.services.builtin_prowlarr import BuiltInStatus

log = logging.getLogger(__name__)

# Where the Prowlarr installer (winget or the setup program, tray or service) keeps its data.
# Portable copies started with -data=<folder> are not looked for.
CONFIG_PATH = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "Prowlarr" / "config.xml"

# The public sites added to a Prowlarr on this PC: (definitionName as Prowlarr offers it,
# priority 1-50 where lower is preferred), best first.
# Chosen 2026-12-12 from a probe of every public site from a Dutch connection (several tries, minutes
# apart): they answer with films and series without Cloudflare's challenge or FlareSolverr.
CURATED: tuple[tuple[str, int], ...] = (
    ("Knaben", 10),
    ("TorrentsCSV", 12),
    ("limetorrents", 15),
    ("kickasstorrents-ws", 20),
    ("nyaasi", 30),
)
# Which list a Prowlarr was seeded with (`Settings.prowlarr_seeded_set`); raise it when CURATED or
# RETIRED changes so the Prowlarrs seeded before get the change once.
CURATED_SET = 2
# Sites the first list held and this one dropped (Cloudflare blocks one; the other is a feed that
# cannot be searched): (definition, the priority we gave it, only in AirGrabber's own Prowlarr).
# One goes only when it still looks as we added it: that priority, no tags, no address of its own.
# showRSS's 25 is also what Prowlarr's page gives a site a person adds, so it is only taken out of
# AirGrabber's own Prowlarr, where nobody installed anything; TorrentDownload's 20 is nobody's default.
RETIRED: tuple[tuple[str, int, bool], ...] = (
    ("torrentdownload", 20, False),
    ("showrss", 25, True),
)
# Definitions whose first address is dead from here: the mirrors to try, in order, as `baseUrl`
# (each must also be one the definition offers), then the definition's own first address.
MIRRORS: dict[str, tuple[str, ...]] = {
    "kickasstorrents-ws": (
        "https://kickasstorrents.bz/",
        "https://kkickass.com/",
        "https://kkat.net/",
    ),
}

_MAX_CONFIG_BYTES = 64 * 1024
_DEFAULT_PORT = 9696
_API_KEY = re.compile(r"[0-9a-fA-F]{32}")
_LOOPBACK = "127.0.0.1"
# Binds that answer on loopback. 127.0.0.1 rather than localhost: on Windows "localhost" tries
# ::1 first, which costs 2-4 s when Prowlarr listens on IPv4 only or not at all.
_LOOPBACK_BINDS = frozenset({"", "*", "0.0.0.0", "::", "[::]", "127.0.0.1", "localhost"})

_PING_PATH = "/ping"
_STATUS_PATH = "/api/v1/system/status"
_APP_PROFILE_PATH = "/api/v1/appprofile"
_INDEXER_PATH = "/api/v1/indexer"
_INDEXER_STATUS_PATH = "/api/v1/indexerstatus"
_SCHEMA_PATH = "/api/v1/indexer/schema"

_PING_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
_PING_INTERVAL_S = 1.0
_PING_BUDGET_S = 60.0  # covers Prowlarr's first start right after it was installed
_SCHEMA_TIMEOUT = httpx.Timeout(60.0, connect=5.0)  # ~660 definitions, ~6 MB
_ADD_TIMEOUT = httpx.Timeout(90.0, connect=5.0)  # Prowlarr tests the site before saving it

_INSTALL_BUDGET_S = 90.0  # after winget: Prowlarr's service writes config.xml, then starts
_BUILTIN_BUDGET_S = 900.0  # AirGrabber's own Prowlarr: a ~100 MB download, then its first start
_SETTLE_S = 3.0  # after switching it on, a stale "failed" from before is not the answer yet

# `winget install` for Prowlarr's official installer (a Windows service, data in ProgramData).
# `--source winget`: only winget's own catalogue (a failing Microsoft Store source would make
# winget ask which source to use instead of installing).
WINGET_COMMAND = (
    "install",
    "--id",
    "TeamProwlarr.Prowlarr",
    "--exact",
    "--source",
    "winget",
    "--silent",
    "--accept-package-agreements",
    "--accept-source-agreements",
)
# Progress texts, reported through t().
INSTALLING_TEXT = N_("Installing… Windows may ask for permission")
SETTING_UP_TEXT = N_("Setting up Prowlarr…")
INSTALL_FAILED_TEXT = N_("Couldn't install it automatically.")
GETTING_TEXT = N_("Getting Prowlarr ready…")
STARTING_TEXT = N_("Prowlarr is starting…")

# -- Settings' words (the window's Prowlarr panel, app/ui/prowlarr_panel.py, and the desktop app's
# Quality & sources, app/services/phone/search_sites.py) -------------------------------------------

ProwlarrTone = Literal["ok", "warn", "muted"]


@dataclass(frozen=True, slots=True)
class ProwlarrWords:
    """The panel's status line and which controls go with it: "Open Prowlarr", "Install Prowlarr"."""

    text: str
    tone: ProwlarrTone
    open_button: bool = False
    install_button: bool = False


def site_count(sites: int) -> str:
    return tn("{n} site", "{n} sites", sites)


def host_port(url: str) -> str:
    """The 'host:port' part of `url`, never a user name or password in it."""
    try:
        netloc = urlsplit(url.strip()).netloc
    except ValueError:
        return ""
    return netloc.rpartition("@")[2]


def prowlarr_words(status: ProwlarrStatus) -> ProwlarrWords:
    """The status line for `status` (ProwlarrSetupService.status)."""
    can_open = bool(status.address)
    state = status.state
    if state is ProwlarrState.GETTING:
        text = t(GETTING_TEXT)
        if status.fraction is not None:
            text += f" {round(status.fraction * 100)}%"
        return ProwlarrWords(text, "muted")
    if state is ProwlarrState.CONNECTED_LOCAL:
        total, failing = status.sites, status.sites_failing or 0
        none_work = bool(total) and failing >= (total or 0)
        if none_work:  # every site it has is being left out: a ✓ would say the opposite
            text = t("⚠ Prowlarr is built in") if status.built_in else t("⚠ Connected to Prowlarr on this PC")
        else:
            text = t("✓ Prowlarr is built in") if status.built_in else t("✓ Connected to Prowlarr on this PC")
        if total is not None:
            if failing and total:
                text += " · " + t(
                    "{working} of {total} sites working", working=max(total - failing, 0), total=total
                )
            else:
                text += f" · {site_count(total)}"
        if status.retrying:
            text += " · " + t("retrying")
        return ProwlarrWords(text, "warn" if none_work else "ok", open_button=can_open)
    if state is ProwlarrState.CONNECTED_REMOTE:
        return ProwlarrWords(
            t("✓ Connected to Prowlarr at {address}", address=host_port(status.address)),
            "ok",
            open_button=can_open,
        )
    if state is ProwlarrState.NOT_RUNNING and status.built_in:
        if status.note:
            return ProwlarrWords(status.note, "warn")
        return ProwlarrWords(t(STARTING_TEXT), "muted")
    if state is ProwlarrState.NOT_RUNNING:
        return ProwlarrWords(
            t(
                "Prowlarr is installed but isn't answering. "
                "Restart your PC, or open it from the Start menu."
            ),
            "warn",
            open_button=can_open,
        )
    if state is ProwlarrState.NOT_INSTALLED:
        return ProwlarrWords(t("Prowlarr isn't installed"), "warn", install_button=True)
    return ProwlarrWords(t("Not connected"), "warn", open_button=can_open)

_SEARCHED_CATEGORIES = frozenset({2000, 5000})  # Movies and TV: all AirGrabber ever asks for
_NEW_APP_PROFILE: dict[str, JsonValue] = {
    "name": "AirGrabber",
    "enableRss": True,
    "enableAutomaticSearch": True,
    "enableInteractiveSearch": True,
    "minimumSeeders": 1,
}
_IDENTIFIER = re.compile(r"[\w.\[\]]{1,80}")

class BuiltInSide(Protocol):
    """AirGrabber's own Prowlarr (BuiltInProwlarr) as the setup uses it."""

    @property
    def config_path(self) -> Path: ...

    @property
    def available(self) -> bool: ...

    def wanted(self) -> bool: ...

    def status(self) -> BuiltInStatus: ...

    def trusts(self, url: str) -> bool: ...

    async def enable(self) -> None: ...


Sleep = Callable[[float], Awaitable[None]]
# Runs winget with these arguments: True when it exited with 0 (tests pass a fake).
WingetRunner = Callable[[Sequence[str]], Awaitable[bool]]
WireT = TypeVar("WireT", bound="_Wire")


# --- config.xml -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LocalProwlarr:
    """Where the Prowlarr on this PC answers, as its config.xml says."""

    base_url: str  # "http://host:port[/url base]", in the form Settings.prowlarr_url stores
    api_key: str = field(repr=False)


def parse_config(text: str) -> LocalProwlarr | None:
    """The address and key in a Prowlarr config.xml; None when the file is not usable.

    Prowlarr always listens on http at <Port> (https is only added with a certificate), so the
    SSL settings are ignored. Wildcard and loopback binds become 127.0.0.1. Raises nothing.
    """
    if "<!doctype" in text.casefold():  # no DTDs, so no entity expansion
        return None
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return None
    if root.tag != "Config":
        return None

    def value(tag: str) -> str:
        return (root.findtext(tag) or "").strip()

    key = value("ApiKey")
    if not _API_KEY.fullmatch(key):
        return None
    port_text = value("Port") or str(_DEFAULT_PORT)
    if not (port_text.isascii() and port_text.isdigit()):
        return None
    port = int(port_text)
    if not 1 <= port <= 65535:
        return None
    url_base = value("UrlBase").strip("/")
    prefix = f"/{url_base}" if url_base else ""
    return LocalProwlarr(f"http://{_host(value('BindAddress') or '*')}:{port}{prefix}", key)


def _host(bind: str) -> str:
    """The host to reach a Prowlarr bound to `bind` (a BindAddress value) from this PC."""
    if bind.casefold() in _LOOPBACK_BINDS:
        return _LOOPBACK
    try:
        address = ipaddress.ip_address(bind.strip("[]"))
    except ValueError:
        return _LOOPBACK
    if address.is_unspecified:
        return _LOOPBACK
    if isinstance(address, ipaddress.IPv6Address):
        return _LOOPBACK if address.scope_id else f"[{address}]"
    return str(address)


def read_local_config(path: Path) -> LocalProwlarr | None:
    """`parse_config` for the file at `path`; None when it is missing or too big. Raises nothing."""
    try:
        with path.open("rb") as file:
            data = file.read(_MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        log.debug("No Prowlarr config on this PC (%s)", type(exc).__name__)
        return None
    if len(data) > _MAX_CONFIG_BYTES:
        log.debug("Ignoring the Prowlarr config on this PC: over %d bytes", _MAX_CONFIG_BYTES)
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = ""
    local = parse_config(text)
    if local is None:
        log.debug("Ignoring the Prowlarr config on this PC: not usable")
    return local


def on_this_pc(url: str, local: LocalProwlarr | None = None) -> bool:
    """Whether the Prowlarr at `url` (a Settings.prowlarr_url) runs on this PC: the address its
    config.xml gives (`local`), or a loopback host such as localhost or 127.0.0.1."""
    if local is not None and url.strip().rstrip("/") == local.base_url:
        return True
    try:
        host = urlsplit(url.strip()).hostname
    except ValueError:
        return False
    if not host:
        return False
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# --- winget -----------------------------------------------------------------------------------


async def run_winget(arguments: Sequence[str]) -> bool:
    """Run winget with `arguments` without a console window. True when it exits with 0; False
    (logged with the exit code only) when winget is missing, cannot start or fails. Cancelling
    kills winget."""
    winget = shutil.which("winget")
    if sys.platform != "win32" or winget is None:
        log.info("Prowlarr install skipped: winget is not available")
        return False
    try:
        process = await asyncio.create_subprocess_exec(
            winget,
            *arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        log.info("Prowlarr install failed: winget could not start (%s)", type(exc).__name__)
        return False
    try:
        await process.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    if process.returncode != 0:
        log.info("Prowlarr install failed: winget exit code %s", process.returncode)
        return False
    return True


# --- Prowlarr payloads ------------------------------------------------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class _AppProfile(_Wire):
    id: int = Field(gt=0)


class _IndexerSwitch(_Wire):
    enable: bool = False  # Prowlarr asks this site in searches


class _IndexerFailure(_Wire):
    """A site Prowlarr has had failures from (GET /api/v1/indexerstatus): while `disabledTill` is
    ahead it isn't asked."""

    indexer_id: int = Field(alias="indexerId")
    disabled_till: datetime | None = Field(default=None, alias="disabledTill")

class _Category(_Wire):
    id: int


class _Capabilities(_Wire):
    categories: tuple[_Category, ...] = ()  # top-level categories; sub-categories are ignored
    tv_search_params: tuple[str, ...] = Field(default=(), alias="tvSearchParams")
    movie_search_params: tuple[str, ...] = Field(default=(), alias="movieSearchParams")


class _Field(_Wire):
    name: str
    type: str | None = None
    value: JsonValue = None


class _Indexer(_Wire):
    """One site of the Prowlarr's own list (GET /api/v1/indexer)."""

    id: int | None = None
    name: str | None = None
    definition_name: str | None = Field(default=None, alias="definitionName")
    enable: bool = False
    priority: int | None = None
    tags: tuple[object, ...] = ()
    settings: tuple[_Field, ...] = Field(default=(), alias="fields")

    @property
    def own_address(self) -> bool:
        """Whether it was given an address of its own (`baseUrl`)."""
        return any(
            setting.name == "baseUrl" and isinstance(setting.value, str) and setting.value.strip()
            for setting in self.settings
        )


class _SchemaEntry(_Wire):
    """One addable indexer from GET /api/v1/indexer/schema (only what adding one needs)."""

    name: str = Field(min_length=1)
    definition_name: str = Field(alias="definitionName", min_length=1)
    implementation: str = Field(min_length=1)
    config_contract: str = Field(alias="configContract", min_length=1)
    protocol: str = ""
    privacy: str = ""
    capabilities: _Capabilities = _Capabilities()
    settings: tuple[_Field, ...] = Field(default=(), alias="fields")
    indexer_urls: tuple[str, ...] = Field(default=(), alias="indexerUrls")

    @property
    def suitable(self) -> bool:
        """A public torrent site AirGrabber can ask for TV or movies: its categories cover them, or
        (TorrentsCSV lists everything as "Other") it takes a plain TV / movie search, which
        `ProwlarrIndexer` then asks without categories."""
        categories = {category.id for category in self.capabilities.categories}
        searches = bool(
            self.capabilities.tv_search_params or self.capabilities.movie_search_params
        )
        return (
            self.protocol.casefold() == "torrent"
            and self.privacy.casefold() == "public"
            and (bool(categories & _SEARCHED_CATEGORIES) or searches)
        )

    def payload(
        self, profile_id: int, priority: int, base_url: str | None = None
    ) -> dict[str, JsonValue]:
        """The new indexer as the web UI would send it. Fields keep the definition's defaults
        (baseUrl stays empty, so the site follows future domain changes, unless `base_url` picks
        a mirror); info texts are left out. `enable` makes Prowlarr test the site before saving it."""
        return {
            "name": self.name,
            "definitionName": self.definition_name,
            "implementation": self.implementation,
            "configContract": self.config_contract,
            "protocol": self.protocol,
            "enable": True,
            "appProfileId": profile_id,
            "priority": priority,
            "tags": [],
            "fields": [
                {
                    "name": setting.name,
                    "value": base_url
                    if base_url is not None and setting.name == "baseUrl"
                    else setting.value,
                }
                for setting in self.settings
                if setting.type != "info"
            ],
        }


class _Outcome(Enum):
    ADDED = "added"
    SKIPPED = "skipped"  # Prowlarr refused this one site; final
    TEST_FAILED = "test_failed"  # its test failed (blocked, unreachable): another mirror may work
    STOPPED = "stopped"  # Prowlarr itself failed; the run is incomplete


@dataclass(frozen=True, slots=True)
class _Schema:
    entries: dict[str, dict[str, object]]  # case-folded definitionName -> raw entry
    has_definitions: bool  # the downloaded (Cardigann) site definitions are present


# --- the service ------------------------------------------------------------------------------


class ProwlarrSetupService:
    """Connects AirGrabber to a Prowlarr on this PC and adds the curated public sites to it once."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        settings: SettingsService,
        *,
        config_path: Path | None = None,
        sleep: Sleep = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        winget: WingetRunner = run_winget,
    ) -> None:
        """`config_path` defaults to `CONFIG_PATH`; `sleep` and `clock` pace the wait for
        Prowlarr to come up; `winget` runs winget for `install` (tests pass fakes)."""
        self._http = http
        self._settings = settings
        self._config_path = CONFIG_PATH if config_path is None else config_path
        self._sleep = sleep
        self._clock = clock
        self._winget = winget
        self._lock = asyncio.Lock()
        self._builtin: BuiltInSide | None = None
        self._unfinished = False  # the last run left sites to add: it is asked again

    def attach_builtin(self, builtin: BuiltInSide) -> None:
        """AirGrabber's own Prowlarr: its config.xml is read when no installed Prowlarr has one."""
        self._builtin = builtin

    async def _read_local(self) -> tuple[LocalProwlarr | None, LocalProwlarr | None]:
        """(the Prowlarr this PC found: an installed one first, else AirGrabber's own; AirGrabber's
        own, when it has a config)."""
        installed = await asyncio.to_thread(read_local_config, self._config_path)
        ours = None
        if self._builtin is not None:
            ours = await asyncio.to_thread(read_local_config, self._builtin.config_path)
        return (installed or ours), ours

    async def run(self) -> ProwlarrSetupResult:
        """Connect to the Prowlarr on this PC when none is configured, then add the curated
        sites to it unless that was done before. Problems with the network or Prowlarr are
        logged, never raised."""
        async with self._lock:
            return await self._run()

    async def _run(self) -> ProwlarrSetupResult:
        current = self._settings.current
        url = current.prowlarr_url
        key = current.prowlarr_api_key.get_secret_value()
        configured = bool(url or key)
        if configured and (not (url and key) or self._seeded(url)):
            return ProwlarrSetupResult()
        local, ours = await self._read_local()
        if local is None:
            return ProwlarrSetupResult()
        connected = False
        if not configured:
            if not await self._connect(local):
                self._unfinished = True
                return ProwlarrSetupResult(unfinished=True)
            connected = True
            url, key = local.base_url, local.api_key
        elif url != local.base_url:
            return ProwlarrSetupResult()  # a Prowlarr elsewhere is the user's to set up
        elif not await self._is_prowlarr(url, key):
            self._unfinished = True
            return ProwlarrSetupResult(unfinished=True)
        if self._seeded(url):
            self._unfinished = False
            return ProwlarrSetupResult(connected=connected)
        its_own = ours is not None and url.strip().rstrip("/") == ours.base_url
        added, complete = await self._add_sites(url, key, its_own=its_own)
        self._unfinished = not complete
        if complete:
            await self._settings.update(
                prowlarr_seeded_url=url, prowlarr_seeded_set=CURATED_SET
            )
            log.info("Prowlarr setup: public sites done for the Prowlarr on this PC")
        else:
            log.info("Prowlarr setup: adding public sites is unfinished; trying again later")
        return ProwlarrSetupResult(connected=connected, added=added, unfinished=not complete)

    def _seeded(self, url: str) -> bool:
        """Whether the Prowlarr at `url` already got the current list of sites."""
        current = self._settings.current
        return current.prowlarr_seeded_url == url and current.prowlarr_seeded_set >= CURATED_SET

    # -- Settings: status and install ----------------------------------------------------------

    async def status(self) -> ProwlarrStatus:
        """Where AirGrabber stands with Prowlarr. When nothing is configured and the Prowlarr on
        this PC answers (installed or started since launch), this first connects to it and adds
        the sites, as `run` does at launch. Problems are logged, never raised."""
        local, ours = await self._read_local()
        url, key = self._connection()
        if not (url or key):
            if local is None:
                return self._without_config()
            if not await self._ping(local.base_url):
                return self._not_running(local, ours)
            await self.run()
            url, key = self._connection()
        installed = local.base_url if local is not None else ""
        if not (url and key):
            return ProwlarrStatus(state=ProwlarrState.NOT_CONNECTED, address=installed)
        if await self._is_prowlarr(url, key):
            if on_this_pc(url, local):
                sites, failing = await self._site_health(url, key)
                return ProwlarrStatus(
                    state=ProwlarrState.CONNECTED_LOCAL,
                    sites=sites,
                    sites_failing=failing,
                    retrying=self._unfinished,
                    address=url,
                    built_in=ours is not None and url.strip().rstrip("/") == ours.base_url,
                )
            return ProwlarrStatus(state=ProwlarrState.CONNECTED_REMOTE, address=url)
        if local is not None and on_this_pc(url, local) and not await self._ping(local.base_url):
            return self._not_running(local, ours)
        return ProwlarrStatus(state=ProwlarrState.NOT_CONNECTED, address=installed)

    def _without_config(self) -> ProwlarrStatus:
        """No Prowlarr has a config.xml yet: AirGrabber's own is on its way, or there is none."""
        builtin = self._builtin
        if builtin is None or not builtin.available:
            return ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED)
        if not builtin.wanted():
            return ProwlarrStatus(state=ProwlarrState.NOT_INSTALLED, built_in_possible=True)
        status = builtin.status()
        if status.state in ("failed", "blocked"):
            return ProwlarrStatus(
                state=ProwlarrState.NOT_RUNNING, built_in=True, note=status.problem
            )
        return ProwlarrStatus(
            state=ProwlarrState.GETTING, built_in=True, fraction=status.fraction
        )

    def _not_running(self, local: LocalProwlarr, ours: LocalProwlarr | None) -> ProwlarrStatus:
        """The Prowlarr on this PC (`local`) doesn't answer."""
        builtin = self._builtin
        if builtin is None or ours is None or local.base_url != ours.base_url:
            return ProwlarrStatus(state=ProwlarrState.NOT_RUNNING, address=local.base_url)
        status = builtin.status()
        if status.state in ("failed", "blocked"):
            return ProwlarrStatus(
                state=ProwlarrState.NOT_RUNNING,
                address=local.base_url,
                built_in=True,
                note=status.problem,
            )
        return ProwlarrStatus(
            state=ProwlarrState.GETTING,
            address=local.base_url,
            built_in=True,
            fraction=status.fraction,
        )

    async def install(self, progress: Callable[[str], None] | None = None) -> bool:
        """Install Prowlarr with winget (Windows asks for permission once), wait up to 90 s for it
        to answer, then connect to it and add the sites (`run`). True when Prowlarr is installed
        on this PC afterwards, even if it did not answer in time (`status` then says so); False
        when winget is missing or failed, or no Prowlarr config appeared."""

        def report(text: str) -> None:
            if progress is not None:
                progress(text)

        if self._builtin is not None and self._builtin.available:
            return await self._install_builtin(report)
        report(t(INSTALLING_TEXT))
        if not await self._winget(WINGET_COMMAND):
            return False
        report(t(SETTING_UP_TEXT))
        local, answering = await self._wait_for_install()
        if local is None:
            log.info("Prowlarr setup: winget finished, but no Prowlarr config appeared")
            return False
        if not answering:
            log.info("Prowlarr setup: installed, but Prowlarr did not answer within 90 s")
            return True
        log.info("Prowlarr setup: installed Prowlarr")
        await self.run()
        return True

    async def _install_builtin(self, report: Callable[[str], None]) -> bool:
        """Switch AirGrabber's own Prowlarr on and wait (up to 15 minutes: it is a download) until
        it answers, then connect to it and add the sites. False when it couldn't be fetched or
        started."""
        assert self._builtin is not None
        await self._builtin.enable()
        began = self._clock()
        while True:
            status = self._builtin.status()
            if status.state == "running":
                break
            waited = self._clock() - began
            if status.state in ("failed", "blocked", "unavailable") and waited > _SETTLE_S:
                log.info("Prowlarr setup: its own Prowlarr is %s", status.state)
                return False
            if waited + _PING_INTERVAL_S > _BUILTIN_BUDGET_S:
                log.info("Prowlarr setup: its own Prowlarr did not come up within 15 minutes")
                return False
            if status.state == "getting":
                text = t(GETTING_TEXT)
                if status.fraction is not None:
                    text += f" {round(status.fraction * 100)}%"
            else:
                text = t(SETTING_UP_TEXT)
            report(text)
            await self._sleep(_PING_INTERVAL_S)
        report(t(SETTING_UP_TEXT))
        await self.run()
        log.info("Prowlarr setup: its own Prowlarr is ready")
        return True

    def _connection(self) -> tuple[str, str]:
        current = self._settings.current
        return current.prowlarr_url, current.prowlarr_api_key.get_secret_value()

    async def _wait_for_install(self) -> tuple[LocalProwlarr | None, bool]:
        """Poll every second, for up to 90 s, until the new Prowlarr's config.xml is there and
        it answers: (its config, whether it answered)."""
        deadline = self._clock() + _INSTALL_BUDGET_S
        while True:
            local = await asyncio.to_thread(read_local_config, self._config_path)
            if local is not None and await self._ping(local.base_url):
                return local, True
            if self._clock() + _PING_INTERVAL_S > deadline:
                return local, False
            await self._sleep(_PING_INTERVAL_S)

    async def _site_health(self, base: str, key: str) -> tuple[int | None, int | None]:
        """(how many sites Prowlarr has switched on, how many of those it has stopped asking for
        now because they kept failing); each None when it could not be read. Read-only."""
        payload = await self._get_list(base, _INDEXER_PATH, key)
        if payload is None:
            return None, None
        enabled = {
            site.id for site in _parse_each(_Indexer, payload) if site.enable and site.id is not None
        }
        sites = sum(1 for site in _parse_each(_IndexerSwitch, payload) if site.enable)
        stopped = await self._get_list(base, _INDEXER_STATUS_PATH, key)
        if stopped is None:
            return sites, None
        now = datetime.now(UTC)
        failing = {
            status.indexer_id
            for status in _parse_each(_IndexerFailure, stopped)
            if status.disabled_till is not None and status.disabled_till > now
        }
        return sites, len(failing & enabled)

    # -- connecting --------------------------------------------------------------------------

    async def _connect(self, local: LocalProwlarr) -> bool:
        """Wait for the Prowlarr on this PC, check its key and save both in Settings."""
        if not await self._wait_until_up(local.base_url):
            log.info("Prowlarr setup: the Prowlarr on this PC did not answer; will try next launch")
            return False
        if not await self._is_prowlarr(local.base_url, local.api_key):
            return False
        current = self._settings.current
        if current.prowlarr_url or current.prowlarr_api_key.get_secret_value():
            return False  # entered in Settings meanwhile: never overwrite the user's choice
        await self._settings.update(prowlarr_url=local.base_url, prowlarr_api_key=local.api_key)
        log.info("Prowlarr setup: connected to the Prowlarr on this PC")
        return True

    async def _wait_until_up(self, base: str) -> bool:
        """Poll /ping every second until Prowlarr answers, for up to a minute."""
        deadline = self._clock() + _PING_BUDGET_S
        while True:
            if await self._ping(base):
                return True
            if self._clock() + _PING_INTERVAL_S > deadline:
                return False
            await self._sleep(_PING_INTERVAL_S)

    async def _ping(self, base: str) -> bool:
        try:  # /ping needs no key, so none is sent
            response = await self._http.get(
                base + _PING_PATH, timeout=_PING_TIMEOUT, follow_redirects=False
            )
        except (httpx.HTTPError, httpx.InvalidURL):
            return False
        payload = _json(response) if response.status_code == 200 else None
        return isinstance(payload, dict) and str(payload.get("status", "")).casefold() == "ok"

    async def _is_prowlarr(self, base: str, key: str) -> bool:
        """Whether `base` answers the status call with `key`, as Prowlarr."""
        response = await self._request("GET", base, _STATUS_PATH, key)
        if response is None:
            return False
        if response.status_code != 200:
            log.info("Prowlarr setup: %s answered HTTP %d", _STATUS_PATH, response.status_code)
            return False
        payload = _json(response)
        if isinstance(payload, dict) and payload.get("appName") == "Prowlarr":
            return True
        log.info("Prowlarr setup: %s did not answer like Prowlarr", _STATUS_PATH)
        return False

    # -- adding sites ------------------------------------------------------------------------

    async def _add_sites(
        self, base: str, key: str, *, its_own: bool = False
    ) -> tuple[tuple[str, ...], bool]:
        """Bring Prowlarr to the current list: take out the retired sites we added, then add the
        curated sites it lacks: (names added, whether the run was complete). `its_own`: it is
        AirGrabber's own Prowlarr."""
        profile_id = await self._app_profile(base, key)
        if profile_id is None:
            return (), False
        existing = await self._existing(base, key)
        if existing is None:
            return (), False
        names, definitions, sites = existing
        schema = await self._schema(base, key)
        if schema is None:
            return (), False
        added: list[str] = []
        complete = await self._retire(base, key, sites, its_own=its_own)
        for definition_name, priority in CURATED:
            raw = schema.entries.get(definition_name.casefold())
            if raw is None:
                if schema.has_definitions:
                    log.info("Prowlarr setup: %s is not offered by Prowlarr", definition_name)
                else:  # downloaded daily; missing after an offline first start
                    log.info(
                        "Prowlarr setup: %s not offered yet (site definitions not downloaded)",
                        definition_name,
                    )
                    complete = False
                continue
            try:
                entry = _SchemaEntry.model_validate(raw)
            except ValidationError:
                log.warning("Prowlarr setup: odd definition for %s; skipped", definition_name)
                continue
            if definition_name.casefold() in definitions or entry.name.casefold() in names:
                log.info("Prowlarr setup: %s is already in Prowlarr", entry.name)
                continue
            if not entry.suitable:
                log.info("Prowlarr setup: %s is no public TV/movie site; skipped", entry.name)
                continue
            outcome = await self._add_on_a_mirror(base, key, entry, profile_id, priority)
            if outcome is _Outcome.ADDED:
                added.append(entry.name)
            elif outcome is _Outcome.STOPPED:
                complete = False
                break
        log.info("Prowlarr setup: %d sites were there, %d added", len(names), len(added))
        return tuple(added), complete

    async def _retire(
        self, base: str, key: str, sites: list[_Indexer], *, its_own: bool
    ) -> bool:
        """Delete the sites of an earlier list that are no longer wanted and still look exactly as
        setup added them. False when one could not be deleted (asked again later)."""
        complete = True
        gone = 0
        for definition_name, priority, only_its_own in RETIRED:
            if only_its_own and not its_own:
                continue
            for site in sites:
                if (
                    site.id is None
                    or (site.definition_name or "").casefold() != definition_name
                    or site.priority != priority
                    or site.tags
                    or site.own_address
                ):
                    continue
                response = await self._request("DELETE", base, f"{_INDEXER_PATH}/{site.id}", key)
                if response is not None and (response.is_success or response.status_code == 404):
                    gone += 1
                    log.info("Prowlarr setup: took out %s, no longer in the list", definition_name)
                else:
                    complete = False
        if gone:
            log.info("Prowlarr setup: %d retired sites taken out", gone)
        return complete

    async def _app_profile(self, base: str, key: str) -> int | None:
        """The lowest app profile id; one is created when there is none. None on failure."""
        payload = await self._get_list(base, _APP_PROFILE_PATH, key)
        if payload is None:
            return None
        profiles = _parse_each(_AppProfile, payload)
        if profiles:
            return min(profile.id for profile in profiles)
        if payload:  # profiles we cannot read: better not to add another
            log.warning("Prowlarr setup: unexpected answer from %s", _APP_PROFILE_PATH)
            return None
        response = await self._request("POST", base, _APP_PROFILE_PATH, key, body=_NEW_APP_PROFILE)
        if response is None:
            return None
        created = _parse_each(_AppProfile, [_json(response)]) if response.is_success else []
        if not created:
            log.warning(
                "Prowlarr setup: creating an app profile failed (HTTP %d)", response.status_code
            )
            return None
        log.info("Prowlarr setup: created an app profile for the new sites")
        return created[0].id

    async def _existing(
        self, base: str, key: str
    ) -> tuple[set[str], set[str], list[_Indexer]] | None:
        """The case-folded (names, definition names) of the indexers Prowlarr already has, and
        the indexers themselves."""
        payload = await self._get_list(base, _INDEXER_PATH, key)
        if payload is None:
            return None
        indexers = _parse_each(_Indexer, payload)
        names = {indexer.name.casefold() for indexer in indexers if indexer.name}
        definitions = {
            indexer.definition_name.casefold() for indexer in indexers if indexer.definition_name
        }
        return names, definitions, indexers

    async def _schema(self, base: str, key: str) -> _Schema | None:
        payload = await self._get_list(base, _SCHEMA_PATH, key, timeout=_SCHEMA_TIMEOUT)
        if payload is None:
            return None
        entries: dict[str, dict[str, object]] = {}
        has_definitions = False
        for item in payload:
            if not isinstance(item, dict):
                continue
            definition_name = item.get("definitionName")
            if isinstance(definition_name, str) and definition_name:
                entries.setdefault(definition_name.casefold(), item)
            has_definitions = has_definitions or item.get("implementation") == "Cardigann"
        return _Schema(entries, has_definitions)

    async def _add_on_a_mirror(
        self, base: str, key: str, entry: _SchemaEntry, profile_id: int, priority: int
    ) -> _Outcome:
        """Add a site; one whose first address is dead (`MIRRORS`) is tried on each mirror the
        definition offers, then on its own first address. The first that passes Prowlarr's test
        stays."""
        offered = {url.casefold() for url in entry.indexer_urls}
        mirrors = [
            mirror
            for mirror in MIRRORS.get(entry.definition_name.casefold(), ())
            if mirror.casefold() in offered
        ]
        if not mirrors:
            outcome = await self._add(base, key, entry, profile_id, priority)
            return _Outcome.SKIPPED if outcome is _Outcome.TEST_FAILED else outcome
        outcome = await self._add(base, key, entry, profile_id, priority, mirrors[0])
        for index, mirror in enumerate([*mirrors[1:], None], start=2):
            if outcome is not _Outcome.TEST_FAILED:
                break
            log.info("Prowlarr setup: %s tried on address %d", entry.name, index)
            outcome = await self._add(base, key, entry, profile_id, priority, mirror)
        return _Outcome.SKIPPED if outcome is _Outcome.TEST_FAILED else outcome

    async def _add(
        self,
        base: str,
        key: str,
        entry: _SchemaEntry,
        profile_id: int,
        priority: int,
        mirror: str | None = None,
    ) -> _Outcome:
        response = await self._request(
            "POST",
            base,
            _INDEXER_PATH,
            key,
            body=entry.payload(profile_id, priority, mirror),
            timeout=_ADD_TIMEOUT,
        )
        if response is None:
            return _Outcome.STOPPED
        status = response.status_code
        if response.is_success:  # 201 Created
            log.info("Prowlarr setup: added %s", entry.name)
            return _Outcome.ADDED
        if status == 400:
            reason = _refusal(response)
            log.info("Prowlarr setup: %s not added (%s)", entry.name, reason)
            return _Outcome.SKIPPED if reason.startswith("rejected") else _Outcome.TEST_FAILED
        log.warning("Prowlarr setup: %s answered HTTP %d", _INDEXER_PATH, status)
        return _Outcome.STOPPED

    # -- HTTP --------------------------------------------------------------------------------

    async def _get_list(
        self,
        base: str,
        path: str,
        key: str,
        *,
        timeout: httpx.Timeout | None = None,
    ) -> list[object] | None:
        """The JSON list a successful GET answers with; None (logged) on any failure."""
        response = await self._request("GET", base, path, key, timeout=timeout)
        if response is None:
            return None
        if response.status_code != 200:
            log.warning("Prowlarr setup: %s answered HTTP %d", path, response.status_code)
            return None
        payload = _json(response)
        if not isinstance(payload, list):
            log.warning("Prowlarr setup: %s did not answer with a list", path)
            return None
        return payload

    async def _request(
        self,
        method: str,
        base: str,
        path: str,
        key: str,
        *,
        body: JsonValue = None,
        timeout: httpx.Timeout | None = None,
    ) -> httpx.Response | None:
        """One request with the key in its header; None (logged) when nothing answered.

        Redirects are not followed, so the key never travels anywhere but `base`. Nor to AirGrabber's
        own address while its process isn't confirmed to hold the port (BuiltInProwlarr.trusts).
        """
        if self._builtin is not None and not self._builtin.trusts(base):
            log.info("Prowlarr setup: %s not asked, its own Prowlarr isn't confirmed there yet", path)
            return None
        try:
            return await self._http.request(
                method,
                base + path,
                headers={"X-Api-Key": key, "Accept": "application/json"},
                json=body,
                timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
                follow_redirects=False,
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            log.warning("Prowlarr setup: no answer from %s (%s)", path, type(exc).__name__)
            return None


def _json(response: httpx.Response) -> object:
    """The response's JSON body; None when it has none."""
    try:
        payload: object = response.json()
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        return None
    return payload


def _parse_each(model: type[WireT], items: list[object]) -> list[WireT]:
    """The items that validate as `model`; the others are dropped."""
    parsed: list[WireT] = []
    for item in items:
        try:
            parsed.append(model.model_validate(item))
        except ValidationError:
            continue
    return parsed


def _refusal(response: httpx.Response) -> str:
    """Why Prowlarr refused a site, for the log. Its messages are never quoted: validation texts
    follow the Windows language and test failures can quote URLs."""
    payload = _json(response)
    items = payload if isinstance(payload, list) else []
    failures = [item for item in items if isinstance(item, dict)]
    problems = [
        f"{_identifier(item.get('errorCode'))} on {_identifier(item.get('propertyName'))}"
        for item in failures
        if item.get("errorCode")
    ]
    if problems:  # validation: a clash with an existing name, or a bad payload
        return "rejected: " + "; ".join(problems)
    if any("cloudflare" in str(item.get("errorMessage", "")).casefold() for item in failures):
        return "its test was blocked by Cloudflare"
    return "its test failed"


def _identifier(value: object) -> str:
    text = str(value) if value is not None else ""
    return text if _IDENTIFIER.fullmatch(text) else "?"
