"""Find subtitles for a file from Explorer, through the AirGrabber server on this PC (Nightwatch · Server's
`POST /v1/play/file/subtitles`, 2026-12-01: loopback only, no device token, a secret per server run).

- `read_this_pc()`: `%LOCALAPPDATA%\\AirGrabber\\this-pc.json` (always there, whatever AIRGRABBER_DATA_DIR says), its
  `port`, `fp` (the certificate to pin) and `file_secret`; None when the file, or the secret, isn't there (no server
  on this PC, or one from before): Find subtitles then stays off for a file.
- `FileSubtitles.fetch(path, language)`: pins the certificate (`pinned_context`, as the desktop mode), posts
  {"path", "language"} with `X-AirGrabber-File-Secret`, no Authorization; the answer is a `FoundSubtitle`. A 403
  `not_local` (the server restarted: a new secret) reads the file again and tries once more.
- Failures are `ServerProblem` kinds: not_local, refused (400), no_longer_there (404), unavailable (409, with the
  server's own `message` when it gives one: MediaForge not running), busy (429: more than 10 a minute),
  unreachable, wrong_server, bad_answer.

Never logged or put in a message: the secret, the path, the port, the server's answer text.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from app import identity
from app.player_host.client import (
    ANSWER_TIMEOUT_S,
    FoundSubtitle,
    ServerProblem,
    _found_subtitle,
    pinned_context,
)

THIS_PC_FILE = Path(identity.NAMES.folder) / "this-pc.json"  # under %LOCALAPPDATA%
ROUTE = "/v1/play/file/subtitles"
SECRET_HEADER = "X-AirGrabber-File-Secret"


@dataclass(frozen=True)
class ThisPc:
    port: int
    fingerprint: str
    secret: str


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def read_this_pc(folder: Callable[[], Path] = _local_app_data) -> ThisPc | None:
    """this-pc.json's port, fingerprint and file secret; None without the file or the secret. Blocking (a small
    local file)."""
    try:
        data = json.loads((folder() / THIS_PC_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    port, fingerprint, secret = data.get("port"), data.get("fp"), data.get("file_secret")
    if (
        isinstance(port, bool)
        or not isinstance(port, int)
        or not 0 < port < 65536
        or not isinstance(fingerprint, str)
        or not fingerprint
        or not isinstance(secret, str)
        or not secret
    ):
        return None
    return ThisPc(port=port, fingerprint=fingerprint, secret=secret)


class FileSubtitlesApi(Protocol):
    """What the host uses (tests pass a fake)."""

    def available(self) -> bool: ...

    async def fetch(self, path: str, language: str, *, other: bool = False) -> FoundSubtitle: ...


class FileSubtitles:
    """The server's Find subtitles for a file on this PC (see the module docstring)."""

    def __init__(
        self,
        *,
        read: Callable[[], ThisPc | None] = read_this_pc,
        pin: Callable[..., Any] = pinned_context,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._read = read
        self._pin = pin
        self._transport = transport

    def available(self) -> bool:
        """Whether a server on this PC takes such requests now (blocking: reads this-pc.json)."""
        return self._read() is not None

    async def fetch(self, path: str, language: str, *, other: bool = False) -> FoundSubtitle:
        try:
            return await self._ask(path, language, other)
        except ServerProblem as problem:
            if problem.kind != "not_local":
                raise
            return await self._ask(path, language, other)  # a server started since: its new secret

    async def _ask(self, path: str, language: str, other: bool = False) -> FoundSubtitle:
        here = self._read()
        if here is None:
            raise ServerProblem("unsupported")
        body: dict[str, Any] = {"path": path, "language": language}
        if other:
            body["other"] = True  # "Find other subtitles": an older server ignores it and says "already"
        base = f"https://127.0.0.1:{here.port}"
        verify = await self._pin(base, here.fingerprint)
        async with httpx.AsyncClient(
            base_url=base,
            verify=verify,
            transport=self._transport,
            timeout=ANSWER_TIMEOUT_S + 30,  # MediaForge's search and download, then the server's answer
            follow_redirects=False,
        ) as client:
            try:
                response = await client.post(
                    ROUTE, json=body, headers={SECRET_HEADER: here.secret}
                )
            except httpx.HTTPError:  # never its text: it holds the address
                raise ServerProblem("unreachable") from None
        if response.status_code == 200:
            try:
                return _found_subtitle(response.json())
            except (KeyError, TypeError, ValueError):
                raise ServerProblem("bad_answer") from None
        raise _problem(response)


def _problem(response: httpx.Response) -> ServerProblem:
    data: Mapping[str, Any] = {}
    try:
        answer = response.json()
        if isinstance(answer, dict):
            data = answer
    except ValueError:
        pass
    status = response.status_code
    if status == 403:
        return ServerProblem("not_local")
    if status == 404:
        return ServerProblem("no_longer_there")
    if status == 400:
        return ServerProblem("refused")
    if status == 429:
        return ServerProblem("busy")
    if status == 409:
        problem = ServerProblem("unavailable")
        message = data.get("message")
        problem.message = message.strip() if isinstance(message, str) else ""
        return problem
    return ServerProblem("bad_answer")
