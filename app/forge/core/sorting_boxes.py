"""Settings › Sorting's "Ignored" and "AirGrabber's downloads" boxes without the window (the
Server's routes, managers only; under `main.py --server` there is no Settings window). The
window's page (app/forge/ui/settings_pages.py) builds its boxes from the same pure parts here.

- `ignored_box()`: what Sorting leaves alone (the queue's "Leave it alone ▾"), each entry by a
  `file_key` id with its name as the window shows it (📁 before a folder); `stop_ignoring(id)`
  at once, `ignore_again(id)` its Undo (an entry stopped this run).
- `airgrabber_box()`: AirGrabber's download folders, each with why (or why not) its rule watches
  it (`airgrabber_folders.use_text`), bright while AirGrabber's rule is on and watches it, "Add
  a rule for this folder" on a suggestion no rule watches yet (`add_rule_for(id)`: a rule with
  AirGrabber's rule's routing, `rules_page.rule_for_folder`, stored as Sorting stores it,
  `RulesPageService.add_rule_for`), and what to choose when AirGrabber names no folder here
  (`ask`, a link to Settings › Folders).
- `subscribe(listener)`: an ignore made or stopped anywhere, or MediaForge's settings changed
  (AirGrabber's folders come with them).

The folder paths are the user's own settings (the window shows them too); an ignored entry
goes by its name only. Logs give counts only, never a path or a name.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol

from pydantic import BaseModel

from app.forge.core.airgrabber_folders import FolderUse, airgrabber_uses, ask_text, use_text
from app.forge.core.owner_waits import file_key
from app.forge.core.rules import destinations
from app.forge.core.rules_page import SAVE_FAILED, RulesSaved, watched_by_a_rule
from app.forge.core.sorting_words import (
    ADD_RULE_FOR,
    AIRGRABBER_HINT,
    AIRGRABBER_TITLE,
    IGNORED_TEXT,
    IGNORED_TITLE,
    NOTHING_IGNORED,
    STOP_IGNORING,
    ignored_text,
)
from app.forge.models.ignored import IgnoredPath
from app.forge.models.rules import Rule
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t

log = logging.getLogger(__name__)

GONE = N_("That isn't in the list any more.")


# -- the pure parts (the window's page uses them too) -----------------------------------------------


class FolderLook(NamedTuple):
    """One of AirGrabber's folders as the box shows it."""

    use: FolderUse
    text: str  # why (or why not) it is watched, translated
    bright: bool  # AirGrabber's rule is on and watches it (else muted)
    can_add: bool  # a suggestion no rule watches yet: "Add a rule for this folder"


def folder_looks(
    rules: Sequence[Rule], settings: ForgeSettings, airgrabber: Rule | None
) -> list[FolderLook]:
    """AirGrabber's folders as the box lists them, in their order (`rules`: as shown;
    `airgrabber`: AirGrabber's rule, None when there is none)."""
    on = airgrabber is not None and airgrabber.on
    return [
        FolderLook(
            use,
            use_text(use),
            on and use.use == "watched",
            use.use == "suggested" and not watched_by_a_rule(use.folder.path, rules),
        )
        for use in airgrabber_uses(settings, destinations(rules, settings))
    ]


def folder_ask(settings: ForgeSettings, airgrabber: Rule | None) -> str:
    """What to choose when AirGrabber names no folder on this PC, while its rule is on (a link
    to Settings › Folders); "" otherwise."""
    on = airgrabber is not None and airgrabber.on
    return ask_text(settings.airgrabber) if on else ""


# -- the app's boxes ---------------------------------------------------------------------------------


class IgnoredRow(BaseModel, frozen=True):
    id: str  # `file_key` of its path
    name: str
    folder: bool
    text: str  # as the window lists it ("📁  Downloads")


class IgnoredBox(BaseModel, frozen=True):
    title: str
    hint: str
    rows: tuple[IgnoredRow, ...]
    empty: str  # "Nothing ignored." when there are no rows, else ""
    stop_label: str  # "Stop ignoring"


class AirGrabberFolderRow(BaseModel, frozen=True):
    id: str  # `file_key` of its path
    path: str  # as the window shows it
    text: str
    bright: bool
    can_add: bool


class AirGrabberBox(BaseModel, frozen=True):
    title: str
    hint: str
    rows: tuple[AirGrabberFolderRow, ...]
    ask: str  # "" or what to choose in Settings › Folders
    add_label: str  # "Add a rule for this folder"


class BoxChanged(BaseModel, frozen=True):
    done: bool
    problem: str = ""  # translated; "" when done


