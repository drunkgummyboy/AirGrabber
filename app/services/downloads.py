"""Grabbing a release, in the user's chosen `DownloadMode`.

FOLDER: a .torrent file into the watch folder, else the magnet to the remote torrent program.
APP: the .torrent (kept in an app-owned cache folder) or else a magnet is opened with the
torrent program Windows has registered for it.
REMOTE: the .torrent or else a magnet is sent to the torrent program on a NAS or another
computer (Download Station, qBittorrent or Transmission: `RemoteDownloads`).

In FOLDER mode a program (often a NAS's Download Station) watches `Settings.download_dir`, so a
`.torrent` file written there is the normal path (as in 1.x). Only when no `.torrent` can be
had — the indexer gave no direct link (or it failed) and itorrents.org has no cached copy of the
info hash, which is common for brand-new releases — is the magnet link sent to the remote
torrent program set up in Settings.

Films may have a place of their own: `movie_download_dir` (FOLDER) and `movie_remote_destination`
(the remote program, REMOTE and FOLDER's magnets); empty = the same place as everything else.
`GrabTarget.media_type` tells a film from an episode. APP mode has no place to choose.

A magnet can't be looked into before it starts: every magnet sent to the remote program is
handed to the `subscribe_magnets` listeners by its info hash (the magnet guard, app/services/
program_guard.py, watches the program until the task's files are known).

Direct download links may embed an indexer/Prowlarr API key: they are never logged or shown,
and neither are magnet links.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import tempfile
import zlib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from app.database import HistoryRepository
from app.i18n import N_, t
from app.models import (
    DownloadMode,
    DownloadRecord,
    GrabOutcome,
    GrabResult,
    GrabTarget,
    MediaType,
    RemoteKind,
    Settings,
    TorrentApp,
    TorrentRelease,
)
from app.services.by_hand import ByHand
from app.services.remote import ReleaseRefused, magnet_hash
from app.services.remote_downloads import RemoteDownloads
from app.services.settings import SettingsService
from app.services.torrent_app import find_torrent_app
from app.services.torrent_file import torrent_problem
from app.services.torrent_files import program_inside

log = logging.getLogger(__name__)

DownloadListener = Callable[[], None]
GrabListener = Callable[[GrabTarget], None]
MagnetListener = Callable[[str], None]  # the info hash of a magnet sent to the remote program
Opener = Callable[[str], None]  # opens a file path or magnet link with its Windows handler

ITORRENTS_URL = "https://itorrents.org/torrent/{}.torrent"  # hash in UPPERCASE hex
# itorrents.org often has no copy of a new release, or is slow to say so: a short wait of its own
# (instead of the shared client's 10 s) before the grab goes on with the magnet.
ITORRENTS_TIMEOUT = httpx.Timeout(4.0, connect=3.0)
MAX_TORRENT_BYTES = 10 * 1024 * 1024
MAX_NAME_LENGTH = 120
TORRENT_CACHE_KEEP = 50  # .torrent files kept in the APP-mode cache folder
# The messages are raised through t().
NO_TORRENT_APP = N_(
    "No torrent program is set up on this PC. Install one, such as qBittorrent, or choose "
    'another option under "Torrent program" in Settings.'
)
NO_REMOTE_FALLBACK = N_(
    "No .torrent file is available for this release, and no torrent program on a NAS or "
    "another computer is set up in Settings to send its magnet link to."
)
NO_LINK = N_("No .torrent file or magnet link is available for this release.")
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
    ),
    "Accept": "application/x-bittorrent, application/octet-stream;q=0.9, */*;q=0.8",
}
_MAX_REDIRECTS = 5
_FORBIDDEN_CHARS = re.compile(r'[<>:"/\\|?*]')
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)


PROGRAM_IN_TORRENT = N_(
    "This download holds a program ({suffix}) instead of just a video, so it wasn't started."
)
PROGRAM_IN_TORRENT_BEFORE = N_(
    "This download was caught holding a program instead of just a video before, so it wasn't "
    "started."
)
REFUSED_KEEP = 500  # refused releases' info hashes kept (Settings.refused_hashes)


class GrabError(Exception):
    """A release could not be grabbed (user-facing text). A plain GrabError is the torrent
    program's or the folder's (none set up, can't be opened or written): another release would
    fail the same way. A `ReleaseError` belongs to the one release."""


class ReleaseError(GrabError):
    """A failure of this one release, not of the program or folder: no link at all, or no
    .torrent to be had (none from its link nor itorrents.org, or one that fails the strict check)
    and nothing to send its magnet to. A one-click download tries its next pick; the automatic
    downloads move on to the next episode."""


# What belongs to the one release, whoever noticed: AirGrabber (ReleaseError) or the remote
# program turning it down (ReleaseRefused, a RemoteError).
RELEASE_FAILURES: tuple[type[Exception], ...] = (ReleaseError, ReleaseRefused)


class NoTorrentProgram(GrabError):
    """A pasted magnet link (`DownloadService.send_magnet`) has nowhere to go: no torrent program is set up."""


class ProgramInTorrent(ReleaseError):
    """A release's .torrent holds a program (app/services/torrent_files.py): malware dressed up as
    a video. It is never handed on; a one-click download tries the next best release. Its info
    hash is remembered (`Settings.refused_hashes`), so it is refused again later even when its
    .torrent can't be fetched and only its magnet (which can't be looked into) is at hand.

    A magnet that went out (no .torrent to be had) is checked afterwards instead: the magnet
    guard (app/services/program_guard.py) watches the remote program until the task's files are
    known and removes a task that holds a program, its hash remembered here the same way."""


class DownloadService:
    def __init__(
        self,
        http: httpx.AsyncClient,
        history: HistoryRepository,
        settings: SettingsService,
        remote: RemoteDownloads,
        torrent_cache: Path,
        *,
        find_app: Callable[[], TorrentApp | None] = find_torrent_app,
        opener: Opener | None = None,
    ) -> None:
        self._http = http
        self._history = history
        self._settings = settings
        self._remote = remote  # the torrent program on a NAS or another computer
        self._torrent_cache = torrent_cache  # APP mode: .torrent files handed to the program
        self._find_app = find_app
        self._opener: Opener = opener or open_with_default_program
        self._listeners: list[DownloadListener] = []
        self._grab_listeners: list[GrabListener] = []
        self._magnet_listeners: list[MagnetListener] = []
        self._by_hand: ByHand | None = None
        self._on_picked: Callable[[GrabTarget], None] | None = None

    def use_picked(self, listener: Callable[[GrabTarget], None] | None) -> None:
        """`listener` hears each pick of the person's own (deleted_marks.py: a title they had deleted is wanted again)."""
        self._on_picked = listener

    def use_by_hand(self, by_hand: ByHand | None) -> None:
        """Hand over the memory of which titles the person picked (app/services/by_hand.py)."""
        self._by_hand = by_hand

    def picked(self, target: GrabTarget) -> None:
        """The person picked the download just grabbed for `target` (a chosen release, their own
        Download / Download again click): an upgrade of it may replace its old copy by itself.
        Automatic downloads and a stuck download's swap never call this."""
        if self._by_hand is not None:
            self._by_hand.mark(target)
        if self._on_picked is not None:
            self._on_picked(target)

    def subscribe(self, listener: DownloadListener) -> Callable[[], None]:
        """Call `listener` after every successful grab. Returns a function that unsubscribes it."""
        self._listeners.append(listener)
        subscribed = True

        def unsubscribe() -> None:
            nonlocal subscribed
            if subscribed:
                subscribed = False
                self._listeners.remove(listener)

        return unsubscribe

    def subscribe_grabs(self, listener: GrabListener) -> Callable[[], None]:
        """Call `listener` with the target of every successful grab, before the `subscribe`
        listeners hear of it. Returns a function that unsubscribes it."""
        self._grab_listeners.append(listener)
        subscribed = True

        def unsubscribe() -> None:
            nonlocal subscribed
            if subscribed:
                subscribed = False
                self._grab_listeners.remove(listener)

        return unsubscribe

    def subscribe_magnets(self, listener: MagnetListener) -> Callable[[], None]:
        """Call `listener` with the info hash of every magnet sent to the remote program (REMOTE
        mode's magnets, FOLDER mode's magnet fallback), once the grab is in the history; never
        for a .torrent (looked into before it went) or APP mode. Returns a function that
        unsubscribes it."""
        self._magnet_listeners.append(listener)
        subscribed = True

        def unsubscribe() -> None:
            nonlocal subscribed
            if subscribed:
                subscribed = False
                self._magnet_listeners.remove(listener)

        return unsubscribe

    def _notify(self, target: GrabTarget) -> None:
        for grab_listener in list(self._grab_listeners):
            try:
                grab_listener(target)
            except Exception:
                log.exception("Grab listener %r failed", grab_listener)
        self._tell_listeners()

    def _tell_listeners(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("Download listener %r failed", listener)

    async def has_grabbed(self, target: GrabTarget) -> bool:
        """Whether the download history has `target`: the film, the episode or its season's
        pack, or (a season target) the season pack."""
        if target.media_type is MediaType.MOVIE:
            return await self._history.has_movie(target.media_id)
        assert target.season is not None  # GrabTarget requires it for TV
        return await self._history.has_episode(target.media_id, target.season, target.episode)

    async def grabs_of(self, target: GrabTarget) -> list[DownloadRecord] | None:
        """Every grab in the download history for `target`'s film, episode or season pack (the
        phone's "You have this one", `had_release.grabs_for`), read in one go; None when the history
        can't be read."""
        from app.services.had_release import grabs_for

        try:
            grabs = await self._history.every_grab()
        except Exception as exc:
            log.warning("Could not read the download history (%s)", type(exc).__name__)
            return None
        return grabs_for(grabs, target)

    async def grabbed_since(self, target: GrabTarget, since: datetime) -> bool:
        """`has_grabbed`, counting only grabs made at or after `since` (a grab of the last
        moments)."""
        if target.media_type is MediaType.MOVIE:
            return await self._history.movie_grabbed_since(target.media_id, since)
        assert target.season is not None  # GrabTarget requires it for TV
        return await self._history.has_episode(
            target.media_id, target.season, target.episode, since
        )

    async def film_grabbed_since(self, movie_id: int, since: datetime) -> bool:
        """Whether the download history holds a grab of the film made at or after `since`."""
        return await self._history.movie_grabbed_since(movie_id, since)

    async def grab(self, release: TorrentRelease, target: GrabTarget) -> GrabResult:
        """Grab the release the way `Settings.download_mode` says; record it in the download
        history and notify listeners.

        FOLDER: save the .torrent into the watch folder, or else send its magnet to the remote
        torrent program. APP: open the .torrent (or else a magnet) in the user's torrent
        program. REMOTE: send the .torrent (or else a magnet) to the remote torrent program.

        Raises GrabError, or RemoteError when the remote program can't be reached or refuses.
        The grab counts as done once the file is written or opened or the task created: a
        failure to record it afterwards is logged, not raised, so the user isn't invited to
        grab it twice.
        """
        mode = self._settings.current.download_mode
        movie = target.media_type is MediaType.MOVIE  # to the films folder, when there is one
        magnet_sent = False  # a magnet went to the remote program: the guard watches it
        if mode is DownloadMode.APP:
            result, saved_path, info_hash = await self._grab_in_app(release)
        elif mode is DownloadMode.REMOTE:
            result, saved_path, info_hash, magnet_sent = await self._grab_remote(
                release, movie=movie
            )
        else:
            result, saved_path, info_hash, magnet_sent = await self._grab_to_folder(
                release, movie=movie
            )

        record = DownloadRecord(
            media_type=target.media_type,
            media_id=target.media_id,
            season=target.season,
            episode=target.episode,
            release_title=release.title,
            info_hash=info_hash,
            source=release.source,
            size_bytes=release.size_bytes or None,
            saved_path=saved_path,
        )
        try:
            await self._history.add(record)
        except Exception:
            log.exception("Could not record the grab of %r in the download history", release.title)
        if magnet_sent and info_hash:
            for magnet_listener in list(self._magnet_listeners):
                try:
                    magnet_listener(info_hash)
                except Exception:
                    log.exception("Magnet listener %r failed", magnet_listener)
        await self.learn_groups()
        self._notify(target)
        return result

    async def send_magnet(self, magnet: str, info_hash: str, *, movie: bool = False) -> None:
        """Send a magnet link the person pasted (app/services/magnet_paste.py has checked it): the way a grab's
        magnet goes, but with no release, no history row and no grab listeners (nothing is known of a show or
        film). The page's listeners hear of it, and in REMOTE and FOLDER mode the magnet guard watches `info_hash`.
        Raises NoTorrentProgram, GrabError, RemoteError. Never logs `magnet`."""
        if self._settings.current.download_mode is DownloadMode.APP:
            app = await asyncio.to_thread(self._find_app)
            if app is None:
                raise NoTorrentProgram(t(NO_TORRENT_APP))
            await self._open(magnet, app)
            log.info("Pasted magnet: opened in %s", app.name)
        else:
            if not self._remote.configured:
                raise NoTorrentProgram(_remote_not_set_up(self._remote.kind))
            client = self._remote.client()
            await client.add_magnet(magnet, movie=movie)
            log.info("Pasted magnet: sent to %s", client.kind.program)
            for magnet_listener in list(self._magnet_listeners):
                try:
                    magnet_listener(info_hash)
                except Exception:
                    log.exception("Magnet listener %r failed", magnet_listener)
        self._tell_listeners()

    async def avoided(self, record: DownloadRecord) -> tuple[str, ...]:
        """What swapping `record` (a stuck download) leaves out: every release fetched for its
        episode, season pack or film so far (`stuck_downloads.avoided`)."""
        from app.services.stuck_downloads import avoided

        try:
            grabs = await self._history.every_grab()
        except Exception:
            log.exception("Could not read the download history")
            grabs = []
        return avoided(grabs, record)

    async def tried_enough(self, record: DownloadRecord) -> bool:
        """Whether swapping `record` (a stuck download) again is pointless: its title was fetched
        several times this week already and none arrived (`stuck_downloads.tried_enough`)."""
        from datetime import UTC

        from app.services.stuck_downloads import tried_enough

        try:
            grabs = await self._history.every_grab()
        except Exception:
            log.exception("Could not read the download history")
            return False
        return tried_enough(grabs, record, datetime.now(UTC))

    async def learn_groups(self) -> None:
        """Learn the release groups whose grabs the user kept from the whole history
        (`learned_groups`, app/services/release_groups.py) into the settings. Never raises: a
        failure only keeps the groups learned before."""
        from app.services.release_groups import learned_groups

        try:
            grabs = await self._history.every_grab()
            learned = learned_groups(grabs, self._settings.current.blocked_groups)
            if learned != self._settings.current.learned_groups:
                await self._settings.update(learned_groups=learned)
                log.info("Learned %d trusted release group(s)", len(learned))
        except Exception:
            log.exception("Could not learn the release groups from the download history")

    async def _grab_in_app(self, release: TorrentRelease) -> tuple[GrabResult, str, str | None]:
        """Open the .torrent (saved in the cache folder) or else a magnet in the torrent program.

        Returns (result, history saved_path, info hash). The remote program is not used.
        """
        app = await asyncio.to_thread(self._find_app)
        if app is None:
            raise GrabError(t(NO_TORRENT_APP))  # before downloading anything
        content, magnet, info_hash = await self._obtain(
            release, _magnet_or_none(release.magnet_uri)
        )
        message = t("Opened in your torrent program")
        if content is not None:
            path = await self._save_to_cache(content, release.title)
            # Where the file really is: the Microsoft Store's Python writes AppData into its own
            # private copy, which the torrent program can't see under the usual name.
            path = Path(await asyncio.to_thread(os.path.realpath, path))
            # A .torrent opens in the program Windows has for .torrent files.
            files_app = app if app.torrent_files is None else TorrentApp(name=app.torrent_files)
            await self._open(str(path), files_app)
            await self._prune_cache()
            log.info("Grabbed %r: opened %s in %s", release.title, path.name, files_app.name)
            result = GrabResult(outcome=GrabOutcome.OPENED, path=str(path), message=message)
            return result, files_app.name, info_hash
        if magnet is None and info_hash:
            magnet = build_magnet(info_hash, release.title)
        if magnet is None:
            raise ReleaseError(t(NO_LINK))
        await self._open(magnet, app)
        log.info("Grabbed %r: magnet opened in %s", release.title, app.name)
        return GrabResult(outcome=GrabOutcome.OPENED, message=message), app.name, info_hash

    async def _grab_remote(
        self, release: TorrentRelease, *, movie: bool
    ) -> tuple[GrabResult, str, str | None, bool]:
        """Send the .torrent (direct link, then itorrents.org) or else a magnet (the release's
        own, a Prowlarr redirect, or one built from the hash) to the remote torrent program; a
        film (`movie`) to its films destination when Settings has one.

        Returns (result, history saved_path = the program's name, info hash, whether a magnet
        went: the info hash then always set, from the magnet when the release had none).
        """
        if not self._remote.configured:
            raise GrabError(_remote_not_set_up(self._remote.kind))  # before any download
        client = self._remote.client()
        name = client.kind.program
        content, magnet, info_hash = await self._obtain(
            release, _magnet_or_none(release.magnet_uri)
        )
        magnet_sent = False
        if content is not None:
            await client.add_torrent(
                content, f"{safe_filename(release.title)}.torrent", movie=movie
            )
            log.info("Grabbed %r: .torrent sent to %s", release.title, name)
        else:
            if magnet is None and info_hash:
                magnet = build_magnet(info_hash, release.title)
            if magnet is None:
                raise ReleaseError(t(NO_LINK))
            await client.add_magnet(magnet, movie=movie)
            log.info("Grabbed %r: magnet sent to %s", release.title, name)
            info_hash = info_hash or magnet_hash(magnet)
            magnet_sent = info_hash is not None
        sent = GrabResult(outcome=GrabOutcome.SENT, message=t("Sent to {program}", program=name))
        return sent, name, info_hash, magnet_sent

    async def _obtain(
        self, release: TorrentRelease, magnet: str | None
    ) -> tuple[bytes | None, str | None, str | None]:
        """(.torrent bytes or None, magnet or None, info hash): the release's direct link first
        (which may redirect to a magnet), then itorrents.org by info hash."""
        info_hash = release.info_hash
        download_url = release.download_url or ""
        content: bytes | None = None

        if _is_http(download_url):
            content, redirect_magnet = await self._fetch_torrent(
                download_url, release.source, info_hash
            )
            if redirect_magnet and magnet is None:  # e.g. Prowlarr links to magnet-only sources
                magnet = redirect_magnet
                info_hash = info_hash or _magnet_hash(redirect_magnet)
        elif _magnet_or_none(download_url) and magnet is None:
            magnet = download_url
            info_hash = info_hash or _magnet_hash(download_url)

        self._refuse_known(release, info_hash or (_magnet_hash(magnet) if magnet else None))
        if content is None and info_hash:
            content, _ = await self._fetch_torrent(
                ITORRENTS_URL.format(info_hash.upper()),
                "itorrents.org",
                info_hash,
                timeout=ITORRENTS_TIMEOUT,
            )
        if content is not None and (suffix := program_inside(content)) is not None:
            log.warning("Refused %r: its torrent holds a %s file", release.title, suffix)
            if info_hash:
                await self.remember_refused(info_hash)
            raise ProgramInTorrent(t(PROGRAM_IN_TORRENT, suffix=suffix))
        return content, magnet, info_hash

    def _refuse_known(self, release: TorrentRelease, info_hash: str | None) -> None:
        """Raise ProgramInTorrent for a release caught holding a program before (its hash in
        `Settings.refused_hashes`): its .torrent may be out of reach now, and a magnet can't be
        looked into."""
        if info_hash and info_hash.casefold() in self._settings.current.refused_hashes:
            log.warning("Refused %r: its torrent held a program before", release.title)
            raise ProgramInTorrent(t(PROGRAM_IN_TORRENT_BEFORE))

    async def remember_refused(self, info_hash: str) -> None:
        """Keep `info_hash` in `Settings.refused_hashes` (newest first), so the release is never
        sent again (the magnet guard's too). Never raises: a failure only means the release is
        looked into again next time."""
        key = info_hash.casefold()
        kept = self._settings.current.refused_hashes
        try:
            await self._settings.update(
                refused_hashes=(key, *(h for h in kept if h != key))[:REFUSED_KEEP]
            )
        except Exception:
            log.exception("Could not remember a refused release")

    async def _grab_to_folder(
        self, release: TorrentRelease, *, movie: bool
    ) -> tuple[GrabResult, str, str | None, bool]:
        """Save the .torrent into the watch folder, or else send the magnet to the remote
        torrent program (when one is set up); a film (`movie`) into the films folder, or to the
        program's films destination, when Settings has one.

        Returns (result, history saved_path, info hash, whether a magnet went: as
        `_grab_remote`).
        """
        content, magnet, info_hash = await self._obtain(release, _magnet_or_none(release.magnet))
        magnet_sent = False

        if content is not None:
            path = await self._save(content, release.title, movie=movie)
            saved_path = str(path)
            result = GrabResult(
                outcome=GrabOutcome.SAVED,
                path=saved_path,
                message=t("Saved {name}", name=path.name),
            )
            log.info("Grabbed %r: saved %s", release.title, path)
        elif not self._remote.configured:
            raise ReleaseError(t(NO_REMOTE_FALLBACK))
        elif magnet is None:
            raise ReleaseError(
                t(
                    "No .torrent file is available for this release, and it has no magnet "
                    "link to send to {program}.",
                    program=self._remote.kind.program,
                )
            )
        else:
            client = self._remote.client()
            saved_path = client.kind.program
            await client.add_magnet(magnet, movie=movie)
            result = GrabResult(
                outcome=GrabOutcome.SENT, message=t("Sent to {program}", program=saved_path)
            )
            log.info("Grabbed %r: magnet sent to %s", release.title, saved_path)
            info_hash = info_hash or magnet_hash(magnet)
            magnet_sent = info_hash is not None
        return result, saved_path, info_hash, magnet_sent

    async def _open(self, target: str, app: TorrentApp) -> None:
        """Hand a file path or magnet to its Windows handler. Never logs `target` (magnets)."""
        try:
            await asyncio.to_thread(self._opener, target)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            raise GrabError(
                t("Couldn't open this release in {program}: {reason}", program=app.name, reason=reason)
            ) from None

    async def _save_to_cache(self, content: bytes, title: str) -> Path:
        directory = self._torrent_cache
        try:
            return await asyncio.to_thread(_write_torrent, directory, safe_filename(title), content)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
        raise GrabError(
            t("Can't write the .torrent file to {folder}: {reason}", folder=directory, reason=reason)
        )

    async def _prune_cache(self) -> None:
        try:
            await asyncio.to_thread(prune_torrent_cache, self._torrent_cache, TORRENT_CACHE_KEEP)
        except OSError:
            log.warning("Could not prune the torrent cache folder", exc_info=True)

    async def _fetch_torrent(
        self,
        url: str,
        label: str,
        info_hash: str | None,
        *,
        timeout: httpx.Timeout | None = None,
    ) -> tuple[bytes | None, str | None]:
        """GET a .torrent file, following up to five redirects by hand.

        Returns (torrent bytes, None), or (None, magnet) when the link redirects to a magnet
        link, or (None, None). The file must pass `torrent_problem` (for `info_hash` when it is
        known): a damaged file or one for another torrent counts as no file. Failures are
        logged by `label` and reason only: the URL may hold an API key. `timeout` replaces the
        shared client's timeouts for each of these requests.
        """
        request_timeout = httpx.USE_CLIENT_DEFAULT if timeout is None else timeout
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            body = bytearray()
            failure = ""
            next_url: str | None = None
            try:
                async with self._http.stream(
                    "GET",
                    current,
                    headers=BROWSER_HEADERS,
                    follow_redirects=False,
                    timeout=request_timeout,
                ) as response:
                    if response.is_redirect:
                        location = response.headers.get("Location", "").strip()
                        if _magnet_or_none(location):
                            return None, location
                        next_url = str(response.request.url.join(location))
                    elif not response.is_success:
                        failure = f"HTTP {response.status_code}"
                    elif _declared_length(response) > MAX_TORRENT_BYTES:
                        failure = "file too large"
                    else:
                        async for chunk in response.aiter_bytes():
                            body += chunk
                            if len(body) > MAX_TORRENT_BYTES:
                                failure = "file too large"
                                break
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                failure = type(exc).__name__
            if next_url is not None:
                current = next_url
                continue
            if failure:
                log.info("No .torrent file from %s (%s)", label, failure)
                return None, None
            content = _maybe_gunzip(bytes(body))
            if content is None:
                log.info("No .torrent file from %s (the reply is not a torrent file)", label)
                return None, None
            problem = torrent_problem(content, info_hash)
            if problem is not None:
                log.info("No .torrent file from %s (not a valid torrent: %s)", label, problem)
                return None, None
            return content, None
        log.info("No .torrent file from %s (too many redirects)", label)
        return None, None

    async def _save(self, content: bytes, title: str, *, movie: bool) -> Path:
        directory = watch_folder(self._settings.current, movie=movie)
        try:
            return await asyncio.to_thread(_write_torrent, directory, safe_filename(title), content)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
        raise GrabError(
            t("Can't write to the download folder {folder}: {reason}", folder=directory, reason=reason)
        )


def open_with_default_program(target: str) -> None:
    """Open a file or a magnet link with its registered Windows handler. Blocking."""
    startfile = getattr(os, "startfile", None)
    if startfile is None:
        raise OSError(0, t("Opening torrents is only supported on Windows"))
    startfile(target)


def watch_folder(settings: Settings, *, movie: bool) -> Path:
    """Where FOLDER mode saves a grab's .torrent: a film in `movie_download_dir` when that is
    set, everything else (and a film without it) in `download_dir`."""
    if movie and settings.movie_download_dir is not None:
        return settings.movie_download_dir
    return settings.download_dir


def _remote_not_set_up(kind: RemoteKind) -> str:
    if kind is RemoteKind.SYNOLOGY:
        return t(
            "{program} isn't set up yet: enter its address, user name and password in Settings.",
            program=kind.program,
        )
    return t("{program} isn't set up yet: enter its address in Settings.", program=kind.program)


def build_magnet(info_hash: str, title: str) -> str:
    return f"magnet:?xt=urn:btih:{info_hash}&dn={quote(title, safe='')}"


def prune_torrent_cache(directory: Path, keep: int) -> None:
    """Delete all but the `keep` newest .torrent files in `directory`. Blocking."""
    if not directory.is_dir():
        return
    files: list[tuple[float, Path]] = []
    for path in directory.glob("*.torrent"):
        with contextlib.suppress(OSError):
            files.append((path.stat().st_mtime, path))
    files.sort(key=lambda item: item[0], reverse=True)
    for _, path in files[keep:]:
        with contextlib.suppress(OSError):
            path.unlink()


def safe_filename(title: str) -> str:
    """A file name stem (no extension) from a release title, safe on Windows and NAS shares."""
    text = _CONTROL_CHARS.sub(" ", _FORBIDDEN_CHARS.sub("", title))
    text = " ".join(text.split()).strip(" .")
    text = text[:MAX_NAME_LENGTH].rstrip(" .")
    if not text:
        return "torrent"
    if text.split(".", 1)[0].upper() in _WINDOWS_DEVICE_NAMES:
        text = f"_{text}"[:MAX_NAME_LENGTH]
    return text


def _write_torrent(directory: Path, stem: str, content: bytes) -> Path:
    """Write atomically (temp file + os.replace) under the first free '<stem>[ (n)].torrent'."""
    directory.mkdir(parents=True, exist_ok=True)
    # The temp name doesn't end in .torrent, so the watch folder never sees a partial file.
    handle, temp = tempfile.mkstemp(dir=directory, prefix=".airgrabber-", suffix=".part")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        target = _free_path(directory, stem)
        os.replace(temp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    return target


def _free_path(directory: Path, stem: str) -> Path:
    candidate = directory / f"{stem}.torrent"
    number = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({number}).torrent"
        number += 1
    return candidate


def _is_http(url: str) -> bool:
    return url.lower().startswith(("http://", "https://"))


def _magnet_or_none(link: str | None) -> str | None:
    return link if link and link[:7].lower() == "magnet:" else None


def _magnet_hash(magnet: str) -> str | None:
    """The info hash in a magnet link, in the canonical form TorrentRelease uses."""
    try:
        return TorrentRelease(title="magnet", source="magnet", magnet_uri=magnet).info_hash
    except ValidationError:
        return None


def _declared_length(response: httpx.Response) -> int:
    try:
        return int(response.headers.get("Content-Length", "0"))
    except ValueError:
        return 0


def _maybe_gunzip(data: bytes) -> bytes | None:
    """Some torrent caches serve gzip without saying so (no Content-Encoding header)."""
    if not data.startswith(b"\x1f\x8b"):
        return data
    try:
        inflater = zlib.decompressobj(wbits=31)
        content = inflater.decompress(data, MAX_TORRENT_BYTES + 1)
    except zlib.error:
        return None
    return content if len(content) <= MAX_TORRENT_BYTES else None
