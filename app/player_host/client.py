"""The AirGrabber server's play routes, for the standalone player's host (design §3).

- `GET /v1/play/{key}` → `PlayInfo` (where to play from, the person's place, markers, the show's episodes); the
  answer's shape is the server's contract, docs/companion/2026-11-29-play-contract.md (Nightwatch · Server).
- `POST /v1/play/{key}/progress` (`{"state", "position_ms", "duration_ms", "watched"}`) → 204.
- `POST /v1/play/{key}/subtitles` (`{"language"}`) → `FoundSubtitle` (Find subtitles: MediaForge's on the server;
  the outcome's kind, the file as a play link and, over loopback, its path).
- `PATCH /v1/settings` (`{"shared": {"always_audio" | "always_subtitles": …}}`): Always pick, stored in AirGrabber's
  own Settings (a library manager's device only).

The server's certificate is pinned (`pinned_context`): it is read once (`ssl.get_server_certificate`, in a thread),
its SHA-256 compared with the fingerprint the desktop app gave, and httpx then trusts exactly that certificate (no
host name check: the address is a home one). A mismatch never sends the token. The token travels only in the
`Authorization` header. Redirects are never followed. Never logged: a URL, a path, a link, the token, an answer's
text or `str(httpx_exc)`; failures are `ServerProblem` kinds.
"""

from __future__ import annotations

import asyncio
import hashlib
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, cast, get_args
from urllib.parse import quote, urlsplit

import httpx

ANSWER_TIMEOUT_S = 15.0  # a GET waits for Plex's markers (5 s) and a share (10 s) at most
CERT_TIMEOUT_S = 10.0
# Said on every request, as the apps do: it plays from the folder library too. Without it a PC with folders and no
# Plex refuses every Play as if Plex were needed (`knows_folders` in app/services/phone/server.py; a friend's PC,
# 2026-12-27).
CAPABILITY_HEADER = "X-Companion-Can"
KNOWS_FOLDERS = "folder-library"

PlayState = Literal["playing", "paused", "stopped"]
ProblemKind = Literal[
    "no_longer_there",  # 404: no file anywhere
    "folder_timeout",  # 504: a share asleep; try again
    "no_library",  # 409: no Plex and no folders
    "plex_unreachable",  # 502 on progress: Plex didn't take it
    "not_paired",  # 401 / 403: this device's token isn't known (any more)
    "wrong_server",  # the certificate isn't the pinned one
    "unreachable",  # no answer at all
    "bad_answer",  # an answer that isn't what the contract says
    "unsupported",  # 404 not_found: a server without that route (older than this player)
    "not_manager",  # 403 not_manager: a member device may not change AirGrabber's settings
    "refused",  # 400 bad_request: the server didn't take what was sent
    "not_local",  # 403 not_local: the file route's peer or secret not this PC's (file_subtitles.py)
    "unavailable",  # 409 on the file route: MediaForge not running there (its `message`)
    "busy",  # 429: too many asks a minute
]
SubtitleOutcome = Literal[
    "saved",  # fetched now and saved beside the video
    "already",  # it was there already
    "not_found",  # OpenSubtitles has none in that language
    "quota",  # today's downloads are used up (`reset_at`: when they come back)
    "no_video",  # the video isn't there any more
    "unavailable",  # finding subtitles isn't available there
    "forge_off",  # MediaForge is off on the server
    "no_more",  # `other` was asked and there are no others (2026-12-29)
    "failed",  # anything else
]
_OUTCOMES: frozenset[str] = frozenset(get_args(SubtitleOutcome))


class ServerProblem(Exception):
    """A route that didn't give what was asked; `kind` says why (never the server's own text)."""

    def __init__(self, kind: ProblemKind) -> None:
        super().__init__(kind)
        self.kind: ProblemKind = kind
        self.message = ""  # the server's own words for the user (the file route's 409), already translated


@dataclass(frozen=True)
class EpisodeItem:
    """One of a show's episodes, in the show's order (`season` 0: a special)."""

    key: str
    code: str  # "S01E03"
    name: str
    season: int
    watched: bool


@dataclass(frozen=True)
class SubtitleItem:
    """A subtitle file the server has beside the video (SRT / VTT by its play link)."""

    id: str
    language: str
    label: str
    url: str
    forced: bool = False  # "Film.nl.forced.srt": foreign speech only (a server from before this says nothing: False)


