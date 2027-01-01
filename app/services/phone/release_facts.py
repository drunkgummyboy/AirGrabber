"""Plain facts about a release for the phone's and tablet's download screen (`POST /v1/releases`,
hello's `release_facts`; design docs/companion/2026-12-29-one-download-button-design.md, owner's OK
2026-12-29): the site's name as people know it, the version, the speed, tags and warnings.

Everything here is read from the release's name and counts with the rules the window already
uses (`picking`: `speed`, `sound_words` / `other_languages`, `is_pre_release`; the model's
`resolution` and `is_hevc`). A wrong warning is worse than a missing one, so when the name leaves
doubt there is none: tags and burned-in subtitles count only after the name (what follows the year
or episode, never a word of the film's own title) and never as the release group; a subtitle
language says nothing. A plain "DUAL" or "MULTi" that names no language is `several_languages`
(things to avoid, owner 2026-12-29: docs/companion/2026-12-29-things-to-avoid-contract.md; the
sorting is `picking.language_rank`). Pure functions; nothing here logs, so no release name,
link or key leaves through it.
"""

from __future__ import annotations

from typing import Any

from app.i18n import t
from app.models import Resolution, SearchRequest, TorrentRelease
from app.services import picking

# The built-in sites (`BaseIndexer.name`) by the names people know them by. A Prowlarr site
# ("prowlarr:LimeTorrents") is named by Prowlarr itself; one we don't know stays as it is.
SITE_NAMES = {
    "apibay": "The Pirate Bay",
    "eztv": "EZTV",
    "yts": "YTS",
    "bitsearch": "Bitsearch",
    "prowlarr": "Prowlarr",
}

_VERSIONS = {
    Resolution.UHD: "4K",
    Resolution.FULL_HD: "1080p",
    Resolution.HD: "720p",
    Resolution.SD: "480p",
}

# Tag ids in the order the wire gives them, each by the normalized words that say it ("HDR10+"
# reads "hdr10", "Dolby Vision" "dolby vision"). "x265" is the model's own `is_hevc`.
_DOLBY_VISION = (("dv",), ("dovi",), ("dolby", "vision"))
_HDR = (("hdr",), ("hdr10",), ("hdr10plus",))
_ATMOS = (("atmos",),)


def site_name(source: str) -> str:
    """The site a release came from, as people know it: "prowlarr:LimeTorrents" is "LimeTorrents",
    "apibay" "The Pirate Bay". A merged release (`apibay+prowlarr:LimeTorrents`) names each site
    once, in the order they stand, joined by a comma."""
    names: dict[str, str] = {}
    for part in source.split("+"):
        name = _one_site(part)
        names.setdefault(name.casefold(), name)
    return ", ".join(names.values())


def _one_site(part: str) -> str:
    kind, colon, site = part.partition(":")
    if kind == "prowlarr" and colon and site.strip():
        return site.strip()
    return SITE_NAMES.get(kind, part)


def facts(release: TorrentRelease, request: SearchRequest) -> dict[str, Any]:
    """`site`, `version`, `speed`, `tags` and `warnings` for one release of `request`."""
    resolution = release.resolution
    return {
        "site": site_name(release.source),
        "version": _VERSIONS.get(resolution) if resolution is not None else None,
        "speed": picking.speed(release).value,
        "tags": _tags(release, request),
        "warnings": _warnings(release, request),
    }


def _says(words: list[str], phrases: tuple[tuple[str, ...], ...]) -> bool:
    return any(
        words[at : at + len(phrase)] == list(phrase)
        for phrase in phrases
        for at in range(len(words) - len(phrase) + 1)
    )


def _tags(release: TorrentRelease, request: SearchRequest) -> list[str]:
    words = picking.words_after_the_name(release, request)
    tags = []
    if _says(words, _DOLBY_VISION):
        tags.append("dolby_vision")
    if _says(words, _HDR):
        tags.append("hdr")
    if _says(words, _ATMOS):
        tags.append("atmos")
    if release.is_hevc:
        tags.append("x265")
    return tags


def _warnings(release: TorrentRelease, request: SearchRequest) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    if picking.sound_rank(release, request) > 0:
        languages = picking.other_languages(release, request)
        # Several languages, or one picking has no name for, have no one name to give.
        language = t(languages[0]) if len(languages) == 1 else None
        warnings.append({"kind": "other_audio", "language": language})
    elif picking.is_multi_audio(release, request) or picking.is_dual_audio(release, request):
        warnings.append({"kind": "several_languages"})  # never beside other_audio
    if picking.is_burned_in(release, request):
        warnings.append({"kind": "burned_subtitles"})
    if picking.is_pre_release(release, request):
        warnings.append({"kind": "cinema_copy"})
    return warnings
