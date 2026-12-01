"""The ★ Recommended reason in words, shared by the window's release list (app/ui/release_panel.py) and the desktop
app's releases (app/services/phone/downloads.py, `reason`): "4K, lots of seeders, right size, your preferred group",
from what `recommend` (app/services/picking.py) weighs, the person's size range among it. Moved here from the
window's module on 2026-12-01; no Tk."""

from __future__ import annotations

from app.i18n import N_, t
from app.models import Resolution, TorrentRelease
from app.services.picking import Recommendation, SeedNote, SizeNote

_SEED_TEXTS: dict[SeedNote, str] = {
    SeedNote.MOST: N_("most seeders"),
    SeedNote.LOTS: N_("lots of seeders"),
    SeedNote.FEW: N_("few seeders"),
}
_SIZE_TEXTS: dict[SizeNote, str] = {
    SizeNote.RIGHT: N_("right size"),
    SizeNote.BELOW_RANGE: N_("smaller than your size range"),
    SizeNote.ABOVE_RANGE: N_("bigger than your size range"),
    SizeNote.SMALL: N_("small size"),
    SizeNote.NORMAL: N_("normal size"),
    SizeNote.LARGE: N_("large size"),
    SizeNote.UNKNOWN: N_("size unknown"),
}
PREFERRED_TEXT = N_("your preferred group")
LEARNED_TEXT = N_("a group that worked for you before")
PACK_TEXT = N_("a pack with this episode")


def version_text(release: TorrentRelease) -> str:
    """"4K", "1080p", "720p x265", "x265": the release's version as the reason line names it
    (from its name); "" when the name says neither."""
    resolution = release.resolution
    parts: list[str] = []
    if resolution is not None:
        parts.append("4K" if resolution is Resolution.UHD else resolution.value)
    if release.is_hevc:
        parts.append("x265")
    return " ".join(parts)


def recommendation_reason(recommendation: Recommendation) -> str:
    """The selection bar's line under "★ Recommended: …", from what the picker weighs: "4K,
    lots of seeders, normal size", "1080p, most seeders, right size", then "your preferred
    group" and "a pack with this episode" when they count. Parts nobody knows are left out."""
    parts = [version_text(recommendation.release)]
    if recommendation.seeds is not None:
        parts.append(t(_SEED_TEXTS[recommendation.seeds]))
    if recommendation.size is not None:
        parts.append(t(_SIZE_TEXTS[recommendation.size]))
    if recommendation.preferred:
        parts.append(t(PREFERRED_TEXT))
    elif recommendation.learned:
        parts.append(t(LEARNED_TEXT))
    if recommendation.pack:
        parts.append(t(PACK_TEXT))
    return ", ".join(part for part in parts if part)