@dataclass(frozen=True)
class PlayInfo:
    key: str
    kind: Literal["movie", "episode"]
    title: str
    line: str
    path: str | None
    link: str | None
    position_ms: int
    duration_ms: int
    intro: tuple[int, int] | None
    credits_ms: int | None
    always_audio: str
    always_subtitles: str
    episodes: tuple[EpisodeItem, ...] = ()
    subtitles: tuple[SubtitleItem, ...] = ()  # the server's subtitle files (a later piece loads them)
    start_prefer: tuple[str, ...] = ()  # `start_audio`: the sound a video starts in, best first (2026-12-29)
    start_fine: tuple[str, ...] = ()  # ... and the languages the person understands (a first sound in one stays)
    other_subtitles: bool = False  # the server can fetch other subtitles for a language that has some (2026-12-29)


@dataclass(frozen=True)
class FoundSubtitle:
    """What Find subtitles on the server gave: `subtitle` (a play link) and `path` (over loopback) only when the
    outcome is saved / already."""

    outcome: SubtitleOutcome
    subtitle: SubtitleItem | None = None
    path: str | None = None
    reset_at: datetime | None = None


class PlayApi(Protocol):
    """What the host uses of the server (tests pass `PlayServer` on a MockTransport, or a fake)."""

    async def play(self, key: str) -> PlayInfo: ...

    async def progress(
        self, key: str, state: PlayState, position_ms: int, duration_ms: int, *, watched: bool = False
    ) -> None: ...

    async def subtitles(self, key: str, language: str, *, other: bool = False) -> FoundSubtitle: ...

    async def always(self, kind: Literal["audio", "subtitles"], language: str) -> None: ...

    async def accent(self) -> str:
        """The accent colour's name AirGrabber is set to (Settings › Looks: "slate", "ocean"…), for Beam's colours."""
        ...

    async def aclose(self) -> None: ...


class NoServer:
    """No AirGrabber server (a file from Explorer's "Open with"): every route is "unsupported"."""

    async def play(self, key: str) -> PlayInfo:
        raise ServerProblem("unsupported")

    async def progress(
        self, key: str, state: PlayState, position_ms: int, duration_ms: int, *, watched: bool = False
    ) -> None:
        raise ServerProblem("unsupported")

    async def subtitles(self, key: str, language: str, *, other: bool = False) -> FoundSubtitle:
        raise ServerProblem("unsupported")

    async def always(self, kind: Literal["audio", "subtitles"], language: str) -> None:
        raise ServerProblem("unsupported")

    async def accent(self) -> str:
        raise ServerProblem("unsupported")

    async def aclose(self) -> None:
        return None


# -- the certificate ---------------------------------------------------------------------------------------------


def fingerprint_of(pem: str) -> str:
    """A PEM certificate's SHA-256 (of its DER form), lowercase hex, as the server's certificate.py says it."""
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def trusting(pem: str) -> ssl.SSLContext:
    """A client context that trusts exactly the certificate `pem` (self-signed; no host name check)."""
    context = ssl.create_default_context(cadata=pem)
    context.check_hostname = False
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT  # the server's certificate has no extensions
    return context


CertificateReader = Callable[[tuple[str, int]], str]


def _read_certificate(address: tuple[str, int]) -> str:
    return ssl.get_server_certificate(address, timeout=CERT_TIMEOUT_S)


async def pinned_context(
    base_url: str, fingerprint: str, *, read: CertificateReader = _read_certificate
) -> ssl.SSLContext:
    """The context for `base_url` (https://host:port) when its certificate is the pinned one; raises
    ServerProblem("wrong_server") when it isn't, ("unreachable") when it can't be read."""
    parts = urlsplit(base_url)
    if parts.scheme != "https" or not parts.hostname:
        raise ServerProblem("unreachable")
    address = (parts.hostname, parts.port or 443)
    try:
        pem = await asyncio.to_thread(read, address)
    except (OSError, ValueError):
        raise ServerProblem("unreachable") from None
    try:
        same = fingerprint_of(pem) == fingerprint.strip().lower().replace(":", "")
    except ValueError:
        same = False
    if not same:
        raise ServerProblem("wrong_server")
    return trusting(pem)


# -- the routes --------------------------------------------------------------------------------------------------


