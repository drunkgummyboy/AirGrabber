"""MediaForge's Series and Movies folders as destinations: `ForgeSettings.series_folder` /
`movies_folder`, where rules moving to "your Series / Movies folder" and files added by hand with
Move to library folder go.

Settings' Folders page marks them in its lists ("sorted series go here": app/ui/folders_page.py's
`Destinations`, through app/forge/ui/settings_pages.py's `LibraryDestinations`, which turns a
refusal into Settings' `Refused`), and the server's Folders routes change them the same way
without the window (`GET /v1/folders`' `sorted`, `PUT /v1/folders/sorted`; no Tk here).
`start()` starts Forge if nothing has yet; until it is ready
nothing is known (`ready`), and when it can't start `reason` says why. A change is refused
(`DestinationRefused`, its sentence translated) when it leaves a rule with a refusal
(`rules.rules_refusal`, as Sorting's changes), and stored as Sorting stores its settings
(`RuleService.save`: the rules that will watch more are marked first, nothing moves unseen).
Logs never name a folder. `ForgeDestinations.of(services)` is Forge's own, started
(`ForgeServices.destinations`); `save` answers with `DestinationsSaved` instead of raising.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from app.forge.models.rules import Rule
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t

log = logging.getLogger(__name__)

DestinationKind = Literal["series", "film"]  # as the Folders page's lists (series / film folders)
DESTINATION_FIELDS: dict[DestinationKind, str] = {
    "series": "series_folder",
    "film": "movies_folder",
}

UNAVAILABLE = N_("MediaForge isn't available.")
SAVE_FAILED = N_("MediaForge's settings couldn't be saved. The log has the details.")


class DestinationRefused(Exception):
    """A change that can't be stored; `str()` is the sentence to show (translated)."""


class DestinationsSaved(BaseModel, frozen=True):
    saved: bool  # False: refused, nothing stored
    changed: bool = False  # False when saved: they were so already
    problem: str = ""  # translated
    series: str = ""  # the destinations as they are now
    films: str = ""


class _Started:
    """A ForgeRuntime that has started: ForgeServices' own (`ForgeDestinations.of`)."""

    reason = ""

    def __init__(self, services: object) -> None:
        self.services: object | None = services

    async def start(self) -> object | None:
        return self.services


class _Runtime(Protocol):
    """What it needs of the ForgeRuntime (tests pass a fake)."""

    @property
    def reason(self) -> str: ...

    @property
    def services(self) -> object | None: ...

    async def start(self) -> object | None: ...


class _Settings(Protocol):
    @property
    def current(self) -> ForgeSettings: ...

    async def update(self, **changes: Any) -> ForgeSettings: ...

    def subscribe(self, listener: Callable[[ForgeSettings], None]) -> Callable[[], None]: ...


class _Rules(Protocol):
    @property
    def current(self) -> Sequence[Rule]: ...

    async def save(
        self, rules: Sequence[Rule] | None, changes: Mapping[str, Any]
    ) -> Sequence[Rule]: ...


class ForgeDestinations:
    @classmethod
    def of(cls, services: object) -> ForgeDestinations:
        """Over Forge's own services (started): `ForgeServices.destinations`, for the server's
        Folders route."""
        return cls(_Started(services))

    def __init__(self, forge: _Runtime) -> None:
        self._forge = forge
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: Callable[[], None] | None = None
        self._failed = False
        self._closed = False

    def _settings(self) -> _Settings | None:
        settings: _Settings | None = getattr(self._forge.services, "settings", None)
        return settings

    def _rules(self) -> _Rules | None:
        rules: _Rules | None = getattr(self._forge.services, "rules", None)
        return rules

    @property
    def ready(self) -> bool:
        return self._settings() is not None

    @property
    def reason(self) -> str:
        """Why MediaForge isn't there ("" while it is getting ready or once it is)."""
        return (self._forge.reason or t(UNAVAILABLE)) if self._failed else ""

    def folder(self, kind: DestinationKind) -> str:
        """Where sorted files of `kind` go ("": not chosen, or not known yet)."""
        settings = self._settings()
        if settings is None:
            return ""
        value: str = getattr(settings.current, DESTINATION_FIELDS[kind])
        return value

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """`listener` hears Forge getting ready (or failing) and every change of the folders."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _tell(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def start(self) -> bool:
        """Forge started (if nothing has yet); True once the folders are known."""
        if self._forge.services is None:
            await self._forge.start()
        settings = self._settings()
        if self._closed:
            return settings is not None
        if settings is None:
            self._failed = True
        elif self._unsubscribe is None:
            self._unsubscribe = settings.subscribe(lambda _settings: self._tell())
        self._tell()
        return settings is not None

    def close(self) -> None:
        """The page went: nothing is heard any more."""
        self._closed = True
        self._listeners.clear()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    @staticmethod
    def _changes(folders: Mapping[DestinationKind, str]) -> dict[str, str]:
        return {DESTINATION_FIELDS[kind]: folder for kind, folder in folders.items()}

    def problem(self, folders: Mapping[DestinationKind, str]) -> str | None:
        """Why these folders can't be the destinations (a rule would be refused), or None."""
        from app.forge.core.rules import rules_from_settings, rules_refusal  # not at import time

        source = self._settings()
        if source is None:
            return None
        settings = source.current.model_copy(update=self._changes(folders))
        rules = self._rules()
        stored = list(rules.current) if rules is not None else rules_from_settings(settings)
        return rules_refusal(stored, settings)

    async def store(self, folders: Mapping[DestinationKind, str]) -> bool:
        """Store these destinations (False: they are so already). Raises DestinationRefused when
        a rule would be refused or forge.db couldn't be written (nothing stored then)."""
        source = self._settings()
        if source is None:
            return False
        changes = {
            name: value
            for name, value in self._changes(folders).items()
            if getattr(source.current, name) != value
        }
        if not changes:
            return False
        problem = self.problem(folders)
        if problem is not None:
            raise DestinationRefused(problem)
        rules = self._rules()
        try:
            if rules is not None:
                await rules.save(None, changes)
            else:
                await source.update(**changes)
        except Exception as exc:  # a bad value, or forge.db couldn't be written
            log.error("MediaForge's library folders couldn't be saved (%s)", type(exc).__name__)
            raise DestinationRefused(t(SAVE_FAILED)) from exc
        return True

    def folders(self) -> dict[DestinationKind, str]:
        """Both destinations ("": not chosen)."""
        return {"series": self.folder("series"), "film": self.folder("film")}

    async def save(self, folders: Mapping[DestinationKind, str]) -> DestinationsSaved:
        """`store`, its refusal as an answer (the server's route)."""
        try:
            changed = await self.store(folders)
        except DestinationRefused as refused:
            return DestinationsSaved(saved=False, problem=str(refused), **self._now())
        return DestinationsSaved(saved=True, changed=changed, **self._now())

    def _now(self) -> dict[str, str]:
        return {"series": self.folder("series"), "films": self.folder("film")}
