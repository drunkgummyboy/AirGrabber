"""What is playing on a TV right now, so every app can show it and open its remote
(`GET` / `PUT /v1/now-playing`, `DELETE /v1/now-playing/{tv}`; hello's `now_playing`; contract
docs/companion/2026-11-30-old-window-contract.md part 30).

A film cast from the Windows app kept playing after its cast window closed, and no other app (a phone, the
same app reopened) knew about it, so nobody could pause it. AirGrabber now keeps a short note per TV, in memory
only, that the app which starts a cast writes and any app reads:

- `PUT /v1/now-playing` (any paired device, a viewer's too): the app that casts reports `{tv_id, tv_name,
  video, title, started_at?, position_s?, duration_s?, paused?}` when the cast starts and whenever it changes
  (play / pause, a seek, a new film) and now and then for the position. One note per TV (`tv_id`, the Cast
  device's id): a PUT for a TV replaces what was there. 200 with the note.
- `DELETE /v1/now-playing/{tv}` (any paired device): the cast stopped. 204, also when there was none.
- `GET /v1/now-playing` (any paired device): `{"items": [...], "now": ...}`, the live ones, newest update first.

What a note says is the app's own report: AirGrabber never talks to the TV. The apps open the remote by
talking to the TV themselves with `tv_id` and `video`.

A note ends when:
- the app deletes it;
- nothing refreshed it for `TTL_S` (2 minutes), unless a cast sound stream (cast_stream.py) of the same
  `video` key is open: the PC itself sees the TV pulling it, so the note lives as long as that stream does, and
  the app that closed its window leaves a note that stays right (`streaming: true`, `expires_at: null`);
- the last cast sound stream of its `video` closes (the TV stopped, went away, or a newer stream took its place
  for good) and nothing refreshed it within `GRACE_S` (20 s: a seek ends a stream and starts the next one
  at once, which keeps it);
- AirGrabber restarts (never stored).

A note is kept for at most MAX_NOTES TVs; the oldest update goes first.

What the TV *app* plays (2026-12-29, docs/companion/2026-12-29-whos-who-contract.md): the app reports its own playing
in its progress reports (`POST /v1/play/{key}/progress`, from a device that says it is a TV), and an asker that says
`X-Companion-Can: whos-who` gets each as one more item, `"player": "app"` with `key`, `title`, `device`,
`position_s`, `paused` (a cast item carries none of these and no `player`), so that an older phone never offers a
remote that can't work. Such a note ends with a `stopped` report or when nothing came for APP_TTL_S; never stored.

Notice `now_playing_changed {count}` on `/v1/events` when a note appears, ends, or changes what the screen
shows (the film, its title, the TV's name, paused): not for the position alone, which only drifts. Each app
reads the list again.

Never logged: a TV's name or id, a title, a key, an address. The log gets how many TVs are playing (when that
changes). No link, token or address is in a note (a link made by `/v1/cast-link` or `/v1/cast-stream` is the
app's own and never leaves it).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from app.services.phone.server import Reply, Request, bad_request, knows_whos_who

log = logging.getLogger(__name__)

TTL_S = 120.0  # a note nobody refreshed ends this long after its last PUT
APP_TTL_S = 90.0  # a TV app's note nobody reported on ends this long after its last report
GRACE_S = 20.0  # a note whose last cast sound stream closed ends this long after, unless refreshed
MAX_NOTES = 20  # TVs at once
MAX_TEXT = 200  # a title, a TV's name, a video key
MAX_START_S = 7 * 24 * 3600.0
_TV_ID = re.compile(r"[A-Za-z0-9._:\-]{1,128}")

Route = Callable[[Request], Any]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Note:
    tv_id: str
    tv_name: str
    video: str  # the key the app cast (a Plex ratingKey, `movie:<tmdb>`, `episode:<tmdb>:<s>:<e>`)
    title: str
    started_at: datetime
    position_s: float | None
    duration_s: float | None
    paused: bool
    updated_at: datetime
    alive_until: datetime  # nobody refreshing it: it ends here (unless a stream of it is open)
    streams: int = 0  # cast sound streams of `video` open now

    def shows(self) -> tuple[str, str, str, str, bool]:
        """What an app's screen shows of it (a change here is worth a notice; the position isn't)."""
        return (self.tv_id, self.tv_name, self.video, self.title, self.paused)

    def as_json(self) -> dict[str, Any]:
        streaming = self.streams > 0
        return {
            "tv_id": self.tv_id,
            "tv_name": self.tv_name,
            "video": self.video,
            "title": self.title,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "position_s": self.position_s,
            "duration_s": self.duration_s,
            "paused": self.paused,
            "updated_at": self.updated_at.isoformat(timespec="seconds"),
            "streaming": streaming,
            "expires_at": None if streaming else self.alive_until.isoformat(timespec="seconds"),
        }


@dataclass(frozen=True, slots=True)
class AppNote:
    """What a TV app plays, as its own progress reports say it."""

    device_id: str
    device: str  # the device's name ("Living room TV")
    key: str
    title: str
    position_s: float
    paused: bool
    updated_at: datetime

    def as_json(self) -> dict[str, Any]:
        return {
            "player": "app",
            "key": self.key,
            "title": self.title,
            "device": self.device,
            "position_s": self.position_s,
            "paused": self.paused,
        }


class NowPlaying:
    """The notes of this run. `post(count)`: tells the notices. `now`: tests' own clock."""

    def __init__(
        self,
        post: Callable[[int], None] = lambda count: None,
        *,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._post = post
        self._now = now
        self._notes: dict[str, Note] = {}
        self._streams: dict[str, int] = {}  # cast sound streams open, by video key
        self._apps: dict[str, AppNote] = {}  # the TV apps' own playing, by device id
        self._timer: asyncio.TimerHandle | None = None

    def routes(self) -> dict[tuple[str, str], Route]:
        return {
            ("GET", "/v1/now-playing"): self._list,
            ("PUT", "/v1/now-playing"): self._put,
            ("DELETE", "/v1/now-playing/{tv}"): self._delete,
        }

    @property
    def count(self) -> int:
        """TVs playing now."""
        self.sweep(quietly=True)
        return len(self._notes)

    def videos(self) -> frozenset[str]:
        """The video keys of the casts alive now (a Plex ratingKey, `movie:<tmdb>`, `episode:<tmdb>:<s>:<e>`)."""
        return frozenset(note.video for note in self.items())

    def items(self) -> list[Note]:
        """The live notes, the newest update first."""
        self.sweep()
        return sorted(self._notes.values(), key=lambda note: note.updated_at, reverse=True)

    # -- the routes ----------------------------------------------------------------------------

    async def _list(self, request: Request) -> Reply:
        notes = self.items()
        self._arm()
        items = [note.as_json() for note in notes]
        if knows_whos_who(request):
            items += [note.as_json() for note in self.app_items()]
        return Reply(200, {"items": items, "now": self._now().isoformat(timespec="seconds")})

    # -- the TV apps' own playing (progress reports) ---------------------------------------------

    def app_items(self) -> list[AppNote]:
        """What TV apps play now, the newest report first."""
        self.sweep(quietly=True)
        return sorted(self._apps.values(), key=lambda note: note.updated_at, reverse=True)

    def app_started(self, device_id: str, device: str, key: str, title: str) -> None:
        """A TV app started `key` (`GET /v1/play/{key}`)."""
        before = self._apps.get(device_id)
        note = AppNote(device_id, device[:MAX_TEXT], key, title[:MAX_TEXT], 0.0, False, self._now())
        self._apps[device_id] = note
        if before is None or (before.key, before.title, before.device) != (note.key, note.title, note.device):
            self._changed()
        self._arm()

    def app_progress(self, device_id: str, device: str, key: str, state: str, position_ms: int) -> None:
        """A TV app's progress report: `stopped` ends its note; anything else keeps it and moves it."""
        before = self._apps.get(device_id)
        if state == "stopped":
            if before is not None and before.key == key:
                del self._apps[device_id]
                self._changed()
            return
        title = before.title if before is not None and before.key == key else ""
        note = AppNote(
            device_id, device[:MAX_TEXT], key, title, position_ms / 1000, state == "paused", self._now()
        )
        self._apps[device_id] = note
        if before is None or (before.key, before.paused, before.device) != (note.key, note.paused, note.device):
            self._changed()
        self._arm()

    async def _put(self, request: Request) -> Reply:
        body = request.body
        tv_id = body.get("tv_id")
        video = body.get("video")
        if not isinstance(tv_id, str) or _TV_ID.fullmatch(tv_id) is None:
            return bad_request()
        if not isinstance(video, str) or not video.strip() or len(video) > MAX_TEXT:
            return bad_request()
        tv_name = _text(body.get("tv_name"))
        title = _text(body.get("title"))
        paused = body.get("paused", False)
        try:
            position = _seconds(body.get("position_s"))
            duration = _seconds(body.get("duration_s"))
            started = _when(body.get("started_at"))
        except ValueError:
            return bad_request()
        if tv_name is None or title is None or not isinstance(paused, bool):
            return bad_request()
        video = video.strip()
        now = self._now()
        self.sweep(quietly=True)
        before = self._notes.get(tv_id)
        if started is None:
            started = before.started_at if before is not None and before.video == video else now
        streams = self._streams.get(video, 0)
        note = Note(
            tv_id,
            tv_name,
            video,
            title,
            started,
            position,
            duration,
            paused,
            now,
            now + timedelta(seconds=TTL_S),
            streams,
        )
        self._notes[tv_id] = note
        while len(self._notes) > MAX_NOTES:
            oldest = min(self._notes.values(), key=lambda one: one.updated_at)
            del self._notes[oldest.tv_id]
        if before is None or before.shows() != note.shows():
            self._changed()
        self._arm()
        return Reply(200, note.as_json())

    async def _delete(self, request: Request) -> Reply:
        if self._notes.pop(request.query.get("tv", ""), None) is not None:
            self._changed()
            self._arm()
        return Reply(204, {})

    # -- the cast sound streams (cast_stream.py) -------------------------------------------------

    def streaming(self, video: str, open_now: bool) -> None:
        """A cast sound stream of `video` opened (`open_now`) or closed. While one is open the note
        of that video lives; when the last one closes it ends `GRACE_S` after, unless refreshed."""
        now = self._now()
        open_streams = max(0, self._streams.get(video, 0) + (1 if open_now else -1))
        if open_streams:
            self._streams[video] = open_streams
        else:
            self._streams.pop(video, None)
        for tv_id, note in list(self._notes.items()):
            if note.video == video:
                alive = note.alive_until
                if open_streams == 0 and not open_now:
                    alive = now + timedelta(seconds=GRACE_S)
                self._notes[tv_id] = replace(note, streams=open_streams, alive_until=alive)
        self._arm()

    # -- ending ----------------------------------------------------------------------------------

    def sweep(self, *, quietly: bool = False) -> bool:
        """Drop the notes that ended (nothing refreshed them, no stream holds them). True when any
        went; then, unless `quietly`, the notices hear it."""
        now = self._now()
        gone = [
            tv_id
            for tv_id, note in self._notes.items()
            if note.streams == 0 and note.alive_until <= now
        ]
        for tv_id in gone:
            del self._notes[tv_id]
        ended_apps = [
            device_id
            for device_id, app in self._apps.items()
            if (now - app.updated_at).total_seconds() >= APP_TTL_S
        ]
        for device_id in ended_apps:
            del self._apps[device_id]
        if (gone or ended_apps) and not quietly:
            self._changed()
        return bool(gone or ended_apps)

    def _changed(self) -> None:
        count = len(self._notes) + len(self._apps)
        log.info("Now playing: %d TV%s", count, "" if count == 1 else "s")
        self._post(count)

    def _arm(self) -> None:
        """Wake at the next note's end, so a note that ended tells the notices without anyone
        asking."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a test that isn't async)
            return
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        waits = [
            (note.alive_until - self._now()).total_seconds()
            for note in self._notes.values()
            if note.streams == 0
        ] + [
            APP_TTL_S - (self._now() - app.updated_at).total_seconds() for app in self._apps.values()
        ]
        if waits:
            self._timer = loop.call_later(max(0.0, min(waits)) + 0.05, self._wake)

    def _wake(self) -> None:
        self._timer = None
        self.sweep()
        self._arm()

    def forget(self) -> None:
        """Every note goes, quietly (the phone server stopped)."""
        self._notes.clear()
        self._apps.clear()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


def _text(value: Any) -> str | None:
    """A short text; "" when none was sent, None when it isn't one."""
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        return None
    return value.strip()


def _seconds(value: Any) -> float | None:
    """A number of seconds, None when none was sent; ValueError for anything else."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    seconds = float(value)
    if not 0.0 <= seconds <= MAX_START_S:  # also NaN
        raise ValueError("out of range")
    return seconds


def _when(value: Any) -> datetime | None:
    """An ISO time as UTC, None when none was sent; ValueError for anything else."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("not a time")
    moment = datetime.fromisoformat(value)
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