class PlayServer:
    """The two routes (design §3) on one httpx client."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        verify: ssl.SSLContext | bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", CAPABILITY_HEADER: KNOWS_FOLDERS},
            verify=verify,
            transport=transport,
            timeout=ANSWER_TIMEOUT_S,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def play(self, key: str) -> PlayInfo:
        data = await self._call("GET", _path(key))
        try:
            return _play_info(data, key)
        except (KeyError, TypeError, ValueError):
            raise ServerProblem("bad_answer") from None

    async def progress(
        self, key: str, state: PlayState, position_ms: int, duration_ms: int, *, watched: bool = False
    ) -> None:
        body = {
            "state": state,
            "position_ms": max(0, position_ms),
            "duration_ms": max(0, duration_ms),
            "watched": watched,
        }
        await self._call("POST", _path(key) + "/progress", body)

    async def subtitles(self, key: str, language: str, *, other: bool = False) -> FoundSubtitle:
        body: dict[str, Any] = {"language": language}
        if other:
            body["other"] = True  # an older server never gets the word
        data = await self._call("POST", _path(key) + "/subtitles", body)
        try:
            return _found_subtitle(data)
        except (KeyError, TypeError, ValueError):
            raise ServerProblem("bad_answer") from None

    async def always(self, kind: Literal["audio", "subtitles"], language: str) -> None:
        """Always pick `language` for `kind`: AirGrabber's own Settings (`PATCH /v1/settings`)."""
        field = "always_audio" if kind == "audio" else "always_subtitles"
        await self._call("PATCH", "/v1/settings", {"shared": {field: language}})

    async def accent(self) -> str:
        """`GET /v1/looks` (any paired device may read it): its `looks.accent`."""
        data = await self._call("GET", "/v1/looks")
        try:
            accent = data["looks"]["accent"]
        except (KeyError, TypeError):
            raise ServerProblem("bad_answer") from None
        if not isinstance(accent, str):
            raise ServerProblem("bad_answer")
        return accent

    async def _call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        try:
            response = await self._client.request(method, path, json=body)
        except httpx.HTTPError:  # never its text: it may hold the address
            raise ServerProblem("unreachable") from None
        if response.status_code == 204:
            return None
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                raise ServerProblem("bad_answer") from None
        raise ServerProblem(_problem(response))


def _path(key: str) -> str:
    return "/v1/play/" + quote(key, safe=":")


def _problem(response: httpx.Response) -> ProblemKind:
    error = ""
    try:
        data = response.json()
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            error = data["error"]
    except ValueError:
        pass
    if error == "not_manager":
        return "not_manager"
    if response.status_code in (401, 403):
        return "not_paired"
    known: dict[str, ProblemKind] = {
        "no_longer_there": "no_longer_there",
        "folder_timeout": "folder_timeout",
        "no_library": "no_library",
        "no_plex": "no_library",
        "plex_unreachable": "plex_unreachable",
        "not_found": "unsupported",  # the server's answer to a route it doesn't have
        "bad_request": "refused",
    }
    if error in known:
        return known[error]
    by_status: dict[int, ProblemKind] = {
        404: "no_longer_there",
        504: "folder_timeout",
        409: "no_library",
        502: "plex_unreachable",
        400: "refused",
    }
    return by_status.get(response.status_code, "bad_answer")


def _text(value: object, *, empty: bool = True) -> str:
    if not isinstance(value, str) or (not empty and not value):
        raise ValueError
    return value


