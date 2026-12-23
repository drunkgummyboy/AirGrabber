"""The lines between the desktop app and the standalone player's host (design §2).

One JSON object per line, ASCII only. Desktop app → host: `token` (first, the device token: never on the command
line), `play` (a video by its key; `play_in` "vlc": in VLC when it can), `close`. Host → desktop app: `ready`, `playing`, `stopped`, `problem` (a line
already in the user's language, with an optional `why` word), `status` (the same shape, news and not a failure: a video
opened in VLC), `closed`. `read_control` never raises: anything else is None.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, TypeAlias

MAX_KEY = 200  # a video's key is short: a Plex ratingKey or "episode:<tmdb>:<s>:<e>"


@dataclass(frozen=True)
class TokenLine:
    token: str


@dataclass(frozen=True)
class PlayLine:
    key: str
    ask_resume: bool = True
    play_in: str = ""  # "vlc": open it in VLC (Settings' Play in); anything else: Beam


@dataclass(frozen=True)
class CloseLine:
    pass


Control: TypeAlias = TokenLine | PlayLine | CloseLine


def read_control(line: str) -> Control | None:
    """The desktop app's line, or None for anything that isn't one."""
    try:
        data = json.loads(line)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    if kind == "token":
        token = data.get("token")
        if isinstance(token, str) and token and token.isascii() and token.isprintable():
            return TokenLine(token)
        return None
    if kind == "play":
        key, ask = data.get("key"), data.get("ask_resume", True)
        play_in = data.get("play_in")
        if isinstance(key, str) and 0 < len(key) <= MAX_KEY and key.isprintable() and isinstance(ask, bool):
            return PlayLine(key, ask, play_in if play_in == "vlc" else "")
        return None
    if kind == "close":
        return CloseLine()
    return None


def event_line(kind: str, **fields: Any) -> str:
    """A line for the desktop app (`ready`, `playing`, `stopped`, `problem`, `closed`)."""
    return json.dumps({"type": kind, **fields}, ensure_ascii=True)
