"""What OpenSubtitles finds a local video by when nothing else is known of it (a file opened from Explorer):
what its file name says (MediaForge's parser, guessit), else its name alone as a film's title. Shared by the
window's player (app/ui/media_player.py, which re-exports it) and the server's Find subtitles for such a file
(app/services/phone/play.py, `POST /v1/play/file/subtitles`). Moved from the window's module on 2026-12-01; no Tk,
and Forge's modules only inside the functions (none at the start)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.forge.models.media import ParsedMedia
    from app.forge.models.subtitles import SubtitleIdentity

log = logging.getLogger(__name__)

PARSE_TIMEOUT_S = 20.0  # a file from Explorer: its name read (guessit's first run builds its rules)


async def file_identity(path: str) -> SubtitleIdentity:
    """What OpenSubtitles finds a file from Explorer by: what its name says (MediaForge's parser,
    in a thread within PARSE_TIMEOUT_S), else just its name as a film's title. Its movie hash goes
    first anyway (ForgeSubtitles' search). Never raises."""
    from app.forge.models.media import MediaKind
    from app.forge.models.subtitles import SubtitleIdentity

    name = PureWindowsPath(path).name
    plain = SubtitleIdentity(kind=MediaKind.MOVIE, title=PureWindowsPath(path).stem, release=name)
    try:
        parsed = await asyncio.wait_for(asyncio.to_thread(_parse_name, name), PARSE_TIMEOUT_S)
    except TimeoutError:
        log.info("Player: a file name wasn't read in time; its name alone is asked for")
        return plain
    except Exception as exc:  # guessit missing or broken: the name alone
        log.info("Player: a file name couldn't be read (%s)", type(exc).__name__)
        return plain
    if parsed is None or not parsed.title:
        return plain
    episode = parsed.kind is MediaKind.EPISODE
    return SubtitleIdentity(
        kind=parsed.kind,
        title=parsed.title,
        year=parsed.year,
        season=parsed.season if episode else None,
        episode=parsed.episode if episode else None,
        release=name,
    )


def _parse_name(name: str) -> ParsedMedia | None:
    """MediaForge's reading of a file name (guessit, an optional package: None without it).
    Blocking: through `asyncio.to_thread`."""
    from app.forge.core.parser import parse_filename, parser_ready

    return parse_filename(name) if parser_ready() else None
