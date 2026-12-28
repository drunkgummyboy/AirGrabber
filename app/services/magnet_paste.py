"""Paste a magnet link on the Downloads page (owner 2026-12-28; contract
docs/companion/2026-12-28-add-magnet-contract.md; `POST /v1/downloads/magnet`, hello's `add_magnet`).

A person pastes a link and it goes into the downloads, the way the grabs go: REMOTE and FOLDER send it to the
torrent program on a NAS or another computer (`RemoteDownloads`, the same destination; a film's own place only when
the link's name is clearly a film), APP on Windows opens it in the torrent program Windows has. Before anything
happens the link passes a strict check (`parse_magnet`): the `magnet:` scheme only, a usable v1 info hash, plain
printable characters only, a size cap. In APP mode only a link that passed is ever handed to Windows.

No download-history row (the history needs a show or a film; the Downloads page lists a task added in the program
by itself and recognises it): the page looks again at once (the grab listeners), and the magnet guard
(app/services/program_guard.py) watches the hash like any magnet: a task that turns out to hold a program is removed
with its files, the hash refused and the person told; with no history row there is no title to fetch again. The
hashes of the last 24 hours are kept in `<data>/pasted-magnets.json` (this PC's, never in a backup), so a restart
doesn't end the watch: hashes and times only, never the link (it may carry a tracker's passkey), a name or a title.

Logs: kinds only, never a link, hash, name, address or exception text.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.parse import parse_qsl

from app.i18n import N_, t
from app.models import DownloadMode
from app.services.downloads import (
    NO_TORRENT_APP,
    PROGRAM_IN_TORRENT_BEFORE,
    DownloadService,
    GrabError,
    NoTorrentProgram,
    _remote_not_set_up,
)
from app.services.remote import ReleaseRefused, RemoteError, normal_hash
from app.services.remote_downloads import RemoteDownloads
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

FILE = "pasted-magnets.json"
MAX_LINK = 4096
MAX_NAME = 200
KEEP_FOR = timedelta(hours=24)  # the magnet guard's WATCH_FOR
KEEP_MAX = 50

NOT_MAGNET = N_("That isn't a magnet link AirGrabber can use, so paste a link that starts with magnet:.")
ALREADY_THERE = N_("{program} already has that download.")
NOT_ANSWERING = N_("{program} doesn't answer, so try again in a moment.")
TURNED_DOWN = N_("{program} turned that link down, so check that it is a whole magnet link.")
NOT_OPENED = N_("AirGrabber couldn't hand that link to your torrent program, so try again.")

# What a pasted link may be made of: printable ASCII, no space; and not the few characters a shell or a file
# name would take for something else.
_PLAIN = re.compile(r"[\x21-\x7e]+")
_FORBIDDEN = set('"<>^|`\\')
_YEAR = re.compile(r"(?<![0-9])(?:19|20)\d\d(?![0-9pPiIxX])")
_EPISODIC = re.compile(
    r"\bS\d{1,2}E\d{1,3}\b|\b\d{1,2}x\d{2,3}\b|\bS\d{1,2}\b|\bseasons?\b|\bcomplete\b|\bseries\b|\bepisodes?\b",
    re.IGNORECASE,
)

PasteKind = Literal["not_magnet", "already_there", "refused", "no_program", "failed"]


class PasteRefused(Exception):
    """A pasted link wasn't added: `kind` is the answer's code, `text` one translated sentence."""

    def __init__(self, kind: PasteKind, text: str) -> None:
        super().__init__(kind)
        self.kind: PasteKind = kind
        self.text = text


class Magnet(NamedTuple):
    info_hash: str  # 40 lowercase hex
    name: str | None  # the link's own `dn`, cleaned


def parse_magnet(link: object) -> Magnet | None:
    """The info hash and name of a usable magnet link; None for anything else. The v1 hash (`btih`, hex or base32)
    is what the torrent programs and the magnet guard know a download by, so a link with only a v2 hash isn't taken."""
    if not isinstance(link, str):
        return None
    text = link.strip()
    if len(text) > MAX_LINK or text[:8].lower() != "magnet:?" or not _PLAIN.fullmatch(text):
        return None
    if _FORBIDDEN.intersection(text):
        return None
    try:
        pairs = parse_qsl(text[8:], keep_blank_values=True, max_num_fields=200)
    except ValueError:
        return None
    info_hash: str | None = None
    name: str | None = None
    for key, value in pairs:
        key = key.lower()
        if key == "xt" and info_hash is None and value.lower().startswith("urn:btih:"):
            info_hash = normal_hash(value[len("urn:btih:") :])
        elif key == "dn" and name is None:
            name = " ".join("".join(c if c.isprintable() else " " for c in value).split())[:MAX_NAME].strip() or None
    if info_hash is None:
        return None
    return Magnet(info_hash, name)