class _Ignored(Protocol):
    @property
    def entries(self) -> tuple[IgnoredPath, ...]: ...

    async def ignore(self, path: Path, *, folder: bool) -> IgnoredPath: ...

    async def stop_ignoring(self, path: Path) -> bool: ...

    def subscribe(
        self, listener: Callable[[tuple[IgnoredPath, ...]], None]
    ) -> Callable[[], None]: ...


class _Rules(Protocol):
    @property
    def current(self) -> tuple[Rule, ...]: ...

    @property
    def airgrabber_rule(self) -> Rule: ...


class _Settings(Protocol):
    @property
    def current(self) -> ForgeSettings: ...

    def subscribe(self, listener: Callable[[ForgeSettings], None]) -> Callable[[], None]: ...


class _AddRule(Protocol):
    async def add_rule_for(self, folder: str) -> RulesSaved: ...


class SortingBoxes:
    def __init__(
        self, ignored: _Ignored, rules: _Rules, settings: _Settings, adder: _AddRule
    ) -> None:
        """`adder`: stores "Add a rule for this folder" as Sorting stores a change
        (`RulesPageService.add_rule_for`)."""
        self._ignored = ignored
        self._rules = rules
        self._settings = settings
        self._adder = adder
        self._stopped: dict[str, IgnoredPath] = {}  # stopped this run, for Undo

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` when the ignore list or MediaForge's settings change."""
        stops = (
            self._ignored.subscribe(lambda _entries: listener()),
            self._settings.subscribe(lambda _settings: listener()),
        )

        def unsubscribe() -> None:
            for stop in stops:
                stop()

        return unsubscribe

    # -- Ignored ------------------------------------------------------------------------------------

    def ignored_box(self) -> IgnoredBox:
        rows = tuple(
            IgnoredRow(id=file_key(e.path), name=e.name, folder=e.folder, text=ignored_text(e))
            for e in self._ignored.entries
        )
        return IgnoredBox(
            title=t(IGNORED_TITLE),
            hint=t(IGNORED_TEXT),
            rows=rows,
            empty="" if rows else t(NOTHING_IGNORED),
            stop_label=t(STOP_IGNORING),
        )

    async def stop_ignoring(self, entry_id: str) -> BoxChanged:
        """Stop ignoring an entry, at once (`ignore_again` is its Undo)."""
        entry = next((e for e in self._ignored.entries if file_key(e.path) == entry_id), None)
        if entry is None:
            return BoxChanged(done=False, problem=t(GONE))
        try:
            await self._ignored.stop_ignoring(entry.path)
        except Exception as exc:  # forge.db
            log.error("Stopping to ignore failed (%s)", type(exc).__name__)
            return BoxChanged(done=False, problem=t(SAVE_FAILED))
        self._stopped[entry_id] = entry
        log.info("The app stopped ignoring 1 %s", "folder" if entry.folder else "file")
        return BoxChanged(done=True)

    async def ignore_again(self, entry_id: str) -> BoxChanged:
        """Stop ignoring's Undo: an entry stopped this run is ignored again."""
        entry = self._stopped.get(entry_id)
        if entry is None:
            return BoxChanged(done=False, problem=t(GONE))
        try:
            await self._ignored.ignore(entry.path, folder=entry.folder)
        except Exception as exc:  # forge.db
            log.error("Ignoring again failed (%s)", type(exc).__name__)
            return BoxChanged(done=False, problem=t(SAVE_FAILED))
        del self._stopped[entry_id]
        return BoxChanged(done=True)

    # -- AirGrabber's downloads ----------------------------------------------------------------------

    def airgrabber_box(self) -> AirGrabberBox:
        rules, settings = self._rules.current, self._settings.current
        airgrabber = self._rules.airgrabber_rule
        rows = tuple(
            AirGrabberFolderRow(
                id=file_key(Path(look.use.folder.path)),
                path=look.use.folder.path,
                text=look.text,
                bright=look.bright,
                can_add=look.can_add,
            )
            for look in folder_looks(rules, settings, airgrabber)
        )
        return AirGrabberBox(
            title=t(AIRGRABBER_TITLE),
            hint=t(AIRGRABBER_HINT),
            rows=rows,
            ask=folder_ask(settings, airgrabber),
            add_label=t(ADD_RULE_FOR),
        )

    async def add_rule_for(self, folder_id: str) -> BoxChanged:
        """A suggestion's "Add a rule for this folder" (refused once a rule watches it)."""
        rules, settings = self._rules.current, self._settings.current
        look = next(
            (
                look
                for look in folder_looks(rules, settings, self._rules.airgrabber_rule)
                if file_key(Path(look.use.folder.path)) == folder_id
            ),
            None,
        )
        if look is None or not look.can_add:
            return BoxChanged(done=False, problem=t(GONE))
        saved = await self._adder.add_rule_for(look.use.folder.path)
        return BoxChanged(done=saved.saved, problem=saved.problem)
