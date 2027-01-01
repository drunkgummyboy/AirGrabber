"""Stage 4: playing through the server (docs/companion/2026-11-29-play-contract.md; `/v1/hello` says
`"play": true`): `GET /v1/play/{key}` and `POST /v1/play/{key}/progress`, for the standalone
player's host (app/player_host) and later any app.

A key is a Plex video's (`plex:<ratingKey>`) or a folder library video's (playing.py's item,
`movie:<tmdb>` / `episode:<tmdb>:<season>:<episode>`). The answer is what the player needs:
where to start (Plex's viewOffset, or the device's person's folder place), the file as the
asker can open it (`source.path`: the server's own path, only to a device on this PC, asked over
loopback; `source.url`: a play link, play_links.py), Plex's intro / credits markers, Settings'
Always pick, the subtitle files next to it, and for an episode the show's episodes from both
places (`merged_episodes`: one per episode, the folder copy where both have one, specials last).

A folder episode has no intro / credits markers of its own; its Plex twin's (same show by TMDB id, same
season and episode) are taken when the two copies are the same length to within MARKER_MARGIN_MS
(the folder file's length as ffprobe says it, Plex's as it lists it), else there are none: another cut
or release would put the times in the wrong place (docs/companion/2026-12-26-tv-episodes-contract.md).

Progress is what the PC's own player host reports (app/ui/media_player.py): a Plex video's
timeline (Continue watching), watched once at WATCHED_SHARE or when the host says so (the
next-episode countdown moved on); a folder video's place and mark for the device's person
(`FolderPlaying.report` / `mark_watched`). A Plex failure is 502 `plex_unreachable`.

`POST /v1/play/{key}/subtitles` and `POST /v1/play/file/subtitles` take an optional `"other": true` (2026-12-29,
docs/companion/2026-12-29-other-subtitles-contract.md): another subtitle for a language that is there, saved beside
the old one as `<stem>.<lang>.2.srt` …; the answer is as before, with `no_more` when there are no others. `GET
/v1/play/{key}` says `"other_subtitles": true` when MediaForge can do it. A subtitle with only the foreign lines
is `forced` by what is in the file too (MediaForge's `foreign_names`), and each language's newest file comes first.

`POST /v1/play/file/subtitles {"path", "language"}` (added 2026-12-01, the hub's (A)): the standalone player's
Find subtitles for a file it opened from Explorer (file mode: no device token). Only from a loopback TCP peer
(`Request.peer_address`) that sends this run's file-mode secret (this-pc.json's `file_secret`) in
FILE_SECRET_HEADER, on Windows, at most FILE_ASKS a minute; the path an absolute, existing file with a video
suffix. MediaForge's one try with the file name's identity (app/services/subtitle_identity.py, as the PC's
player), which writes only `<stem>.<lang>.srt` beside it; the answer as `…/{key}/subtitles`', its `path` always
(a loopback asker). 409 `failed` while MediaForge isn't running. Never logged: the path, the name, the language.

Every disk read (finding the file, listing its folder) is in a thread under a time limit: a
share asleep is 504 `folder_timeout`, never a request that hangs. Logs give counts, the kind of a
failure and a Plex ratingKey at most (`logged_key`); never a path, link, address or title.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import quote

from app.i18n import N_, t
from app.models import MediaType, PairedPhone, Settings
from app.models.plex import PlexTitle, PlexTracks, PlexVideo
from app.models.settings import SUBTITLE_LANGUAGES
from app.services.folder_library.playing import (
    WATCHED_SHARE,
    canonical_item,
    is_folder_video,
    logged_key,
    parse_item,
)
from app.services.folder_library.scan import READ_TIMEOUT_S
from app.services.local_files import VIDEO_SUFFIXES
from app.services.subtitle_identity import file_identity
from app.services.folder_library.sidecars import CONTENT_TIMEOUT_S, Sidecar, judged, names_in, sidecars
from app.services.phone.play_links import Addresses, PlayLinks, link_host, no_addresses
from app.services.phone.play_tracks import merged_subtitles, plays, sound_list
from app.services.phone.start_audio import start_audio
from app.services.phone.whos_who import WhoContext, WhosWho
from app.services.playing_now import PlayingNow
from app.services.phone.track_book import TrackBook
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    folder_timeout,
    is_loopback,
)
from app.services.playback import Located, PlayOutcome, PlayProblem, merged_episodes
from app.services.plex import FOLDER_KEY_PREFIX, PlayState, PlexError, PlexPlayItem

log = logging.getLogger(__name__)

PLEX_PREFIX = "plex:"
MARKER_MARGIN_MS = 2000  # two copies this close in length share their intro / credits times
_STATES: frozenset[str] = frozenset({"playing", "paused", "stopped"})
_STREAMED = ("srt", "vtt")  # the subtitles a play link carries, as WebVTT
_MOST_MS = 10**10
_DONE = Reply(204, {})
TimedOut = Literal["timed_out"]

NOT_THERE_TEXT = N_("AirGrabber can't find that video any more, so choose another one.")
# The standalone player's file mode (`/v1/play/file/subtitles`).
FILE_SECRET_HEADER = "x-airgrabber-file-secret"  # this-pc.json's `file_secret` (this_pc.py)
FILE_ASKS = 10  # a minute
FILE_PATH_LONGEST = 1024
FILE_NOT_LOCAL_TEXT = N_("Only AirGrabber's player on this PC can ask for that.")
FILE_NOT_HERE_TEXT = N_("Subtitles for a file from Explorer can only be found on Windows.")
FILE_TOO_MANY_TEXT = N_("That's a lot of subtitle searches at once, so wait a minute.")
FILE_NO_FORGE_TEXT = N_("MediaForge isn't running, so subtitles can't be found right now.")
PLEX_AWAY_TEXT = N_("Plex didn't answer, so try again in a moment.")
NO_PLEX_TEXT = N_("AirGrabber isn't signed in to Plex, so sign in first.")
NOT_SAVED_TEXT = N_("Plex didn't answer, so your place isn't saved there right now.")


class PlexPlay(Protocol):
    """PlexService as this page uses it."""

    @property
    def connected(self) -> bool: ...

    async def play_item(self, key: str) -> PlexPlayItem | None: ...

    async def titles(self) -> list[PlexTitle]: ...

    async def show_videos(self, show: PlexTitle) -> list[PlexVideo]: ...

    async def markers(self, key: str) -> tuple[tuple[int, int] | None, int | None]: ...

    async def report(
        self, key: str, state: PlayState, position_ms: int, duration_ms: int
    ) -> None: ...

    async def mark_watched(self, key: str) -> None: ...


class FolderPlay(Protocol):
    """FolderPlaying as this page uses it."""

    @property
    def on(self) -> bool: ...

    async def titles(self) -> list[PlexTitle]: ...

    async def film_video(self, title: PlexTitle, *, profile_id: int) -> PlexVideo | None: ...

    async def show_videos(self, title: PlexTitle, *, profile_id: int) -> list[PlexVideo]: ...

    async def watched_items(self, *, profile_id: int) -> set[str]: ...

    async def report(
        self, video: PlexVideo, position_ms: int, duration_ms: int | None, *, profile_id: int
    ) -> None: ...

    async def mark_watched(self, video: PlexVideo, *, profile_id: int) -> None: ...


class Locate(Protocol):
    """PlaybackService's `locate`: a Plex video's file from this PC."""

    async def __call__(self, title: PlexTitle, video: PlexVideo) -> Located | PlayOutcome: ...


OriginalOf = Callable[[MediaType, int | None], Awaitable[str | None]]
"""A title's original language by its TMDB id (a show's for an episode); None: unknown, never an error."""
OwnFile = Callable[[str], Awaitable[Path | TimedOut | None]]
FileLength = Callable[[Path], Awaitable[int | None]]
"""A video file's length in milliseconds as ffprobe says it; None when it can't say."""


class _Refused(Exception):
    def __init__(self, reply: Reply) -> None:
        super().__init__(reply.status)
        self.reply = reply


def _who_context(body: dict[str, Any], path: Path | None, tmdb_id: int | None) -> WhoContext:
    """A play answer's body as whos_who.py wants the video."""
    return WhoContext(
        key=body["key"],
        kind=body["kind"],
        title=body["title"],
        tmdb_id=tmdb_id,
        season=body["season"],
        episode=body["episode"],
        path=path,
        duration_ms=body["duration_ms"],
    )


