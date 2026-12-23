"""Downloads that move by themselves (contract 2026-12-18-live-updates-contract.md; hello's `"live": true`).

Every overview `DownloadStatusService` publishes is compared with the one before it:

- only numbers moved (progress, speed, time left of a download that is still going): a `downloads_changed`
  notice with `changed: 0` and those rows' `row`, `state`, `progress`, `speed_bps`, `eta_s` (the page's own
  names; `Notices.post_downloads_changed` lets a newer one replace an older one of this kind);
- anything bigger (a new, finished, sorted, stuck, paused or gone download, the program answering or not, the
  free space turning low), or more than MAX_ROWS rows moving: `changed: 1` and no rows: each device reads the
  page or the journey again.

The first overview is only remembered. Nothing here names a title, a link or a path, and nothing logs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from app.models import DownloadEntry, DownloadsOverview, DownloadState, ListedDownload
from app.services.notices import Row
from app.services.phone.downloads_page import row_of

MAX_ROWS = 40  # more rows than this moving at once: just say "changed"
_FREE_STEP = 100_000_000  # the free space counts as changed per 0.1 GB


def _shape(item: ListedDownload) -> tuple[object, ...]:
    """What makes a row a different row (not just further on): kept to compare, never sent."""
    moved = item.moved_to if isinstance(item, DownloadEntry) else None
    outcome = item.outcome if isinstance(item, DownloadEntry) else None
    return (
        item.state,
        item.title,
        moved is not None,
        outcome,
        item.task is not None and bool(item.task.task_id),
    )


def _meter(item: ListedDownload) -> tuple[float | None, int | None, int | None]:
    task = item.task
    moving = item.state is DownloadState.DOWNLOADING
    progress = None if item.progress is None else round(item.progress, 4)
    if task is None or not moving:
        return progress, None, None
    return progress, task.speed_bps, task.eta_s


def _overall(overview: DownloadsOverview, unkeyed: int) -> tuple[object, ...]:
    space = overview.space
    return (
        overview.synced,
        overview.problem,
        overview.program,
        overview.on_this_pc,
        unkeyed,
        None if space is None else (space.low, space.free_bytes // _FREE_STEP),
    )


def live_downloads(
    post: Callable[..., object],
) -> Callable[[DownloadsOverview], None]:
    """A DownloadStatusService listener that tells what moved (`Notices.post_downloads_changed`)."""
    shapes: dict[str, tuple[object, ...]] | None = None
    meters: dict[str, tuple[float | None, int | None, int | None]] = {}
    overall: tuple[object, ...] | None = None

    def listed(overview: DownloadsOverview) -> Iterable[tuple[str, ListedDownload]]:
        everything: list[ListedDownload] = [*overview.entries, *overview.tasks]
        for item in everything:
            key = row_of(item)
            if key is not None:
                yield key, item

    def heard(overview: DownloadsOverview) -> None:
        nonlocal shapes, meters, overall
        rows = dict(listed(overview))
        now_shapes = {key: _shape(item) for key, item in rows.items()}
        now_meters = {key: _meter(item) for key, item in rows.items()}
        now_overall = _overall(overview, len(overview.entries) + len(overview.tasks) - len(rows))
        before_shapes, before_meters, before_overall = shapes, meters, overall
        shapes, meters, overall = now_shapes, now_meters, now_overall
        if before_shapes is None:
            return  # the first overview: only remembered
        if now_shapes != before_shapes or now_overall != before_overall:
            post([], changed=True)
            return
        moved = [key for key, meter in now_meters.items() if before_meters.get(key) != meter]
        if not moved:
            return
        if len(moved) > MAX_ROWS:
            post([], changed=True)
            return
        post([_row(key, rows[key]) for key in moved], changed=False)

    return heard


def _row(key: str, item: ListedDownload) -> Row:
    progress, speed, eta = _meter(item)
    return {
        "row": key,
        "state": item.state.value,
        "progress": progress,
        "speed_bps": speed,
        "eta_s": eta,
    }
