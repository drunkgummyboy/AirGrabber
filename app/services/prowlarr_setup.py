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

FlareSolverr (app/services/builtin_flaresolverr.py, off until the person switches it on): once it runs,
`attach_flaresolverr` gives AirGrabber's own Prowlarr (never another one) a proxy of ours pointing at it, a tag
of ours, and a second list of public sites that need Cloudflare solved (`FLARE_CURATED`), tagged with it;
`detach_flaresolverr` takes out the proxy and the sites that still look as we added them, and the tag once
nothing uses it. Settings' `flaresolverr_seeded_set` says what is in that Prowlarr (`FLARE_PRESENT`: our tag and
proxy, `FLARE_DONE`: and the sites of this list were tried once; a site the person took out stays out).
`flaresolverr_added` / `flaresolverr_failed` write down which of them are in and which failed their test (blocked
here, or Cloudflare's check not passed): the failed ones are asked again at each start of FlareSolverr and daily,
never within FLARE_RETRY_GAP_S of the last try.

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
# Public sites that answer with films and series only after FlareSolverr has solved Cloudflare's check
# (their definitions carry Prowlarr's "needs FlareSolverr" notice), added to AirGrabber's own Prowlarr
# with the proxy (`attach_flaresolverr`): (definitionName, priority 1-50), after the first list's own.
# Chosen 2026-12-18 from Prowlarr's site definitions (public, English, TV and movie search, FlareSolverr
# notice), not probed from a connection: the first list was, but a probe needs the real FlareSolverr.
# A site Prowlarr no longer offers, or whose test fails, is left out and says so in the log.
FLARE_CURATED: tuple[tuple[str, int], ...] = (
    ("eztv", 11),
    ("1337x", 13),
    ("uindex", 17),
    ("extratorrent-st", 24),
)
# Which list that was; raise it when FLARE_CURATED changes so a Prowlarr that got the old one gets the new
# sites once. `Settings.flaresolverr_seeded_set` is 0 (nothing of ours is in that Prowlarr), FLARE_PRESENT
# (our tag and proxy are), or FLARE_PRESENT + the list's number once its sites were added.
FLARE_LIST = 1
FLARE_PRESENT = 1
FLARE_DONE = FLARE_PRESENT + FLARE_LIST
# How the apps and the page name those sites (Prowlarr's own names for them), by definition name.
FLARE_NAMES: dict[str, str] = {
    "eztv": "EZTV",
    "1337x": "1337x",
    "uindex": "Uindex",
    "extratorrent-st": "ExtraTorrent.st",
}
# A site whose test failed is asked again at each start of FlareSolverr and once a day, but not within this of the
# last try (a program that keeps restarting must not hammer the sites; each try costs a few seconds per site).
FLARE_RETRY_GAP_S = 600.0
FLARE_TAG = "airgrabber-flaresolverr"  # the tag our proxy and our sites carry (Prowlarr: lower case, a-z, 0-9, -)
FLARE_PROXY_NAME = "AirGrabber FlareSolverr"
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
_TAG_PATH = "/api/v1/tag"
_PROXY_PATH = "/api/v1/indexerProxy"
_PROXY_SCHEMA_PATH = "/api/v1/indexerProxy/schema"
# What a person's own Prowlarr holds that AirGrabber must not move them away from (read-only calls):
# (path, the word the log and the report give). Any one of them in use means it is theirs.
_THEIRS: tuple[tuple[str, str], ...] = (
    (_TAG_PATH, "tags"),
    (_PROXY_PATH, "proxy"),
    ("/api/v1/applications", "application"),
    ("/api/v1/downloadclient", "download_client"),
    ("/api/v1/notification", "notifications"),
)

_PING_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
_PING_INTERVAL_S = 1.0
_PING_BUDGET_S = 60.0  # covers Prowlarr's first start right after it was installed
_SCHEMA_TIMEOUT = httpx.Timeout(60.0, connect=5.0)  # ~660 definitions, ~6 MB
_ADD_TIMEOUT = httpx.Timeout(90.0, connect=5.0)  # Prowlarr tests the site before saving it
# A site that needs FlareSolverr is tested through it: Prowlarr asks for 60 s, tries twice when FlareSolverr
# answers 500, so a test that fails takes over two minutes (seen 2026-12-21). Waiting for that answer makes it
# a failed test (tried again tomorrow), not a stop (tried again within the hour).
_FLARE_ADD_TIMEOUT = httpx.Timeout(200.0, connect=5.0)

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
USE_OWN_TEXT = N_("Use AirGrabber's own")
USE_OWN_NOTE = N_(
    "The Prowlarr on this PC isn't answering. AirGrabber can use its own instead; "
    "the other one is left as it is."
)
NO_OFFER_TEXT = N_("The other Prowlarr is answering again, so nothing was changed.")
USE_OLD_TEXT = N_("Use the old one again")
AUTO_TOLD_TEXT = N_("Your old Prowlarr stopped answering, so AirGrabber now uses its own.")
# Said once after AirGrabber moved a Prowlarr that worked (it held only AirGrabber's own sites).
MOVED_TEXT = N_("AirGrabber now uses its own Prowlarr. Your old one is still on this PC.")
# Beside "Use the old one again" after the person's own click on the offer (`ProwlarrStatus.use_old_note`).
USE_OLD_CLICK_NOTE = N_("AirGrabber uses its own Prowlarr, as you chose. Your old one is left as it is.")
# Why AirGrabber's own Prowlarr isn't started when asked for (`own_problem`, `install_problem`): said at once.
OWN_NOT_AVAILABLE_TEXT = N_("AirGrabber's own Prowlarr isn't available for this system.")
OWN_CLIENT_ONLY_TEXT = N_("This PC passes its work on to another computer, so AirGrabber's own Prowlarr isn't started here.")
OWN_OTHER_PROWLARR_TEXT = N_("Another Prowlarr is in use on this PC, so AirGrabber's own isn't started.")
_OWN_PROBLEMS = {
    "not_available": OWN_NOT_AVAILABLE_TEXT,
    "client_only": OWN_CLIENT_ONLY_TEXT,
    "other_prowlarr": OWN_OTHER_PROWLARR_TEXT,
}
NOTHING_TO_GO_BACK_TEXT = N_("There is no old Prowlarr to go back to.")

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

    @property
    def offer(self) -> bool: ...

    def opened(self) -> None: ...

    def own_cannot(self) -> str: ...

    def foreign(self) -> bool: ...

    @property
    def use_old_note(self) -> str: ...

    async def switch_to_own(self) -> None: ...

    async def use_own(self) -> bool: ...

    @property
    def can_use_old(self) -> bool: ...

    async def use_old(self) -> bool: ...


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
    app_profile_id: int | None = Field(default=None, alias="appProfileId")
    settings: tuple[_Field, ...] = Field(default=(), alias="fields")

    def own_address(self, entry: dict[str, object] | None) -> bool:
        """Whether it was given an address of its own (`baseUrl`) that setup would not have given it.
        `entry` is its definition in the schema: Prowlarr fills `baseUrl` in by itself, with the definition's
        address, for a definition that has one address (seen on a real Prowlarr, 2026-12-29), and that
        isn't one of the person's own. No definition to judge by (None) means any address counts as theirs."""
        return any(
            setting.name == "baseUrl"
            and isinstance(setting.value, str)
            and setting.value.strip()
            and not _first_address(setting.value, entry)
            for setting in self.settings
        )


class _Tag(_Wire):
    id: int = Field(gt=0)
    label: str = ""


class _Proxy(_Wire):
    """One proxy of the Prowlarr's own list (GET /api/v1/indexerProxy)."""

    id: int = Field(gt=0)
    name: str = ""
    implementation: str = ""
    tags: tuple[int, ...] = ()
    settings: tuple[_Field, ...] = Field(default=(), alias="fields")

    @property
    def host(self) -> str:
        for setting in self.settings:
            if setting.name == "host" and isinstance(setting.value, str):
                return setting.value
        return ""

    @property
    def ours(self) -> bool:
        return self.implementation == "FlareSolverr" and self.name == FLARE_PROXY_NAME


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
        self,
        profile_id: int,
        priority: int,
        base_url: str | None = None,
        tags: tuple[int, ...] = (),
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
            "tags": list(tags),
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
    PRESENT = "present"  # Prowlarr already had it (nothing to add)
    STOPPED = "stopped"  # Prowlarr itself failed; the run is incomplete


@dataclass(frozen=True, slots=True)
class OldReport:
    """What a Prowlarr that answers holds, from read-only calls (`ProwlarrSetupService.audit_old`).
    `left_alone` is "" when it holds only AirGrabber's own sites exactly as setup adds them
    (`on` / `off`: their definitions, case-folded, switched on or off by the person); else the
    reason word: no_answer, key, unreadable, tags, proxy, application, download_client,
    notifications, profiles, own_sites, changed_site."""

    left_alone: str = ""
    on: tuple[str, ...] = ()
    off: tuple[str, ...] = ()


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
        self._install_problem = ""
        self._flare_retry_at = 0.0  # the sites that failed are asked again at this time (self._clock())
        self._builtin: BuiltInSide | None = None
        self._unfinished = False  # the last run left sites to add: it is asked again

    def attach_builtin(self, builtin: BuiltInSide) -> None:
        """AirGrabber's own Prowlarr: its config.xml is read when no installed Prowlarr has one."""
        self._builtin = builtin

    async def _read_local(self) -> tuple[LocalProwlarr | None, LocalProwlarr | None]:
        """(the Prowlarr this PC found: an installed one first, else AirGrabber's own; AirGrabber's
        own, when it has a config)."""
        installed = None
        if not self._settings.current.prowlarr_own_only:  # this PC chose its own: no installed one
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

    @property
    def offered(self) -> bool:
        """"Use AirGrabber's own" is offered: the other Prowlarr on this PC isn't answering
        (every try refused for about five minutes, or no good answer for an hour)."""
        return self._builtin is not None and self._builtin.offer

    async def use_old(self) -> bool:
        """"Use the old one again" after AirGrabber switched to its own, by itself or on the
        person's click; False (nothing changed) when there is nothing to go back to."""
        return self._builtin is not None and await self._builtin.use_old()

    async def use_own(self) -> bool:
        """The person's click on the offer; False (nothing changed) when it no longer holds."""
        return self._builtin is not None and await self._builtin.use_own()

    def own_problem(self) -> str:
        """Why AirGrabber's own Prowlarr can't be started here, as a sentence ("" when it can): said at once
        to the offer's click instead of a wait that ends in nothing."""
        word = self._builtin.own_cannot() if self._builtin is not None else ""
        return t(_OWN_PROBLEMS[word]) if word else ""

    @property
    def install_problem(self) -> str:
        """Why the last Install didn't start AirGrabber's own Prowlarr, when it said so at once ("" otherwise)."""
        return self._install_problem

    async def status(self) -> ProwlarrStatus:
        """`_status`, with the offer of AirGrabber's own when the other Prowlarr on this PC isn't
        answering (`BuiltInProwlarr.offer`), and the way back's own sentence. Asking also has the other
        Prowlarr looked at beside this call (`BuiltInProwlarr.opened`), which this never waits for."""
        builtin = self._builtin
        if builtin is not None:
            builtin.opened()
        status = await self._status()
        if builtin is None or not (builtin.offer or builtin.can_use_old):
            return status
        return status.model_copy(
            update={
                "use_own": builtin.offer,
                "use_old": builtin.can_use_old,
                "use_old_note": builtin.use_old_note if builtin.can_use_old else "",
            }
        )

    async def _status(self) -> ProwlarrStatus:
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

        self._install_problem = ""
        if self._builtin is not None and self._builtin.available:
            await self._clear_dead_old()
            word = self._builtin.own_cannot() or ("other_prowlarr" if self._builtin.foreign() else "")
            if word:  # nothing would ever start it: said now, not after a wait of fifteen minutes
                log.info("Prowlarr setup: its own Prowlarr isn't started (%s)", word)
                self._install_problem = t(_OWN_PROBLEMS[word])
                return False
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

    async def _clear_dead_old(self) -> None:
        """Install, with an old Prowlarr on this PC that no longer answers (the address in
        Settings, or an installed one's config.xml left behind): this PC uses its own
        (`switch_to_own`). One that answers, one on another computer and AirGrabber's own
        are left alone."""
        builtin = self._builtin
        assert builtin is not None
        current = self._settings.current
        if current.prowlarr_own_only:
            return
        installed, ours = await self._read_local()
        url = current.prowlarr_url.strip().rstrip("/")
        if url:
            if (ours is not None and url == ours.base_url) or not on_this_pc(url, installed):
                return
            address = url
        elif current.prowlarr_api_key.get_secret_value() or installed is not None:
            address = installed.base_url if installed is not None else ""
        else:
            return
        if address and await self._ping(address):
            return
        await builtin.switch_to_own()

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
        complete = await self._retire(base, key, sites, schema, its_own=its_own)
        added, listed = await self._add_listed(
            base, key, CURATED, schema, names, definitions, profile_id
        )
        log.info("Prowlarr setup: %d sites were there, %d added", len(names), len(added))
        return added, complete and listed

    async def _add_listed(
        self,
        base: str,
        key: str,
        listing: Sequence[tuple[str, int]],
        schema: _Schema,
        names: set[str],
        definitions: set[str],
        profile_id: int,
        tags: tuple[int, ...] = (),
        record: dict[str, _Outcome] | None = None,
        timeout: httpx.Timeout = _ADD_TIMEOUT,
    ) -> tuple[tuple[str, ...], bool]:
        """Add the sites of `listing` Prowlarr lacks (with `tags`): (names added, whether the run was
        complete: false when Prowlarr failed or its site definitions aren't downloaded yet). `record` gets
        what became of each site by its definition name (a site Prowlarr doesn't offer is SKIPPED, and one the
        run never reached is not in it)."""
        outcomes = record if record is not None else {}
        added: list[str] = []
        complete = True
        for definition_name, priority in listing:
            raw = schema.entries.get(definition_name.casefold())
            if raw is None:
                if schema.has_definitions:
                    log.info("Prowlarr setup: %s is not offered by Prowlarr", definition_name)
                    outcomes[definition_name.casefold()] = _Outcome.SKIPPED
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
                outcomes[definition_name.casefold()] = _Outcome.SKIPPED
                continue
            if definition_name.casefold() in definitions or entry.name.casefold() in names:
                log.info("Prowlarr setup: %s is already in Prowlarr", entry.name)
                outcomes[definition_name.casefold()] = _Outcome.PRESENT
                continue
            if not entry.suitable:
                log.info("Prowlarr setup: %s is no public TV/movie site; skipped", entry.name)
                outcomes[definition_name.casefold()] = _Outcome.SKIPPED
                continue
            outcome = await self._add_on_a_mirror(base, key, entry, profile_id, priority, tags, timeout)
            outcomes[definition_name.casefold()] = outcome
            if outcome is _Outcome.ADDED:
                added.append(entry.name)
            elif outcome is _Outcome.STOPPED:
                complete = False
                break
        return tuple(added), complete

    async def _retire(
        self, base: str, key: str, sites: list[_Indexer], schema: _Schema, *, its_own: bool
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
                    or site.own_address(schema.entries.get(definition_name))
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
        self,
        base: str,
        key: str,
        entry: _SchemaEntry,
        profile_id: int,
        priority: int,
        tags: tuple[int, ...] = (),
        timeout: httpx.Timeout = _ADD_TIMEOUT,
    ) -> _Outcome:
        """Add a site; one whose first address is dead (`MIRRORS`) is tried on each mirror the
        definition offers, then on its own first address. The first that passes Prowlarr's test
        stays. TEST_FAILED when none of them passed."""
        offered = {url.casefold() for url in entry.indexer_urls}
        mirrors = [
            mirror
            for mirror in MIRRORS.get(entry.definition_name.casefold(), ())
            if mirror.casefold() in offered
        ]
        if not mirrors:
            return await self._add(base, key, entry, profile_id, priority, None, tags, timeout)
        outcome = await self._add(base, key, entry, profile_id, priority, mirrors[0], tags, timeout)
        for index, mirror in enumerate([*mirrors[1:], None], start=2):
            if outcome is not _Outcome.TEST_FAILED:
                break
            log.info("Prowlarr setup: %s tried on address %d", entry.name, index)
            outcome = await self._add(base, key, entry, profile_id, priority, mirror, tags, timeout)
        return outcome

    async def _add(
        self,
        base: str,
        key: str,
        entry: _SchemaEntry,
        profile_id: int,
        priority: int,
        mirror: str | None = None,
        tags: tuple[int, ...] = (),
        timeout: httpx.Timeout = _ADD_TIMEOUT,
    ) -> _Outcome:
        response = await self._request(
            "POST",
            base,
            _INDEXER_PATH,
            key,
            body=entry.payload(profile_id, priority, mirror, tags),
            timeout=timeout,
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

    # -- moving from a Prowlarr that works --------------------------------------------------

    async def audit_old(self, base: str, key: str) -> OldReport:
        """Whether the Prowlarr at `base` holds anything but AirGrabber's own sites, exactly as
        setup adds them. Read-only: GET requests only, whatever the answer. Any doubt (no answer,
        a wrong key, a list it can't read) is a reason to leave it alone."""
        response = await self._request("GET", base, _STATUS_PATH, key)
        if response is None:
            return OldReport("no_answer")
        if response.status_code in (401, 403):
            return OldReport("key")
        payload = _json(response)
        if response.status_code != 200 or not (isinstance(payload, dict) and payload.get("appName") == "Prowlarr"):
            return OldReport("unreadable")
        for path, word in _THEIRS:
            found = await self._get_list(base, path, key)
            if found is None:
                return OldReport("unreadable")
            if found:
                return OldReport(word)
        profiles = await self._get_list(base, _APP_PROFILE_PATH, key)
        if profiles is None:
            return OldReport("unreadable")
        listed = _parse_each(_AppProfile, profiles)
        if len(listed) != len(profiles):
            return OldReport("unreadable")
        if len(listed) > 1:
            return OldReport("profiles")
        sites = await self._get_list(base, _INDEXER_PATH, key)
        schema = await self._schema(base, key)
        if sites is None or schema is None:
            return OldReport("unreadable")
        return _judge_sites(sites, schema, listed[0].id if listed else None)

    async def prepare_own(self, base: str, key: str, old: OldReport) -> str:
        """AirGrabber's own Prowlarr (at `base`) gets its sites, and the ones the person switched off
        in the old one are off here too. "" when it holds every site the old one had switched on;
        else a reason word (sites, site_missing, carry_off). Writes only to AirGrabber's own."""
        async with self._lock:
            _added, complete = await self._add_sites(base, key, its_own=True)
            if not complete:
                return "sites"
            payload = await self._get_list(base, _INDEXER_PATH, key)
            if payload is None:
                return "sites"
            held = {site.definition_name.casefold() for site in _parse_each(_Indexer, payload) if site.definition_name}
            if any(definition not in held for definition in old.on):
                return "site_missing"
            for raw in payload:
                try:
                    site = _Indexer.model_validate(raw)
                except ValidationError:
                    continue
                if (site.definition_name or "").casefold() not in old.off or not site.enable or not isinstance(raw, dict):
                    continue
                response = await self._request(
                    "PUT", base, f"{_INDEXER_PATH}/{site.id}", key, body={**raw, "enable": False}
                )
                if response is None or not response.is_success:
                    return "carry_off"
            return ""

    # -- FlareSolverr ------------------------------------------------------------------------

    async def _own_connection(self) -> tuple[str, str] | None:
        """(address, API key) of AirGrabber's own Prowlarr while AirGrabber is connected to it; None
        when it has none, or Settings points at another one (that one is never touched)."""
        if self._builtin is None:
            return None
        ours = await asyncio.to_thread(read_local_config, self._builtin.config_path)
        url, key = self._connection()
        if ours is None or not key or url.strip().rstrip("/") != ours.base_url:
            return None
        return ours.base_url, key

    async def attach_flaresolverr(self, flare_url: str) -> bool:
        """AirGrabber's own FlareSolverr answers at `flare_url`: its Prowlarr gets a proxy of ours
        pointing there (the address is brought up to date at each start: its port changes) with a tag of
        ours, and, once, the sites of `FLARE_CURATED` that need it, carrying that tag. False when this
        isn't finished (the Prowlarr isn't ours, isn't up or confirmed yet, refused something): asked
        again later."""
        async with self._lock:
            connection = await self._own_connection()
            if connection is None:
                return False
            base, key = connection
            tag = await self._flare_tag(base, key)
            if tag is None:
                return False
            if self._settings.current.flaresolverr_seeded_set < FLARE_PRESENT:
                await self._settings.update(flaresolverr_seeded_set=FLARE_PRESENT)  # a switch-off knows
            if not await self._flare_proxy(base, key, tag, flare_url):
                return False
            if self._settings.current.flaresolverr_seeded_set >= FLARE_DONE:
                # its sites were added once; a site the person took out stays out, one that failed is asked again
                return await self._retry_flare_sites(base, key, tag)
            profile_id = await self._app_profile(base, key)
            existing = await self._existing(base, key) if profile_id is not None else None
            schema = await self._schema(base, key) if existing is not None else None
            if profile_id is None or existing is None or schema is None:
                return False
            names, definitions, _ = existing
            record: dict[str, _Outcome] = {}
            added, complete = await self._add_listed(
                base, key, FLARE_CURATED, schema, names, definitions, profile_id, (tag,), record,
                _FLARE_ADD_TIMEOUT,
            )
            log.info("FlareSolverr setup: %d sites added", len(added))
            if complete:
                await self._remember_flare_sites(record, tuple(name for name, _ in FLARE_CURATED))
                self._flare_retry_at = self._clock() + FLARE_RETRY_GAP_S
                await self._settings.update(flaresolverr_seeded_set=FLARE_DONE)
            return complete

    async def _retry_flare_sites(self, base: str, key: str, tag: int) -> bool:
        """The sites whose test failed (`Settings.flaresolverr_failed`) are asked again, not within
        FLARE_RETRY_GAP_S of the last try; a site the person took out is never among them. False when
        Prowlarr couldn't be asked, or stopped answering during the try (a program just started may be slow):
        the setup comes back after its short pauses (`builtin_flaresolverr.SETUP_RETRY_S`), not a day later."""
        current = self._settings.current
        pending = current.flaresolverr_failed
        if not pending and not current.flaresolverr_added:  # added before this list was kept
            pending = tuple(name for name, _ in FLARE_CURATED)
        if not pending or self._clock() < self._flare_retry_at:
            return True
        profile_id = await self._app_profile(base, key)
        existing = await self._existing(base, key) if profile_id is not None else None
        schema = await self._schema(base, key) if existing is not None else None
        if profile_id is None or existing is None or schema is None:
            return False
        names, definitions, _ = existing
        listing = [(name, priority) for name, priority in FLARE_CURATED if name in pending]
        record: dict[str, _Outcome] = {}
        added, complete = await self._add_listed(
            base, key, listing, schema, names, definitions, profile_id, (tag,), record, _FLARE_ADD_TIMEOUT
        )
        # a try that stopped may be asked again soon; one that finished waits out the gap
        self._flare_retry_at = self._clock() + (FLARE_RETRY_GAP_S if complete else 0.0)
        log.info("FlareSolverr setup: %d of %d sites added on another try", len(added), len(listing))
        await self._remember_flare_sites(record, pending)
        return complete

    async def _remember_flare_sites(self, record: dict[str, _Outcome], tried: Sequence[str]) -> None:
        """Write down what became of the sites in `tried`: in Prowlarr now (added, or it had them), or its test
        failed (or the run stopped before it) and it is asked again. A site Prowlarr doesn't offer is dropped."""
        current = self._settings.current
        there = set(current.flaresolverr_added)
        for name in tried:
            if record.get(name) in (_Outcome.ADDED, _Outcome.PRESENT):
                there.add(name)
        unreachable = {
            name for name in tried if record.get(name) in (None, _Outcome.TEST_FAILED, _Outcome.STOPPED)
        }
        order = [name for name, _ in FLARE_CURATED]
        added = tuple(name for name in order if name in there)
        failed = tuple(name for name in order if name in unreachable)
        if (added, failed) != (current.flaresolverr_added, current.flaresolverr_failed):
            await self._settings.update(flaresolverr_added=added, flaresolverr_failed=failed)
        if failed:
            log.info("FlareSolverr setup: %d sites couldn't be reached from here", len(failed))

    async def _flare_tag(self, base: str, key: str) -> int | None:
        """The id of our tag; made when Prowlarr lacks it. None on failure."""
        payload = await self._get_list(base, _TAG_PATH, key)
        if payload is None:
            return None
        for tag in _parse_each(_Tag, payload):
            if tag.label == FLARE_TAG:
                return tag.id
        response = await self._request("POST", base, _TAG_PATH, key, body={"label": FLARE_TAG})
        created = _parse_each(_Tag, [_json(response)]) if response is not None and response.is_success else []
        if not created:
            log.warning("FlareSolverr setup: Prowlarr didn't take the tag")
            return None
        return created[0].id

    async def _flare_proxy(self, base: str, key: str, tag: int, flare_url: str) -> bool:
        """Our proxy in Prowlarr, pointing at `flare_url`: made, or its address changed. False on failure."""
        host = flare_url.rstrip("/") + "/"
        payload = await self._get_list(base, _PROXY_PATH, key)
        if payload is None:
            return False
        for raw in payload:
            try:
                proxy = _Proxy.model_validate(raw)
            except ValidationError:
                continue
            if proxy.ours and tag in proxy.tags and isinstance(raw, dict):
                if proxy.host == host:
                    return True
                response = await self._request(
                    "PUT", base, f"{_PROXY_PATH}/{proxy.id}", key, body=_with_host(raw, host)
                )
                if response is not None and response.is_success:
                    log.info("FlareSolverr setup: Prowlarr's proxy follows its new address")
                    return True
                log.warning("FlareSolverr setup: Prowlarr didn't take the new address")
                return False
        schemas = await self._get_list(base, _PROXY_SCHEMA_PATH, key)
        template = next(
            (
                item
                for item in schemas or []
                if isinstance(item, dict) and item.get("implementation") == "FlareSolverr"
            ),
            None,
        )
        if template is None:
            log.warning("FlareSolverr setup: this Prowlarr has no FlareSolverr proxy")
            return False
        fields = template.get("fields")
        body: dict[str, JsonValue] = {
            "name": FLARE_PROXY_NAME,
            "implementation": "FlareSolverr",
            "configContract": str(template.get("configContract") or "FlareSolverrSettings"),
            "tags": [tag],
            "fields": [
                {"name": name, "value": host if name == "host" else field.get("value")}
                for field in (fields if isinstance(fields, list) else [])
                if isinstance(field, dict)
                and isinstance(name := field.get("name"), str)
                and field.get("type") != "info"
            ],
        }
        response = await self._request("POST", base, _PROXY_PATH, key, body=body, timeout=_ADD_TIMEOUT)
        if response is not None and response.is_success:
            log.info("FlareSolverr setup: Prowlarr has its proxy")
            return True
        if response is not None:  # 400: Prowlarr tested it and it didn't answer
            log.info("FlareSolverr setup: Prowlarr's proxy was refused (HTTP %d)", response.status_code)
        return False

    async def detach_flaresolverr(self) -> bool:
        """FlareSolverr was switched off: take our proxy and the sites we added with it out of AirGrabber's
        own Prowlarr: a site only while it still looks as we added it (our tag alone, its priority, no
        address of its own; one the person changed stays), the tag once nothing uses it. True when done or
        when there is nothing of ours to take out; False when the Prowlarr couldn't be asked (again later)."""
        async with self._lock:
            connection = await self._own_connection()
            if connection is None:
                return True  # no Prowlarr of ours is in use: nothing of ours in it
            base, key = connection
            payload = await self._get_list(base, _TAG_PATH, key)
            if payload is None:
                return False
            tags = [tag.id for tag in _parse_each(_Tag, payload) if tag.label == FLARE_TAG]
            existing = await self._existing(base, key) if tags else None
            proxies = await self._get_list(base, _PROXY_PATH, key) if tags else None
            if not tags:
                return True
            if existing is None or proxies is None:
                return False
            schema = await self._schema(base, key)  # which address is the definition's own, not the person's
            if schema is None:
                return False
            tag = tags[0]
            complete = True
            gone = 0
            still_used = False
            priorities = dict(FLARE_CURATED)
            for site in existing[2]:
                if tag not in {value for value in site.tags if isinstance(value, int)}:
                    continue
                as_added = (
                    site.id is not None
                    and (site.definition_name or "").casefold() in priorities
                    and priorities[(site.definition_name or "").casefold()] == site.priority
                    and tuple(site.tags) == (tag,)
                    and not site.own_address(schema.entries.get((site.definition_name or "").casefold()))
                )
                if as_added and await self._delete(base, key, f"{_INDEXER_PATH}/{site.id}"):
                    gone += 1
                else:
                    still_used = still_used or not as_added
                    complete = complete and not as_added
            for proxy in _parse_each(_Proxy, proxies):
                if proxy.ours and tag in proxy.tags:
                    if await self._delete(base, key, f"{_PROXY_PATH}/{proxy.id}"):
                        gone += 1
                    else:
                        complete = False
                elif tag in proxy.tags:
                    still_used = True
            if complete and not still_used:
                complete = await self._delete(base, key, f"{_TAG_PATH}/{tag}")
            log.info("FlareSolverr setup: %d of ours taken out of Prowlarr", gone)
            return complete

    async def _delete(self, base: str, key: str, path: str) -> bool:
        response = await self._request("DELETE", base, path, key)
        return response is not None and (response.is_success or response.status_code == 404)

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


def _folded_address(address: str) -> str:
    return address.strip().rstrip("/").casefold()


def _first_address(address: str, entry: dict[str, object] | None) -> bool:
    """`address` is the first of the definition's own addresses (`indexerUrls`; capitals and a slash at the end
    aside): what Prowlarr itself writes into a site added without one. Another address of the list may be
    a mirror the person picked, which ours would not use; an address a definition once had (`legacyUrls`)
    is one that moved, so it counts as theirs too: only the first is untouched."""
    urls = entry.get("indexerUrls") if entry is not None else None
    if not isinstance(urls, list) or not urls or not isinstance(urls[0], str):
        return False
    return _folded_address(address) == _folded_address(urls[0])


def _same_value(one: object, other: object) -> bool:
    """A site's setting against the definition's default; nothing and an empty text are the same."""
    return (None if one in ("", None) else one) == (None if other in ("", None) else other)


def _judge_sites(raw_sites: list[object], schema: _Schema, profile_id: int | None) -> OldReport:
    """`audit_old`'s verdict on the sites: only those of `CURATED`, each once, with the priority
    setup gave it, no tags, the lowest app profile, no address but a mirror of `MIRRORS`, and every
    setting what the definition's default is. A site switched off by the person still counts as ours."""
    priorities = {definition.casefold(): priority for definition, priority in CURATED}
    seen: set[str] = set()
    on: list[str] = []
    off: list[str] = []
    for raw in raw_sites:
        try:
            site = _Indexer.model_validate(raw)
        except ValidationError:
            return OldReport("unreadable")
        definition = (site.definition_name or "").casefold()
        if definition not in priorities or definition in seen:
            return OldReport("own_sites")
        seen.add(definition)
        entry = schema.entries.get(definition)
        if entry is None:
            return OldReport("unreadable")
        if (
            site.priority != priorities[definition]
            or site.tags
            or (site.app_profile_id is not None and profile_id is not None and site.app_profile_id != profile_id)
            or not _has_defaults(site, definition, entry)
        ):
            return OldReport("changed_site")
        (on if site.enable else off).append(definition)
    return OldReport("", tuple(on), tuple(off))


def _has_defaults(site: _Indexer, definition: str, entry: dict[str, object]) -> bool:
    """Every setting of `site` is what its definition's default is (an address of a mirror in `MIRRORS` too)."""
    fields = entry.get("fields")
    defaults = {
        field["name"]: field.get("value")
        for field in (fields if isinstance(fields, list) else [])
        if isinstance(field, dict) and isinstance(field.get("name"), str) and field.get("type") != "info"
    }
    mirrors = {_folded_address(mirror) for mirror in MIRRORS.get(definition, ())}
    for setting in site.settings:
        if setting.type == "info":
            continue
        if setting.name == "baseUrl" and isinstance(setting.value, str) and setting.value.strip():
            if _folded_address(setting.value) in mirrors or _first_address(setting.value, entry):
                continue
            if _same_value(setting.value, defaults.get("baseUrl")):
                continue
            return False
        if not _same_value(setting.value, defaults.get(setting.name)):
            return False
    return True


def flare_site_name(definition: str) -> str:
    """How a site of `FLARE_CURATED` is named for a person (its definition name when the list has none)."""
    return FLARE_NAMES.get(definition, definition)


def _with_host(proxy: dict[object, object], host: str) -> dict[str, JsonValue]:
    """A proxy as Prowlarr gave it, with its `host` field set to `host`."""
    body: dict[str, JsonValue] = {str(name): value for name, value in proxy.items()}  # type: ignore[misc]
    fields = body.get("fields")
    kept = [f for f in (fields if isinstance(fields, list) else []) if isinstance(f, dict) and f.get("name") != "host"]
    body["fields"] = [*kept, {"name": "host", "value": host}]
    return body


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