def _not_there() -> _Refused:
    return _Refused(error_reply(404, "no_longer_there", t(NOT_THERE_TEXT)))


def _plex_away() -> _Refused:
    return _Refused(error_reply(502, "plex_unreachable", t(PLEX_AWAY_TEXT)))


def _ms(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < _MOST_MS


def _names_in(folder: Path) -> list[str]:
    return names_in(folder)


def _label(language: str | None) -> str:
    if not language:
        return ""
    name = SUBTITLE_LANGUAGES.get(language)
    return t(name) if name is not None else language.upper()


class PhonePlay:
    def __init__(
        self,
        settings: Callable[[], Settings],
        plex: PlexPlay,
        folders: FolderPlay,
        locate: Locate,
        own_file: OwnFile,
        play_links: PlayLinks | None,
        *,
        names_in: Callable[[Path], list[str]] = _names_in,
        subtitles: Callable[[], SubtitleFinder | None] = lambda: None,
        subtitle_beside: Callable[[Path, str], Path | None] = lambda video, code: subtitle_beside(
            video, code
        ),
        file_secret_ok: Callable[[str], bool] = lambda _secret: False,
        windows: Callable[[], bool] = lambda: sys.platform == "win32",
        clock: Callable[[], float] = time.monotonic,
        addresses: Addresses = no_addresses,
        length_of: FileLength | None = None,
        track_book: TrackBook | None = None,
        playing: PlayingNow | None = None,
        original_language: OriginalOf | None = None,
    ) -> None:
        """`original_language`: for `start_audio` (none: the answer says nothing and the apps play as before).
        `playing`: told which video is playing, paused or stopped (app/services/playing_now.py: "Move to …"
        never moves a file from under a player). `length_of`: a folder file's length (none: no intro / credits from Plex's twin).
        `settings`: the current settings (Always pick). `locate`: PlaybackService's.
        `own_file`: a folder video's best file that is there now (TIMED_OUT: a share didn't
        answer). `names_in` (blocking, run in a thread): a folder's file names; for tests.
        `addresses`: this PC's home addresses, for a caller on this PC (`link_host`)."""
        # Told when a folder video's file isn't there although its folder answered (library_check.py: the folders
        # are read again).
        self.on_file_gone: Callable[[], None] | None = None
        # Who's who (whos_who.py): told when a video starts and at each progress report (set once it exists: it
        # asks this page what a video is, `who_context`).
        self.whos_who: WhosWho | None = None
        # Send to the TV app (tv_orders.py): told what a TV app's progress reports say, to know that an order plays.
        self.tv_orders: TvProgress | None = None
        self._settings = settings
        self._plex = plex
        self._folders = folders
        self._locate = locate
        self._own_file = own_file
        self._play_links = play_links
        self._names_in = names_in
        self._subtitles = subtitles  # MediaForge's subtitle finder, once it runs
        self._subtitle_beside = subtitle_beside
        self._marked: set[tuple[int, str]] = set()  # (person, Plex key) marked watched this run
        self._file_secret_ok = file_secret_ok  # this run's file-mode secret (this_pc.py)
        self._windows = windows
        self._clock = clock
        self._addresses = addresses
        self._length_of = length_of
        self._track_book = track_book  # a folder file's own tracks, read in the background (None: not read)
        self._playing = playing
        self._original_language = original_language
        self._file_asks: deque[float] = deque()  # the file mode's asks of the last minute

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/play/{key}"): self._play,
            ("POST", "/v1/play/{key}/progress"): self._progress,
            ("POST", "/v1/play/{key}/subtitles"): self._find_subtitles,
            ("GET", "/v1/play/{key}/tracks"): self._tracks,
        }

    # -- GET -------------------------------------------------------------------------------------

    async def _video_body(self, request: Request) -> dict[str, Any] | Reply:
        """GET's body for the request's key, with its file in `_path` and its TMDB id in
        `_tmdb_id`. Raises _Refused."""
        key = request.query.get("key", "")
        person = request.phone.profile_id if request.phone is not None else 0
        if key.startswith(PLEX_PREFIX):
            rating_key = key.removeprefix(PLEX_PREFIX)
            if not (rating_key.isascii() and rating_key.isdigit()):
                return bad_request()
            return await self._plex_video(rating_key, person)
        item = canonical_item(key)
        if item is None:
            return bad_request()
        return await self._folder_video(item, person)

    async def _play(self, request: Request) -> Reply:
        try:
            body = await self._video_body(request)
            if isinstance(body, Reply):
                return body
            tmdb_id = body.pop("_tmdb_id")
            path = body.pop("_path")
            body["source"] = await self._source(request, path, body)
        except _Refused as refused:
            return refused.reply
        if self.whos_who is not None:  # in the background: Play never waits for it
            self.whos_who.started(request, _who_context(body, path, tmdb_id), body["position_ms"] or 0)
        start = await self._start_audio(MediaType.MOVIE if body["kind"] == "movie" else MediaType.TV, tmdb_id)
        if start is not None:
            body["start_audio"] = start
        body["other_subtitles"] = self._can_find_other()
        self._tell_playing(request.query.get("key", ""), "playing")
        log.info("Play: a %s for a device", body["kind"])
        return Reply(200, body)

    async def _start_audio(self, kind: MediaType, tmdb_id: int | None) -> dict[str, list[str]] | None:
        """Which sound a video starts with (start_audio.py): the title's original language from what is known,
        else asked of TMDB within a short limit (original_language.py); never delays Play, never raises."""
        if self._original_language is None:
            return None
        try:
            original = await self._original_language(kind, tmdb_id)
        except Exception as exc:  # noqa: BLE001 - Play goes on without it
            log.info("Play: the original language wasn't read (%s)", type(exc).__name__)
            original = None
        return start_audio(original, self._settings().subtitle_languages)

    async def can_play(self, request: Request) -> tuple[str, str, str, int | None] | Reply:
        """Whether the video the request's `key` names can be played for its device's person, as `GET /v1/play/{key}` says it: the
        key in its one spelling, the title, the kind ("movie" | "episode") and the TMDB id (the series' for an episode; None when
        unknown), or the answer that route would give (Send to the TV app, tv_orders.py)."""
        try:
            body = await self._video_body(request)
        except _Refused as refused:
            return refused.reply
        if isinstance(body, Reply):
            return body
        return body["key"], body["title"], body["kind"], body["_tmdb_id"]

    async def sidecars_beside(self, path: Path) -> list[Sidecar]:
        """The subtitle files beside a video, with the foreign-only ones marked forced (who's who reads them)."""
        return await self._sidecars_of(path)

    async def who_context(self, request: Request) -> WhoContext | Reply:
        """What `GET /v1/play/{key}/who` needs to know of the video asked about (whos_who.py), or the answer
        that says why not (a video that isn't there any more, a Plex that doesn't answer)."""
        try:
            body = await self._video_body(request)
        except _Refused as refused:
            return refused.reply
        if isinstance(body, Reply):
            return body
        return _who_context(body, body["_path"], body["_tmdb_id"])

    def _can_find_other(self) -> bool:
        """MediaForge can fetch another subtitle for a language that is there (an older one says nothing)."""
        finder = self._subtitles()
        return finder is not None and bool(getattr(finder, "available", True)) and bool(
            getattr(finder, "can_find_other", False)
        )

    def _tell_playing(self, key: str, state: str) -> None:
        """The player's word on `key` for the book of what plays now (a key that doesn't read: nothing)."""
        if self._playing is None:
            return
        noted = key if key.startswith(PLEX_PREFIX) else canonical_item(key)
        if noted is not None:
            self._playing.heard(noted, state)

    # -- GET …/tracks (the title page's "English sound, Dutch subtitles") -------------------------

    async def _tracks(self, request: Request) -> Reply:
        """The sound and subtitle languages of the copy ▶ Play would start, from what the PC knows without a
        slow read: Plex's stream facts (a Plex video, or the Plex copy that is the very same file: the same size
        in bytes) and the subtitle files beside the video. A folder file's own embedded tracks are never read
        here (that would be an ffprobe of the file). 404 for a video that isn't there, 502 Plex away for a Plex
        key, 504 a share asleep. Languages only; the log gets kinds."""
        key = request.query.get("key", "")
        try:
            if key.startswith(PLEX_PREFIX):
                rating_key = key.removeprefix(PLEX_PREFIX)
                if not (rating_key.isascii() and rating_key.isdigit()):
                    return bad_request()
                body = await self._plex_tracks(rating_key)
            else:
                item = canonical_item(key)
                if item is None:
                    return bad_request()
                body = await self._folder_tracks(item)
        except _Refused as refused:
            return refused.reply
        current = self._settings()
        parsed = None if key.startswith(PLEX_PREFIX) else parse_item(canonical_item(key) or "")
        start = (
            await self._start_audio(MediaType.MOVIE if parsed[0] == "movie" else MediaType.TV, parsed[1])
            if parsed is not None
            else await self._start_audio(MediaType.MOVIE, None)
        )
        body["plays"] = plays(
            body["audio"], body["subtitles"], current.always_audio, current.always_subtitles, start
        )
        log.info(
            "Play: tracks (%s): %d sound, %d subtitles",
            body["from"], len(body["audio"] or ()), len(body["subtitles"]),
        )
        return Reply(200, {"key": key, **body})

    async def _plex_tracks(self, rating_key: str) -> dict[str, Any]:
        if not self._plex.connected:
            raise _Refused(error_reply(409, "no_plex", t(NO_PLEX_TEXT)))
        try:
            found = await self._plex.play_item(rating_key)
        except PlexError as exc:
            log.info("Play: Plex didn't say about %s's tracks (%s)", rating_key, type(exc).__name__)
            raise _plex_away() from None
        if found is None:
            raise _not_there()
        return {
            "audio": sound_list(found.tracks.audio),
            "subtitles": merged_subtitles(found.tracks.subtitles, ()),
            "subtitles_complete": bool(found.tracks.audio or found.tracks.subtitles),
            "from": "plex",
            "pending": False,
        }

    async def _folder_tracks(self, item: str) -> dict[str, Any]:
        parsed = parse_item(item)
        if parsed is None or not self._folders.on:
            raise _not_there()
        kind, tmdb_id, season, number = parsed
        wanted = f"{FOLDER_KEY_PREFIX}{'movie' if kind == 'movie' else 'show'}:{tmdb_id}"
        title = next((one for one in await self._folders.titles() if one.key == wanted), None)
        if title is None:
            raise _not_there()
        found = await self._own_file(item)
        if found == "timed_out":
            log.info("Play: a %s's folder didn't answer in time", logged_key(item))
            raise _Refused(folder_timeout())
        if not isinstance(found, Path):
            self._gone()
            raise _not_there()
        beside = [(one.language or "", one.forced) for one in await self._sidecars_of(found)]
        stamp = await self._stamp(found)
        twin = await self._same_file_in_plex(title, kind, season, number, stamp[0] if stamp else None)
        if twin is not None:
            return {
                "audio": sound_list(twin.audio),
                "subtitles": merged_subtitles(twin.subtitles, beside),
                "subtitles_complete": True,
                "from": "plex_copy",
                "pending": False,
            }
        book = self._track_book
        if book is not None and stamp is not None:
            read = book.known(found, *stamp)
            if read is not None:
                return {
                    "audio": sound_list(read.audio),
                    "subtitles": merged_subtitles(read.subtitles, beside),
                    "subtitles_complete": True,
                    "from": "file",
                    "pending": False,
                }
            book.ask(found, *stamp)  # in the background: a later answer has it
        return {
            "audio": None,
            "subtitles": merged_subtitles((), beside),
            "subtitles_complete": False,
            "from": "files",
            # a read of the file is on its way (or was tried lately: the next answer says False)
            "pending": book is not None and stamp is not None and book.reading(found),
        }

    async def _stamp(self, path: Path) -> tuple[int, int] | None:
        """The file's (size, modified time in ns), within the time limit; None when it can't say."""
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                info = await asyncio.to_thread(path.stat)
        except (OSError, TimeoutError):
            return None
        return info.st_size, info.st_mtime_ns

    async def _same_file_in_plex(
        self, title: PlexTitle, kind: str, season: int | None, number: int | None, size: int | None
    ) -> PlexTracks | None:
        """Plex's stream facts of its copy of this video when that copy is the very same file (its size in
        bytes is the folder file's). None: no Plex copy, Plex not answering, another file, or no size to compare."""
        if not self._plex.connected or title.tmdb_id is None:
            return None
        try:
            plex_key: str | None = None
            if kind == "movie":
                plex_key = next(
                    (
                        one.key
                        for one in await self._plex.titles()
                        if one.kind == "movie" and one.tmdb_id == title.tmdb_id
                    ),
                    None,
                )
            else:
                videos = await self._plex_videos(await self._plex_twin(title))
                plex_key = next(
                    (one.key for one in videos if (one.season, one.episode) == (season, number)), None
                )
            if plex_key is None:
                return None
            found = await self._plex.play_item(plex_key)
        except PlexError as exc:
            log.info("Play: no Plex copy's tracks (%s)", type(exc).__name__)
            return None
        if found is None or found.tracks.size is None or size is None:
            return None
        return found.tracks if size == found.tracks.size else None

    async def _plex_video(self, rating_key: str, person: int) -> dict[str, Any]:
        if not self._plex.connected:
            raise _Refused(error_reply(409, "no_plex", t(NO_PLEX_TEXT)))
        try:
            found = await self._plex.play_item(rating_key)
        except PlexError as exc:
            log.info("Play: Plex didn't say about %s (%s)", rating_key, type(exc).__name__)
            raise _plex_away() from None
        if found is None:
            log.info("Play: Plex has no video %s", rating_key)
            raise _not_there()
        video = found.video
        title = PlexTitle(
            kind=found.kind,
            key=found.show_key or rating_key,
            title=found.show_title if found.kind == "show" else video.title,
        )
        located = await self._locate(title, video)
        if isinstance(located, PlayOutcome):
            path = self._outcome(located, video.key)
        else:
            path = Path(located.path)
        episodes: list[PlexVideo] = []
        if found.kind == "show":
            episodes = await self._episodes(
                plex=await self._plex_show(found.show_key, found.show_title),
                folders=None,
                person=person,
            )
        return self._body(
            kind="movie" if found.kind == "movie" else "episode",
            title=title.title,
            year=found.year,
            video=video,
            path=path,
            episodes=episodes,
            progress_to="plex",
            key=f"{PLEX_PREFIX}{video.key}",
            tmdb_id=None,
        )

    def _gone(self) -> None:
        if self.on_file_gone is not None:
            self.on_file_gone()

    def _outcome(self, outcome: PlayOutcome, key: str) -> Path | None:
        """Why a Plex video's file isn't here: a share asleep is 504, Plex away 502; anything
        else leaves only the play link (none either: 404 later)."""
        log.info("Play: %s's file not from this PC (%s)", logged_key(key), outcome.problem)
        if outcome.problem == PlayProblem.TIMED_OUT:
            raise _Refused(folder_timeout())
        if outcome.problem == PlayProblem.PLEX_AWAY:
            raise _plex_away()
        if outcome.problem == PlayProblem.NOT_CONNECTED:
            raise _Refused(error_reply(409, "no_plex", t(NO_PLEX_TEXT)))
        raise _not_there()

    async def _plex_show(self, show_key: str | None, show_title: str) -> PlexTitle | None:
        if show_key is None:
            return None
        for title in await self._plex.titles():
            if title.kind == "show" and title.key == show_key:
                return title
        return PlexTitle(kind="show", key=show_key, title=show_title)

    async def _folder_video(self, item: str, person: int) -> dict[str, Any]:
        parsed = parse_item(item)
        if parsed is None or not self._folders.on:
            raise _not_there()
        kind, tmdb_id, season, number = parsed
        wanted = f"{FOLDER_KEY_PREFIX}{'movie' if kind == 'movie' else 'show'}:{tmdb_id}"
        title = next((one for one in await self._folders.titles() if one.key == wanted), None)
        if title is None:
            raise _not_there()
        episodes: list[PlexVideo] = []
        twins: list[PlexVideo] = []
        if kind == "movie":
            video = await self._folders.film_video(title, profile_id=person)
        else:
            videos = await self._folders.show_videos(title, profile_id=person)
            video = next(
                (one for one in videos if (one.season, one.episode) == (season, number)), None
            )
            plex_title = await self._plex_twin(title)
            twins = await self._plex_videos(plex_title)
            episodes = await self._episodes(
                plex=plex_title, plex_videos=twins, folders=(title, videos), person=person
            )
        if video is None:
            raise _not_there()
        found = await self._own_file(item)
        if found == "timed_out":
            log.info("Play: a %s's folder didn't answer in time", logged_key(item))
            raise _Refused(folder_timeout())
        if found is None:
            self._gone()
        if kind == "episode" and isinstance(found, Path):
            video = await self._twin_markers(video, twins, found)
        return self._body(
            kind="movie" if kind == "movie" else "episode",
            title=title.title,
            year=title.year if kind == "movie" else None,
            video=video,
            path=found if isinstance(found, Path) else None,
            episodes=episodes,
            progress_to="folders",
            key=item,
            tmdb_id=title.tmdb_id,
        )

    async def _plex_twin(self, title: PlexTitle) -> PlexTitle | None:
        """Plex's title of the same show (by its TMDB id), while Plex is connected."""
        if title.tmdb_id is None or not self._plex.connected:
            return None
        for one in await self._plex.titles():
            if one.kind == "show" and one.tmdb_id == title.tmdb_id:
                return one
        return None

    async def _plex_videos(self, plex: PlexTitle | None) -> list[PlexVideo]:
        """Plex's episodes of a show; none when it has none or doesn't answer."""
        if plex is None:
            return []
        try:
            return await self._plex.show_videos(plex)
        except PlexError as exc:
            log.info("Play: a show's episodes didn't read from Plex (%s)", type(exc).__name__)
            return []

    async def _twin_markers(
        self, video: PlexVideo, twins: Sequence[PlexVideo], path: Path
    ) -> PlexVideo:
        """`video` (a folder episode) with the intro / credits times of its Plex twin, when
        the two files are the same length to within MARKER_MARGIN_MS and the times lie inside
        it; else as it is. Plex's own listing says its length and the folder file is measured
        (a place's length from an earlier play could be of a file since replaced). Never an
        error: no twin, no length, another cut, Plex not answering are all "none"."""
        twin = next(
            (one for one in twins if (one.season, one.episode) == (video.season, video.episode)),
            None,
        )
        if twin is None or twin.duration_ms <= 0 or self._length_of is None:
            return video
        length = await self._length_of(path)
        if length is None or abs(length - twin.duration_ms) > MARKER_MARGIN_MS:
            log.info(
                "Play: Plex's twin's markers not used (%s)",
                "length unknown" if length is None else "lengths differ",
            )
            return video
        try:
            intro, credits_ms = await self._plex.markers(twin.key)
        except PlexError as exc:
            log.info("Play: Plex's twin's markers not read (%s)", type(exc).__name__)
            return video
        if intro is not None and intro[1] > length:
            intro = None
        if credits_ms is not None and credits_ms > length:
            credits_ms = None
        if intro is None and credits_ms is None:
            log.info("Play: Plex's twin's markers not used (none)")
            return video
        log.info(
            "Play: Plex's twin's markers used (%s)",
            "intro and credits" if intro is not None and credits_ms is not None
            else "intro" if intro is not None else "credits",
        )
        return video.model_copy(update={"intro": intro, "credits_ms": credits_ms})

    async def _episodes(
        self,
        *,
        plex: PlexTitle | None,
        folders: tuple[PlexTitle, list[PlexVideo]] | None,
        person: int,
        plex_videos: list[PlexVideo] | None = None,
    ) -> list[PlexVideo]:
        """A show's episodes from both places (`merged_episodes`), the folders' at the person's
        places; Plex's not answering leaves the folders' only. `plex_videos`: Plex's already read."""
        if plex_videos is None:
            plex_videos = await self._plex_videos(plex)
        tmdb_id = plex.tmdb_id if plex is not None else None
        folder_videos: list[PlexVideo] = []
        if folders is not None:
            folder_title, folder_videos = folders
            tmdb_id = folder_title.tmdb_id
        elif self._folders.on and tmdb_id is not None:
            wanted = f"{FOLDER_KEY_PREFIX}show:{tmdb_id}"
            twin = next((one for one in await self._folders.titles() if one.key == wanted), None)
            if twin is not None:
                folder_videos = await self._folders.show_videos(twin, profile_id=person)
        marked: set[tuple[int, int]] = set()
        if plex_videos and tmdb_id is not None:
            for watched in await self._folders.watched_items(profile_id=person):
                parsed = parse_item(watched)
                if parsed is not None and parsed[0] == "episode" and parsed[1] == tmdb_id:
                    if parsed[2] is not None and parsed[3] is not None:
                        marked.add((parsed[2], parsed[3]))
        return merged_episodes(plex_videos, folder_videos, marked)

    def _body(
        self,
        *,
        kind: str,
        title: str,
        year: int | None,
        video: PlexVideo,
        path: Path | None,
        episodes: Sequence[PlexVideo],
        progress_to: str,
        key: str,
        tmdb_id: int | None,
    ) -> dict[str, Any]:
        current = self._settings()
        episode = kind == "episode"
        listed = [
            {
                "key": _key_of(one),
                "season": one.season,
                "episode": one.episode,
                "code": _code(one),
                "name": one.title,
                "watched": one.watched,
            }
            for one in episodes
        ]
        index = next(
            (
                place
                for place, one in enumerate(episodes)
                if episode and (one.season, one.episode) == (video.season, video.episode)
            ),
            None,
        )
        return {
            "key": key,
            "kind": kind,
            "title": title,
            "year": year,
            "season": video.season if episode else None,
            "episode": video.episode if episode else None,
            "name": video.title if episode else None,
            "duration_ms": video.duration_ms or None,
            "position_ms": 0 if video.watched else video.view_offset_ms,
            "watched": video.watched,
            "intro": list(video.intro) if video.intro is not None else None,
            "credits_ms": video.credits_ms,
            "always_audio": current.always_audio,
            "always_subtitles": current.always_subtitles,
            "subtitles": [],
            "episodes": listed,
            "index": index,
            "progress_to": progress_to,
            "_path": path,
            "_tmdb_id": tmdb_id,
        }

    async def _source(
        self, request: Request, path: Path | None, body: dict[str, Any]
    ) -> dict[str, str | None]:
        """The file as the asker opens it and a play link to it (with its subtitles in `body`);
        neither: 404."""
        if path is None:
            raise _not_there()
        found = await self._sidecars_of(path)
        url: str | None = None
        links = self._play_links
        host = link_host(request, self._addresses)
        port = links.port if links is not None else None
        if links is not None and port is not None and host is not None:
            token, _expires = links.make(path, [one.path for one in found])
            base = f"http://{host}:{port}/p/{token}"
            url = f"{base}/video{quote(path.suffix.lower())}"
            body["subtitles"] = [
                {
                    "id": str(number),
                    "language": one.language or "",
                    "label": _label(one.language),
                    "forced": one.forced,  # "Film.nl.forced.srt": foreign speech only (library.py's too)
                    "url": f"{base}/sub/{number}.vtt",
                }
                for number, one in enumerate(found)
                if one.format in _STREAMED
            ]
        own = str(path) if is_loopback(request.peer_address) else None
        if own is None and url is None:
            raise _not_there()
        return {"path": own, "url": url}

    async def _sidecars_of(self, path: Path) -> list[Sidecar]:
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                names = await asyncio.to_thread(self._names_in, path.parent)
        except (OSError, TimeoutError, ValueError) as exc:
            log.info("Play: a video's folder can't be listed: %s", type(exc).__name__)
            return []
        return await judged(sidecars(path, names))

    # -- POST file/subtitles (the standalone player's file mode) ----------------------------------

    def file_routes(self) -> dict[tuple[str, str], Handler]:
        """The route without a device token (server.py's `_PUBLIC_ROUTES`), with or without a
        library: the wiring puts it beside the library-free ones."""
        return {("POST", "/v1/play/file/subtitles"): self._file_subtitles}

    def _file_ask_allowed(self) -> bool:
        now = self._clock()
        asks = self._file_asks
        while asks and now - asks[0] >= 60.0:
            asks.popleft()
        if len(asks) >= FILE_ASKS:
            return False
        asks.append(now)
        return True

    async def _file_subtitles(self, request: Request) -> Reply:
        secret = request.headers.get(FILE_SECRET_HEADER, "")
        if not is_loopback(request.peer_address) or not secret or not self._file_secret_ok(secret):
            log.info("Play: a file's subtitles were asked for without this PC's secret: refused")
            return error_reply(403, "not_local", t(FILE_NOT_LOCAL_TEXT))
        if not self._windows():
            return error_reply(409, "failed", t(FILE_NOT_HERE_TEXT))
        if not self._file_ask_allowed():
            return error_reply(429, "failed", t(FILE_TOO_MANY_TEXT))
        language, raw = request.body.get("language"), request.body.get("path")
        if (
            not isinstance(language, str)
            or language not in SUBTITLE_LANGUAGES
            or not isinstance(raw, str)
            or not raw
            or len(raw) > FILE_PATH_LONGEST
            or "\x00" in raw
        ):
            return bad_request()
        other = request.body.get("other", False)
        if not isinstance(other, bool):
            return bad_request()
        path = Path(raw)
        if not path.is_absolute() or path.suffix.lower() not in VIDEO_SUFFIXES:
            return bad_request()
        try:
            there = await asyncio.wait_for(asyncio.to_thread(path.is_file), READ_TIMEOUT_S)
        except (OSError, TimeoutError):
            there = False
        if not there:
            return error_reply(404, "no_longer_there", t(NOT_THERE_TEXT))
        finder = self._subtitles()
        if finder is None:
            return error_reply(409, "failed", t(FILE_NO_FORGE_TEXT))
        identity = await file_identity(str(path))
        try:
            fetched = await finder.fetch(path, identity, [language], full=True, **_other_args(other))
        except Exception as exc:  # it never raises for OpenSubtitles or the folder
            log.warning("Play: a file's subtitles failed (%s)", type(exc).__name__)
            return Reply(200, _found("failed"))
        outcome = str(getattr(fetched.outcome, "value", fetched.outcome))
        log.info("Play: subtitles for a file from Explorer: %s%s", outcome, " (other)" if other else "")
        if outcome == "quota":
            reset = getattr(getattr(finder, "quota", None), "reset_at", None)
            return Reply(200, {**_found("quota"), "reset_at": _utc(reset)})
        if outcome not in ("saved", "partly", "already"):
            return Reply(200, _found(outcome if outcome in _KINDS else "failed"))
        found = await asyncio.to_thread(self._subtitle_beside, path, language)
        if found is None or await _forced(path, found):  # asked for a full one: a forced file is not the answer
            return Reply(200, _found("not_found"))
        return Reply(
            200,
            {
                **_found("already" if outcome == "already" else "saved"),
                "subtitle": self._subtitle_link(request, path, found, language),
                "path": str(found),
            },
        )

    # -- POST subtitles --------------------------------------------------------------------------

    async def _find_subtitles(self, request: Request) -> Reply:
        """The player's "Find subtitles" for one language: MediaForge's one try (as the PC's
        player host does), then the file beside the video in that language, as a play link
        (and its path over loopback). Kinds, not texts: the player words them itself."""
        from app.forge.models.media import MediaKind
        from app.forge.models.subtitles import SubtitleIdentity

        language = request.body.get("language")
        if not isinstance(language, str) or language not in SUBTITLE_LANGUAGES:
            return bad_request()
        other = request.body.get("other", False)
        if not isinstance(other, bool):
            return bad_request()
        try:
            body = await self._video_body(request)
        except _Refused as refused:
            return refused.reply
        if isinstance(body, Reply):
            return body
        path: Path | None = body["_path"]
        if path is None:
            return error_reply(404, "no_longer_there", t(NOT_THERE_TEXT))
        finder = self._subtitles()
        if finder is None:
            return Reply(200, _found("forge_off"))
        episode = body["kind"] == "episode"
        identity = SubtitleIdentity(
            kind=MediaKind.EPISODE if episode else MediaKind.MOVIE,
            title=body["title"],
            year=body["year"],
            tmdb_id=body["_tmdb_id"],
            season=body["season"] if episode else None,
            episode=body["episode"] if episode else None,
            release=path.name,
        )
        try:
            fetched = await finder.fetch(path, identity, [language], full=True, **_other_args(other))
        except Exception as exc:  # it never raises for OpenSubtitles or the folder
            log.warning("Play: subtitles failed (%s)", type(exc).__name__)
            return Reply(200, _found("failed"))
        outcome = str(getattr(fetched.outcome, "value", fetched.outcome))
        log.info("Play: subtitles for a device's %s: %s%s", body["kind"], outcome, " (other)" if other else "")
        if outcome == "quota":
            reset = getattr(getattr(finder, "quota", None), "reset_at", None)
            return Reply(200, {**_found("quota"), "reset_at": _utc(reset)})
        if outcome not in ("saved", "partly", "already"):
            kind = outcome if outcome in _KINDS else "failed"
            return Reply(200, _found(kind))
        found = await asyncio.to_thread(self._subtitle_beside, path, language)
        if found is None or await _forced(path, found):  # asked for a full one: a forced file is not the answer
            return Reply(200, _found("not_found"))
        return Reply(
            200,
            {
                **_found("already" if outcome == "already" else "saved"),
                "subtitle": self._subtitle_link(request, path, found, language),
                "path": str(found) if is_loopback(request.peer_address) else None,
            },
        )

    def _subtitle_link(
        self, request: Request, video: Path, subtitle: Path, language: str
    ) -> dict[str, Any] | None:
        """A new play link carrying the video and this one subtitle (a link's list is fixed when
        made); None for a format the link server doesn't stream (ASS / SSA: the path only)."""
        links = self._play_links
        host = link_host(request, self._addresses)
        port = links.port if links is not None else None
        if links is None or port is None or host is None:
            return None
        if subtitle.suffix.lower().lstrip(".") not in _STREAMED:
            return None
        token, _expires = links.make(video, [subtitle])
        beside = sidecars(video, [subtitle.name])
        return {
            "id": "0",
            "language": language,
            "label": _label(language),
            "forced": bool(beside) and beside[0].forced,
            "url": f"http://{host}:{port}/p/{token}/sub/0.vtt",
        }

    # -- POST progress ---------------------------------------------------------------------------

    async def _progress(self, request: Request) -> Reply:
        key = request.query.get("key", "")
        body = request.body
        state = body.get("state")
        position = body.get("position_ms")
        duration = body.get("duration_ms")
        watched = body.get("watched", False)
        if (
            not isinstance(state, str)
            or state not in _STATES
            or not _ms(position)
            or not (duration is None or _ms(duration))
            or not isinstance(watched, bool)
        ):
            return bad_request()
        assert isinstance(position, int)
        length = duration if isinstance(duration, int) else None
        person = request.phone.profile_id if request.phone is not None else 0
        self._tell_playing(key, state)
        noted = key if key.startswith(PLEX_PREFIX) else canonical_item(key)
        if noted is not None:
            if self.whos_who is not None:
                self.whos_who.progressed(request, noted, state, position)
            if self.tv_orders is not None:
                self.tv_orders.progress(request.phone, noted, state)
        if key.startswith(PLEX_PREFIX):
            rating_key = key.removeprefix(PLEX_PREFIX)
            if not (rating_key.isascii() and rating_key.isdigit()):
                return bad_request()
            return await self._plex_progress(
                rating_key, cast(PlayState, state), position, length, watched, person
            )
        item = canonical_item(key)
        if item is None:
            return bad_request()
        video = PlexVideo(key=item, file="")
        if watched or (length and position >= length * WATCHED_SHARE):
            await self._folders.mark_watched(video, profile_id=person)
        else:
            await self._folders.report(video, position, length, profile_id=person)
        return _DONE

    async def _plex_progress(
        self,
        rating_key: str,
        state: PlayState,
        position: int,
        length: int | None,
        watched: bool,
        person: int,
    ) -> Reply:
        if not self._plex.connected:
            return error_reply(409, "no_plex", t(NO_PLEX_TEXT))
        try:
            await self._plex.report(rating_key, state, position, length or 0)
            done = watched or bool(length and position >= length * WATCHED_SHARE)
            if done and (person, rating_key) not in self._marked:
                await self._plex.mark_watched(rating_key)
                self._marked.add((person, rating_key))
                log.info("Play: %s watched", rating_key)
        except PlexError as exc:
            log.info("Play: Plex didn't take %s's place (%s)", rating_key, type(exc).__name__)
            return error_reply(502, "plex_unreachable", t(NOT_SAVED_TEXT))
        return _DONE


