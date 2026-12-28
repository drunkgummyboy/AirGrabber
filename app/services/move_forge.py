"""AirGrabber's two meeting points with MediaForge for "Move to …" (owner 2026-12-28; contract
docs/companion/2026-12-28-move-to-contract.md §1): what its rules say about folders (`ForgeRules`, for the first place), and
its move itself (`ForgeMoveEngine`, behind `move_to.Engine`). Everything from `app.forge` is imported inside the
functions (services never import Forge at the top, `main.py` start-up and the `--server` path included), and the
types here stay AirGrabber's own: the service never sees a `MoveItem` or a `Verdict`.

MediaForge may not be running yet: `forge_rules` and `forge_engine` answer None until it is (never start it from a
request), and the callers say so (`forge_starting`). Logs: nothing of their own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.services.move_places import RuleFolders
from app.services.move_to import (
    EngineBusy,
    EngineItem,
    EngineLook,
    EngineResult,
    PlaceTimeout,
    Progress,
)

if TYPE_CHECKING:
    from app.forge.core.move_to import MoveTo
    from app.forge.runtime import ForgeRuntime


class ForgeRules:
    """`move_places.Rules`: the folders MediaForge's rules watch and send to, once it runs."""

    def __init__(self, runtime: ForgeRuntime) -> None:
        self._runtime = runtime

    async def folders(self) -> RuleFolders | None:
        services = self._runtime.services
        if services is None:
            return None
        from app.forge.models.media import MediaKind

        settings = services.settings.current
        shows: dict[str, str] = {}
        films: dict[str, str] = {}
        landing: dict[str, str] = {}

        def add(kind: MediaKind, folder: str) -> None:
            folder = folder.strip()
            if folder:
                (shows if kind is MediaKind.EPISODE else films).setdefault(_key(folder), folder)

        add(MediaKind.EPISODE, settings.series_folder)
        add(MediaKind.MOVIE, settings.movies_folder)
        for rule in services.rules.current:
            if not rule.on or rule.stays:
                continue
            for kind in rule.kinds():
                target = rule.target(kind)
                library = settings.series_folder if kind is MediaKind.EPISODE else settings.movies_folder
                folder = target.folder if target.to == "folder" else library
                add(kind, folder)
                if rule.airgrabber and folder.strip():
                    landing.setdefault(_key(folder), folder.strip())
        return RuleFolders(
            watched=tuple(services.rules.watched_folders()),
            shows=tuple(shows.values()),
            films=tuple(films.values()),
            landing=tuple(landing.values()),
        )


def _key(folder: str) -> str:
    return folder.strip().replace("/", "\\").rstrip("\\").casefold()


class ForgeMoveEngine:
    """`move_to.Engine` over MediaForge's `MoveTo` (`ForgeServices.move_to`)."""

    def __init__(self, move_to: MoveTo) -> None:
        self._move_to = move_to

    def busy(self) -> bool:
        return bool(self._move_to.auto.parts.run_lock.locked())

    @staticmethod
    def _request(items: list[EngineItem], shows: str, films: str, taken: str) -> Any:
        from app.forge.core.move_to import MoveItem, MoveRequest
        from app.forge.models.media import MediaKind

        return MoveRequest(
            items=tuple(
                MoveItem(
                    Path(item.path), MediaKind(item.kind), item.tmdb_id, item.season, item.episode,
                    item.episode_end, Path(item.root) if item.root else None,
                )
                for item in items
            ),
            shows_folder=Path(shows) if shows.strip() else None,
            films_folder=Path(films) if films.strip() else None,
            taken=taken,  # type: ignore[arg-type]
        )

    async def look(self, items: list[EngineItem], shows: str, films: str, taken: str) -> list[EngineLook]:
        from app.forge.core.move_to import PlaceNotAnswering

        try:
            found = await self._move_to.look(self._request(items, shows, films, taken))
        except PlaceNotAnswering:
            raise PlaceTimeout from None
        by_path = {item.path: item for item in items}
        looks: list[EngineLook] = []
        for entry in found.items:
            item = by_path.get(str(entry.item.path))
            if item is not None:
                looks.append(EngineLook(item, str(entry.verdict.value), entry.have, entry.new))
        return looks

    async def move(
        self, items: list[EngineItem], shows: str, films: str, taken: str,
        on_progress: Progress, cancel: asyncio.Event,
    ) -> EngineResult:
        from app.forge.core.move_to import MoveBusy, MoveProgress, PlaceNotAnswering

        def told(progress: MoveProgress) -> None:
            on_progress(progress.done, progress.total, progress.fraction)

        try:
            result = await self._move_to.move(
                self._request(items, shows, films, taken), told, cancel
            )
        except MoveBusy:
            raise EngineBusy from None
        except PlaceNotAnswering:
            raise PlaceTimeout from None
        return EngineResult(
            moved=result.moved,
            replaced=result.replaced,
            failed=tuple(failure.reason for failure in result.failed),
            cancelled=result.cancelled,
            run_id=result.run_id,
        )


def forge_rules(runtime: ForgeRuntime) -> ForgeRules:
    return ForgeRules(runtime)


def forge_engine(runtime: ForgeRuntime) -> Callable[[], ForgeMoveEngine | None]:
    """The engine over MediaForge's move once it runs; None before (and when MediaForge is off)."""

    def current() -> ForgeMoveEngine | None:
        services = runtime.services
        return None if services is None else ForgeMoveEngine(services.move_to)

    return current