def looks_like_film(name: str | None) -> bool:
    """A release name that is clearly a film: a year in it and nothing of a show (an episode, season, series or
    complete pack). Anything less goes to the usual place, as it would without a films place at all."""
    return bool(name) and _YEAR.search(name or "") is not None and _EPISODIC.search(name or "") is None


class PastedMagnets:
    """The info hashes pasted in the last day (newest first, at most KEEP_MAX), kept in a file of their own."""

    def __init__(self, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._path = path
        self._now = now
        self._items: list[tuple[str, datetime]] = self._load()

    def add(self, info_hash: str) -> None:
        key = info_hash.casefold()
        now = self._now()
        kept = [(h, at) for h, at in self._items if h != key and now - at < KEEP_FOR]
        self._items = [(key, now), *kept][:KEEP_MAX]
        self._save()

    def recent(self) -> list[tuple[str, datetime]]:
        now = self._now()
        return [(h, at) for h, at in self._items if now - at < KEEP_FOR]

    def _load(self) -> list[tuple[str, datetime]]:
        try:
            data: Any = json.loads(self._path.read_text(encoding="utf-8"))
            rows = data["hashes"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        found: list[tuple[str, datetime]] = []
        for row in rows if isinstance(rows, list) else ():
            try:
                key, at = row["hash"], datetime.fromisoformat(row["at"])
            except (KeyError, TypeError, ValueError):
                continue
            if isinstance(key, str) and key and at.tzinfo is not None:
                found.append((key, at))
        return found[:KEEP_MAX]

    def _save(self) -> None:
        body = {"hashes": [{"hash": h, "at": at.isoformat()} for h, at in self._items]}
        temporary = self._path.with_name(self._path.name + ".tmp")
        try:
            temporary.write_text(json.dumps(body), encoding="utf-8")
            os.replace(temporary, self._path)
        except OSError:
            log.info("Pasted magnets: the list couldn't be saved")


class MagnetPaste:
    """`services.magnet_paste`: `available` (hello) and `add` (the route)."""

    def __init__(
        self,
        downloads: DownloadService,
        settings: SettingsService,
        remote: RemoteDownloads,
        pasted: PastedMagnets,
        *,
        on_windows: Callable[[], bool] = lambda: sys.platform == "win32",
    ) -> None:
        self._downloads = downloads
        self._settings = settings
        self._remote = remote
        self._pasted = pasted
        self._on_windows = on_windows

    @property
    def available(self) -> bool:
        """This copy can send a magnet somewhere: the torrent program of Settings (REMOTE, and FOLDER with its remote
        program), or on Windows the program Windows has (APP)."""
        if self._settings.current.download_mode is DownloadMode.APP:
            return self._on_windows()
        return self._remote.configured

    async def add(self, link: object) -> str | None:
        """Send the link to the torrent program; the link's own name (None without one). Raises PasteRefused."""
        found = parse_magnet(link)
        if found is None:
            raise PasteRefused("not_magnet", t(NOT_MAGNET))
        assert isinstance(link, str)
        magnet = link.strip()
        settings = self._settings.current
        app_mode = settings.download_mode is DownloadMode.APP
        if not self.available:
            raise PasteRefused(
                "no_program", t(NO_TORRENT_APP) if app_mode else _remote_not_set_up(settings.remote_kind)
            )
        if found.info_hash in settings.refused_hashes:
            raise PasteRefused("refused", t(PROGRAM_IN_TORRENT_BEFORE))
        program = settings.remote_kind.program
        if not app_mode:
            try:
                status = await self._remote.status([found.info_hash])
            except RemoteError:
                log.info("Pasted magnet: the torrent program didn't answer")
                raise PasteRefused("failed", t(NOT_ANSWERING, program=program)) from None
            if any(task.info_hash == found.info_hash for task in status.tasks):
                raise PasteRefused("already_there", t(ALREADY_THERE, program=program))
        try:
            await self._downloads.send_magnet(magnet, found.info_hash, movie=looks_like_film(found.name))
        except NoTorrentProgram as exc:
            raise PasteRefused("no_program", str(exc)) from None
        except RemoteError as exc:
            log.info("Pasted magnet: the torrent program refused (%s)", type(exc).__name__)
            text = TURNED_DOWN if isinstance(exc, ReleaseRefused) else NOT_ANSWERING
            raise PasteRefused("failed", t(text, program=program)) from None
        except GrabError:
            log.info("Pasted magnet: the torrent program couldn't be opened")
            raise PasteRefused("failed", t(NOT_OPENED)) from None
        if not app_mode:
            self._pasted.add(found.info_hash)
        log.info("Pasted magnet: sent (%s)", "opened" if app_mode else "program")
        return found.name