_KINDS = frozenset({"not_found", "no_video", "unavailable", "no_more"})


class TvProgress(Protocol):
    """tv_orders.py's `TvOrders` as this page uses it."""

    def progress(self, phone: PairedPhone | None, key: str, state: str) -> None: ...


class SubtitleFinder(Protocol):
    """MediaForge's subtitle service (ForgeSubtitles) as this page uses it."""

    async def fetch(
        self, video: Path, identity: Any, languages: Sequence[str], *, full: bool = False, other: bool = False
    ) -> Any: ...


def _found(outcome: str) -> dict[str, Any]:
    return {"outcome": outcome, "subtitle": None, "path": None, "reset_at": None}


def _utc(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(UTC).isoformat(timespec="seconds")


def _other_args(other: bool) -> dict[str, bool]:
    """`other` only when it is asked for: a finder from before knows no such word."""
    return {"other": True} if other else {}


async def _forced(video: Path, subtitle: Path) -> bool:
    """A forced subtitle: by its name, or by what is in the file (only the foreign lines). Read in a
    thread under a time limit; a share that doesn't answer leaves the name's word."""
    from app.forge.core.subtitles import is_forced_file, is_forced_name

    if is_forced_name(subtitle.name):
        return True
    try:
        async with asyncio.timeout(CONTENT_TIMEOUT_S):
            return await asyncio.to_thread(is_forced_file, video, subtitle)
    except (TimeoutError, OSError):
        return False


def subtitle_beside(video: Path, language: str) -> Path | None:
    """The subtitle in `language` beside `video`: "<stem>.<lang>.srt" (what MediaForge saves),
    else a variant such as "<stem>.<lang>.sdh.srt" / ".<lang>.ass"; a forced one ("<stem>.<lang>.forced.srt":
    foreign speech only) only when nothing else is there (the PC player's own rule, app/ui/media_player.py's
    `subtitle_file`); None when there is none. Blocking."""
    from app.forge.core.subtitles import (
        SUBTITLE_EXTENSIONS,
        foreign_names,
        is_forced_name,
        subtitle_serial,
    )

    exact = video.with_name(f"{video.stem}.{language}.srt")
    try:
        names = sorted(os.listdir(video.parent))
    except OSError:
        return exact if exact.is_file() else None
    prefix = f"{video.stem}.{language}.".casefold()
    variants = [
        name for name in names
        if name.casefold().startswith(prefix) and Path(name).suffix.casefold() in SUBTITLE_EXTENSIONS
    ]
    if not variants and exact.is_file():
        return exact
    try:
        foreign = foreign_names(video, names)  # only the foreign lines, by what is in the file
    except OSError:
        foreign = set()
    # The newest one of a language first (Find other subtitles: ".2.srt" …), the plain "<stem>.<lang>.srt"
    # before another variant of the same number.
    def rank(name: str) -> tuple[int, bool, str]:
        return (-subtitle_serial(name), name != exact.name, name)

    plain = sorted((name for name in variants if not is_forced_name(name) and name not in foreign), key=rank)
    chosen = plain or sorted(variants, key=rank)
    return video.parent / chosen[0] if chosen else None


def _key_of(video: PlexVideo) -> str:
    return video.key if is_folder_video(video) else f"{PLEX_PREFIX}{video.key}"


def _code(video: PlexVideo) -> str:
    if video.season is None or video.episode is None:
        return ""
    return f"S{video.season:02d}E{video.episode:02d}"