def _ms(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError
    return max(0, value)


def _optional(read: Callable[[object], Any], value: object) -> Any:
    return None if value is None else read(value)


def _span(value: object) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError
    return (_ms(value[0]), _ms(value[1]))


def _link(value: object) -> str:
    link = _text(value, empty=False)
    if urlsplit(link).scheme not in ("http", "https"):
        raise ValueError
    return link


def episode_code(season: int, episode: int) -> str:
    """"S02E03" (the player's line and its countdown's label)."""
    return f"S{season:02d}E{episode:02d}"


def _episode(value: object) -> EpisodeItem:
    if not isinstance(value, dict):
        raise ValueError
    watched = value.get("watched", False)
    if not isinstance(watched, bool):
        raise ValueError
    season = _ms(value.get("season") or 0)
    return EpisodeItem(
        key=_text(value["key"], empty=False),
        code=_text(value.get("code") or "") or episode_code(season, _ms(value.get("episode") or 0)),
        name=_text(value.get("name") or ""),
        season=season,
        watched=watched,
    )


def _subtitle(value: object) -> SubtitleItem:
    if not isinstance(value, dict):
        raise ValueError
    return SubtitleItem(
        id=str(value["id"]),
        language=_text(value.get("language") or ""),
        label=_text(value.get("label") or ""),
        url=_link(value["url"]),
        forced=value.get("forced") is True,
    )


def _languages(value: object) -> tuple[str, ...]:
    """A list of language codes ("ko", "en"): lowercase, at most 8 of at most 12 letters; anything else is left out."""
    if not isinstance(value, list):
        return ()
    codes = [one.strip().lower() for one in value if isinstance(one, str)]
    return tuple(code for code in codes if 0 < len(code) <= 12 and code.replace("-", "").isalpha())[:8]


def _start_audio(value: object) -> dict[str, tuple[str, ...]]:
    """`start_audio` ({"prefer": [...], "fine": [...]}) as the PlayInfo's two fields; none when the server
    sends none (an older one) or something else."""
    if not isinstance(value, dict):
        return {}
    return {"start_prefer": _languages(value.get("prefer")), "start_fine": _languages(value.get("fine"))}


def _year(value: object) -> int | None:
    if value is None:
        return None
    year = _ms(value)
    return year or None


def _play_info(data: object, key: str) -> PlayInfo:
    """GET /v1/play/{key}'s answer (docs/companion/2026-11-29-play-contract.md) as the host uses it: the window's
    title (the show for an episode) and line ("S02E03 · name", a film's year), where to play from."""
    if not isinstance(data, dict):
        raise ValueError
    kind = data["kind"]
    if kind not in ("movie", "episode"):
        raise ValueError
    source = data.get("source") or {}
    episodes = data.get("episodes") or []
    subtitles = data.get("subtitles") or []
    if not isinstance(source, dict) or not isinstance(episodes, list) or not isinstance(subtitles, list):
        raise ValueError
    title = _text(data.get("title") or "")  # the film's or the show's
    if kind == "episode":
        code = episode_code(_ms(data.get("season") or 0), _ms(data.get("episode") or 0))
        name = _text(data.get("name") or "")
        line = " · ".join(part for part in (code, name) if part)
    else:
        year = _year(data.get("year"))
        line = str(year) if year else ""
    return PlayInfo(
        key=key,
        kind=kind,
        title=title,
        line=line,
        path=_optional(lambda value: _text(value, empty=False), source.get("path")),
        link=_optional(_link, source.get("url")),
        position_ms=_ms(data.get("position_ms") or 0),
        duration_ms=_ms(data.get("duration_ms") or 0),
        intro=_optional(_span, data.get("intro")),
        credits_ms=_optional(_ms, data.get("credits_ms")),
        always_audio=_text(data.get("always_audio") or ""),
        always_subtitles=_text(data.get("always_subtitles") or ""),
        episodes=tuple(_episode(one) for one in episodes),
        subtitles=tuple(_subtitle(one) for one in subtitles),
        other_subtitles=data.get("other_subtitles") is True,
        **_start_audio(data.get("start_audio")),
    )


def _when(value: object) -> datetime | None:
    if value is None:
        return None
    when = datetime.fromisoformat(_text(value, empty=False))
    if when.tzinfo is None:
        raise ValueError
    return when


def _found_subtitle(data: object) -> FoundSubtitle:
    """POST /v1/play/{key}/subtitles's answer; an outcome this player doesn't know is "failed"."""
    if not isinstance(data, dict):
        raise ValueError
    outcome = data.get("outcome")
    if not isinstance(outcome, str):
        raise ValueError
    known: SubtitleOutcome = cast(SubtitleOutcome, outcome) if outcome in _OUTCOMES else "failed"
    found = known in ("saved", "already")
    try:
        reset_at = _when(data.get("reset_at")) if known == "quota" else None
    except ValueError:
        reset_at = None  # the words without a time
    return FoundSubtitle(
        outcome=known,
        subtitle=_optional(_subtitle, data.get("subtitle")) if found else None,
        path=_optional(lambda value: _text(value, empty=False), data.get("path")) if found else None,
        reset_at=reset_at,
    )
