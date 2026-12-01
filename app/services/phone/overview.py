"""Settings → Overview for the desktop app (contract docs/companion/2026-11-30-old-window-contract.md, part 6;
hello's `"settings_overview": true`): `GET /v1/settings/overview` answers the window's own cards, made by the
window's own `overview_cards` (app/services/settings_overview.py) from the same facts the window reads:

- the torrent program's look (`/v1/torrent-app`'s, on Windows),
- Plex's status (`PlexService.status`; one that can't be read counts as unknown, as the window's first drawing),
- the folder library's status,
- MediaForge's facts while it runs (`overview_facts`, which never starts it) or why it can't,
- whether AirGrabber starts with Windows (the real Startup shortcut).

Each card: `{"page", "title", "line", "tone"}`, in the window's order: `page` is the Settings page's key (its English
name, settings_registry's `PAGE_*`), `title` that name translated, `tone` its dot (ok / warn / off). Windows' card
only on Windows. Any paired device; with a library or without one. Logs nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from app.i18n import t
from app.models.folder_library import FolderLibraryStatus
from app.models.plex import PlexStatus
from app.services.phone.server import Handler, Reply, Request
from app.services.plex import PlexError
from app.services.settings import SettingsService
from app.services.settings_overview import (
    SORTING_UNAVAILABLE,
    TorrentStatus,
    overview_cards,
    overview_facts,
)
from app.services.settings_registry import (
    PAGE_ACCOUNTS,
    PAGE_AUTOMATIC,
    PAGE_FOLDERS,
    PAGE_PLEX,
    PAGE_QUALITY,
    PAGE_SORTING,
    PAGE_SUBTITLES,
    PAGE_TORRENT,
    PAGE_UPDATES,
    PAGE_WINDOWS,
)

if TYPE_CHECKING:
    from app.forge.runtime import ForgeRuntime

log = logging.getLogger(__name__)

CARD_PAGES = (
    PAGE_TORRENT,
    PAGE_QUALITY,
    PAGE_AUTOMATIC,
    PAGE_FOLDERS,
    PAGE_SORTING,
    PAGE_SUBTITLES,
    PAGE_PLEX,
    PAGE_ACCOUNTS,
    PAGE_UPDATES,
    PAGE_WINDOWS,
)


class Startup(Protocol):
    def is_enabled(self) -> bool: ...


class Plex(Protocol):
    async def status(self) -> PlexStatus: ...


class Folders(Protocol):
    @property
    def status(self) -> FolderLibraryStatus: ...


def _torrent_status(value: object) -> TorrentStatus | None:
    try:
        return TorrentStatus(value)
    except ValueError:
        return None


class PhoneOverview:
    def __init__(
        self,
        settings: SettingsService,
        *,
        version: Callable[[], str],
        torrent: Callable[[], Awaitable[dict[str, Any]]] | None,
        plex: Plex,
        folders: Folders | None,
        forge: ForgeRuntime,
        startup: Startup,
        windows: Callable[[], bool],
    ) -> None:
        """`torrent`: the torrent program's look (PhoneTorrentApp.state; None: not on this
        system); `windows`: the Windows page shows (Windows only)."""
        self._settings = settings
        self._version = version
        self._torrent = torrent
        self._plex = plex
        self._folders = folders
        self._forge = forge
        self._startup = startup
        self._windows = windows

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/settings/overview"): self._overview}

    async def _overview(self, request: Request) -> Reply:
        torrent: TorrentStatus | None = None
        name = ""
        if self._torrent is not None and self._windows():
            look = await self._torrent()
            torrent = _torrent_status(look.get("status"))
            name = look.get("program") or ""
        try:
            plex: PlexStatus | None = await self._plex.status()
        except PlexError:
            plex = None
        facts = overview_facts(self._forge)
        reason = self._forge.reason
        if facts is None and not reason and self._forge.services is not None:
            reason = t(SORTING_UNAVAILABLE)
        windows = self._windows()
        pages = [page for page in CARD_PAGES if page != PAGE_WINDOWS or windows]
        cards = overview_cards(
            self._settings.current,
            pages=pages,
            version=self._version(),
            start_with_windows=self._startup.is_enabled() if windows else False,
            torrent=torrent,
            torrent_name=name,
            local_torrent=torrent,
            plex=plex,
            folders=self._folders.status if self._folders is not None else None,
            forge=facts,
            forge_reason=reason,
        )
        return Reply(
            200,
            {
                "cards": [
                    {"page": card.page, "title": t(card.page), "line": card.line, "tone": card.state}
                    for card in cards
                ]
            },
        )
