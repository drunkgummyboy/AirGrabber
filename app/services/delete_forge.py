"""AirGrabber's meeting point with MediaForge for "Delete files" (owner 2026-12-28; contract
docs/companion/2026-12-28-delete-files-contract.md §1a, §2.2): `ForgeDeleter` is `delete_files.Engine` over MediaForge's
`ForgeServices.deleted` (`app/forge/core/deleted.py`). Everything from `app.forge` is imported inside the functions (services
never import Forge at the top, `main.py` start-up and the `--server` path included), and the types here stay AirGrabber's
own: the service never sees a `DeleteItem`, a `Verdict` or a `TitleMark`.

MediaForge may not be running yet: `forge_deleter` answers None until it is (never start it from a request), and the callers
say so (`forge_starting`). The one thing this adapter never does is pass "everything" to `end` unless it was asked for
`None` itself (`delete_files.DeleteService.empty_now`). Logs: nothing of their own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.models.deleted import DeletedMark
from app.services.delete_files import (
    Deletion,
    Ended,
    Group,
    ItemLooked,
    ItemToDelete,
    Listing,
    Progress,
    PutBack,
)
from app.services.move_to import EngineBusy, PlaceTimeout

if TYPE_CHECKING:
    from app.forge.core.deleted import DeletedFiles, TitleMark
    from app.forge.runtime import ForgeRuntime


def _mark(title: TitleMark) -> DeletedMark:
    return DeletedMark(
        kind="movie" if title.kind.value == "movie" else "episode", tmdb_id=title.tmdb_id, season=title.season,
        episode=title.episode, episode_end=title.episode_end,
    )


def _marks(titles: Any) -> tuple[DeletedMark, ...]:
    return tuple(_mark(title) for title in titles)


class ForgeDeleter:
    """`delete_files.Engine` over MediaForge's `DeletedFiles`."""

    def __init__(self, deleted: DeletedFiles, busy: Callable[[], bool]) -> None:
        """`busy`: MediaForge's run lock is held (the same lock `delete`, `restore` and `end` ask for)."""
        self._deleted = deleted
        self._busy = busy

    def busy(self) -> bool:
        return self._busy()

    @staticmethod
    def _items(items: list[ItemToDelete]) -> tuple[Any, ...]:
        from app.forge.core.deleted import DeleteItem
        from app.forge.models.media import MediaKind

        return tuple(
            DeleteItem(
                Path(item.path), Path(item.library), MediaKind(item.kind), item.tmdb_id, item.season, item.episode,
                item.episode_end,
            )
            for item in items
        )

    def _request(self, items: list[ItemToDelete], title: str = "", label: str = "") -> Any:
        from app.forge.core.deleted import DeleteRequest

        return DeleteRequest(self._items(items), title, label)

    async def look(self, items: list[ItemToDelete]) -> list[ItemLooked]:
        from app.forge.core.move_to import PlaceNotAnswering

        try:
            found = await self._deleted.look(self._request(items))
        except PlaceNotAnswering:
            raise PlaceTimeout from None
        by_path = {item.path: item for item in items}
        looks: list[ItemLooked] = []
        for entry in found.items:
            item = by_path.get(str(entry.item.path))
            if item is not None:
                looks.append(ItemLooked(item, str(entry.verdict.value), entry.files, entry.bytes))
        return looks

    async def delete(
        self, items: list[ItemToDelete], title: str, label: str, on_progress: Progress, cancel: asyncio.Event
    ) -> Deletion:
        from app.forge.core.move_to import MoveBusy, MoveProgress, PlaceNotAnswering

        def told(progress: MoveProgress) -> None:
            on_progress(progress.done, progress.total, progress.fraction)

        try:
            result = await self._deleted.delete(self._request(items, title, label), told, cancel)
        except MoveBusy:
            raise EngineBusy from None
        except PlaceNotAnswering:
            raise PlaceTimeout from None
        return Deletion(
            deleted=result.deleted,
            bytes=result.bytes,
            group_id=result.group_id,
            run_id=result.run_id,
            failed=tuple(failure.reason for failure in result.failed),
            cancelled=result.cancelled,
            titles=_marks(result.titles),
            left=tuple(str(folder) for folder in result.left),
        )

    async def listing(self) -> Listing:
        found = await self._deleted.listing()
        return Listing(
            items=tuple(
                Group(
                    group.id, group.title, group.label, group.files, group.bytes, group.deleted_at, group.gone_on,
                    _marks(group.titles),
                )
                for group in found.items
            ),
            bytes=found.bytes,
        )

    async def restore(self, group_id: int) -> PutBack:
        from app.forge.core.move_to import MoveBusy, PlaceNotAnswering

        try:
            back = await self._deleted.restore(group_id)
        except MoveBusy:
            raise EngineBusy from None
        except PlaceNotAnswering:
            raise PlaceTimeout from None
        return PutBack(back.restored, back.taken, back.missing, back.message, _marks(back.titles), back.run_id)

    async def end(self, group_id: int | None) -> Ended:
        from app.forge.core.move_to import MoveBusy, PlaceNotAnswering

        try:
            ended = await self._deleted.end(group_id)
        except MoveBusy:
            raise EngineBusy from None
        except PlaceNotAnswering:
            raise PlaceTimeout from None
        return Ended(ended.ended, ended.bytes, ended.kept, ended.why)

    async def expire(self) -> Ended:
        ended = await self._deleted.expire()
        return Ended(ended.ended, ended.bytes, ended.kept, ended.why)


def forge_deleter(runtime: ForgeRuntime) -> Callable[[], ForgeDeleter | None]:
    """The engine over MediaForge's deleted files once it runs; None before (and when MediaForge is off)."""

    def current() -> ForgeDeleter | None:
        services = runtime.services
        if services is None:
            return None
        return ForgeDeleter(services.deleted, lambda: bool(services.run_lock.locked()))

    return current
