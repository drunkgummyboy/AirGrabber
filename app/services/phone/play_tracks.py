"""What a title's page says before Play: "English sound, Dutch subtitles" (`GET /v1/play/{key}/tracks`, hello's
`play_tracks`; docs/companion/2026-12-27-tv-people-and-cards-contract.md, section 4). The pure part: the answer's
shape from Plex's stream facts and the subtitle files beside the video. Languages only (a base code and its name
in the PC's language), never a title, file name or path.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from app.i18n import t
from app.language_codes import base_language
from app.models.plex import PlexTrack, PlexTracks
from app.models.settings import SUBTITLE_LANGUAGES
from app.services.phone.start_audio import starting_sound

OFF = "off"  # Settings' "always_subtitles": no subtitles


def _name(code: str) -> str:
    name = SUBTITLE_LANGUAGES.get(code)
    return t(name) if name is not None else code.upper()


def merged_subtitles(
    plex: Iterable[PlexTrack], files: Iterable[tuple[str, bool]]
) -> list[dict[str, Any]]:
    """Plex's subtitle tracks, then the files beside the video ((language, forced)), each language and mark
    once, those that name no language left out. `default`: the file marks that track as the one to start
    with (a subtitle file beside the video has no such mark; of two tracks that look alike, either's counts)."""
    found: dict[tuple[str, bool], dict[str, Any]] = {}
    rows = [(one.language, one.forced, one.default) for one in plex] + [
        (base_language(language), forced, False) for language, forced in files
    ]
    for language, forced, default in rows:
        if not language:
            continue
        row = found.setdefault(
            (language, forced),
            {"language": language, "name": _name(language), "forced": forced, "default": False},
        )
        row["default"] = row["default"] or default
    return list(found.values())


def sound_list(audio: Sequence[PlexTrack]) -> list[dict[str, Any]] | None:
    """The sound tracks that name a language, in the file's order; None when there are none to name."""
    named = [
        {"language": one.language, "name": _name(one.language), "default": one.default}
        for one in audio
        if one.language
    ]
    return named or None


def plays(
    audio: list[dict[str, Any]] | None,
    subtitles: list[dict[str, Any]],
    always_audio: str,
    always_subtitles: str,
    start: dict[str, list[str]] | None = None,
) -> dict[str, str | None]:
    """The languages that start playing, as the player does it (`media_player_logic.pick_track`): Settings'
    Always-pick rule when the copy has a track for it, else what the file itself marks as default. Sound: the
    file's default (the first when none is marked). Subtitles: rule "off" none; a language rule the copy meets
    its plain track, else a forced one; otherwise (no rule, or one the copy can't meet) the subtitles the file
    marks as default, forced or not, and none when it marks none."""
    sound: str | None = None
    if audio:
        wanted = base_language(always_audio)
        languages = [one["language"] for one in audio]
        if wanted and wanted in languages:
            sound = wanted
        elif start is not None:  # nothing asked for by hand: the shared start rule (start_audio.py)
            sound = starting_sound(audio, start["prefer"], start["fine"])
        else:
            sound = next((one["language"] for one in audio if one["default"]), languages[0])
    text: str | None = None
    rule = always_subtitles.strip().lower()
    if rule != OFF:
        wanted_text = base_language(rule)
        mine = [one for one in subtitles if wanted_text and one["language"] == wanted_text]
        met = next((one for one in mine if not one["forced"]), mine[0] if mine else None)
        marked = next((one for one in subtitles if one.get("default")), None)
        chosen = met if met is not None else marked
        text = chosen["language"] if chosen is not None else None
    return {"audio": sound, "subtitles": text}


def tracks_from_probe(data: object) -> PlexTracks | None:
    """The tracks of ffprobe's JSON (`-show_streams`): each sound and subtitle stream's language tag (a base code, ""
    when it names none) and its default / forced mark, in the file's order. None when `data` isn't ffprobe's answer;
    a file with no sound at all is known (empty). Never a title or a name."""
    if not isinstance(data, dict) or not isinstance(data.get("streams"), list):
        return None
    audio: list[PlexTrack] = []
    subtitles: list[PlexTrack] = []
    for stream in data["streams"]:
        if not isinstance(stream, dict):
            continue
        kind = stream.get("codec_type")
        if kind not in ("audio", "subtitle"):
            continue
        tags = stream.get("tags")
        language = base_language(tags.get("language") if isinstance(tags, dict) else None)
        disposition = stream.get("disposition")
        marks = disposition if isinstance(disposition, dict) else {}
        if kind == "audio":
            audio.append(PlexTrack(language=language, default=marks.get("default") == 1))
        else:
            subtitles.append(
                PlexTrack(language=language, forced=marks.get("forced") == 1, default=marks.get("default") == 1)
            )
    return PlexTracks(audio=tuple(audio), subtitles=tuple(subtitles))
