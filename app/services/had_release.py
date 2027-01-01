"""Which release of a list the person has already ("You have this one", owner 2026-12-29; contract
docs/companion/2026-12-29-already-had-release-contract.md): `POST /v1/releases` gives each release a `had`.

The same release: the same info hash; or the same name (`normalize_text`: dots and spaces are one) with
sizes within SIZE_TOLERANCE or one of them not known. So another site's copy of the same release is
marked too, and a different one with an equally short name is not. (`stuck_downloads.avoided`, which
leaves releases out of a swap, goes by the exact title or the hash alone, whatever the size: right for
leaving things out, too wide for a mark the person reads.) A merged release (`search.merge`) keeps the
first copy's name and hash, so it counts by those: what else it was merged from isn't known here.

`Had.of(release)`: "now" for the release of a grab the Downloads page lists (or the one `replaces`
names), "before" for any other release in the download history of the same film, episode or season
pack, else None. Pure; nothing here logs.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.models import DownloadRecord, GrabTarget, TorrentRelease
from app.services.search import normalize_text

SIZE_TOLERANCE = 0.02  # sizes this close (of the bigger) are one size


def same_release(release: TorrentRelease, record: DownloadRecord) -> bool:
    """Whether `release` is the release `record` (a grab) fetched."""
    if release.info_hash and record.info_hash and release.info_hash.casefold() == record.info_hash.casefold():
        return True
    name = normalize_text(release.title)
    if not name or name != normalize_text(record.release_title):
        return False
    if not release.size_bytes or not record.size_bytes:
        return True  # a size that isn't known can't tell them apart
    bigger = max(release.size_bytes, record.size_bytes)
    return abs(release.size_bytes - record.size_bytes) <= bigger * SIZE_TOLERANCE


def grabs_for(grabs: Iterable[DownloadRecord], target: GrabTarget) -> list[DownloadRecord]:
    """The grabs of `grabs` (the history) that are for `target`: the same film, episode or season pack."""
    item = (target.media_type, target.media_id, target.season, target.episode)
    return [
        grab for grab in grabs
        if (grab.media_type, grab.media_id, grab.season, grab.episode) == item
    ]


@dataclass(frozen=True, slots=True)
class Had:
    """What the person has of one title: `now` the grabs on the Downloads page (or the one replaced),
    `before` the title's grabs in the history. Both empty marks nothing."""

    now: tuple[DownloadRecord, ...] = ()
    before: tuple[DownloadRecord, ...] = ()

    def of(self, release: TorrentRelease) -> str | None:
        if any(same_release(release, grab) for grab in self.now):
            return "now"
        if any(same_release(release, grab) for grab in self.before):
            return "before"
        return None
