"""The rules for watched folders as the app's Settings page shows and changes them (the Server's
routes, managers only: `GET` / `PUT /v1/forge/rules`, `PATCH /v1/forge/rules/{id}` (`set_on`,
`set_mode`), `POST /v1/forge/rules/{id}/move`, `DELETE /v1/forge/rules/{id}`; a refusal is 409
`rule_refused`. Under `main.py --server` there is no Settings › Sorting).

`RulesPageService.page()`: the rules in their order with each row's notes (refusals, warnings,
info: `rules.rule_notes`, translated, the folders the renamer's last look couldn't reach among
them), the presets the rules can name, the library folders and the page's settings (`FIELDS`:
Off / Manual / On and the ticks under the rules).

`set_on`, `set_mode`, `move` and `delete` change one rule (by its id) and store the list the same
way; AirGrabber's own rule is switched off, never removed.

`save(rules, changes)`: as a change in Settings › Sorting, all or nothing. Refused (nothing
stored) when a change isn't one of `FIELDS` or isn't a value it can be, when a rule would have a
refusal (`rules.rules_refusal`, the same words as on the PC), or when the list isn't a list the
PC could have made: AirGrabber's own rule changed into another or a second one, a rule twice.
A rule id that isn't stored is a new rule (its first look waits as Manual once: `fresh`, which
`RuleService` works out, never the app). Stored through `RuleService.save`, so the renamer hears
it at once and the rules that now watch what a look skipped are marked fresh first.

Logs give counts and field names only, never a folder or a rule's name.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from app.forge.core.airgrabber_folders import airgrabber_uses
from app.forge.core.rules import destinations, rule_notes, rules_refusal
from app.forge.models.media import TypeHint
from app.forge.models.preset import Preset
from app.forge.models.rules import RULE_EXTRAS, Rule, RuleMode
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t

if TYPE_CHECKING:  # rule_preview loads the renamer; only a preview needs it
    from app.forge.core.rule_preview import RulePreview
    from app.forge.core.watch import Ignored

log = logging.getLogger(__name__)

# The settings on the rules page, beside the rules (Settings › Sorting's own).
FIELDS: tuple[str, ...] = (
    "automatic",
    "clean_downloads",
    "notify_needs",
    "daily_summary",
    "remove_after_forge",
)

NOT_A_SETTING = N_("That setting can't be changed here.")
BAD_VALUE = N_("That value isn't one this setting can have.")
NOT_THE_PCS = N_("These rules don't fit the ones on the PC any more. Open the page again.")
SAVE_FAILED = N_("MediaForge's settings couldn't be saved. The log has the details.")
KEEP_AIRGRABBERS = N_("AirGrabber's own rule can't be removed. Switch it off instead.")


def same_folder(a: str, b: str) -> bool:
    return os.path.normcase(a.rstrip("\\/")) == os.path.normcase(b.rstrip("\\/"))


def watched_by_a_rule(folder: str, rules: Sequence[Rule]) -> bool:
    """Whether a rule of the owner's own (not AirGrabber's) watches `folder`."""
    return any(not rule.airgrabber and same_folder(rule.folder, folder) for rule in rules)


def rule_for_folder(folder: str, airgrabber: Rule | None) -> Rule:
    """"Add a rule for this folder": a new rule watching it, with AirGrabber's rule's routing
    (what it takes, presets, extras, destinations, mode), switched on. It isn't `fresh` here:
    `RuleService` marks it so its first look shows what is already there."""
    if airgrabber is None:
        return Rule(folder=folder)  # Series (Folder) / Movie (Folder)
    return airgrabber.model_copy(
        update={
            "id": 0,
            "name": "",
            "folder": folder,
            "airgrabber": False,
            "on": True,
            "fresh": False,
        }
    )


class NoteView(BaseModel, frozen=True):
    level: Literal["refuse", "warn", "info"]
    text: str  # translated


class PresetChoice(BaseModel, frozen=True):
    name: str
    type: TypeHint
    fits: tuple[str, ...] = ()  # "shows" / "films": the kinds whose menu lists it
    extras: dict[str, bool] = {}  # the extras a rule may change, as this preset ticks them


def _choice(preset: Preset) -> PresetChoice:
    fits = {TypeHint.TV: ("shows",), TypeHint.MOVIE: ("films",)}.get(preset.type, ("shows", "films"))
    extras = {key: bool(getattr(preset.options, key)) for key in sorted(RULE_EXTRAS)}
    return PresetChoice(name=preset.name, type=preset.type, fits=fits, extras=extras)


class RulesPage(BaseModel, frozen=True):
    rules: tuple[Rule, ...]
    notes: tuple[tuple[NoteView, ...], ...]  # one row per rule, in the rule order
    presets: tuple[PresetChoice, ...]
    series_folder: str
    movies_folder: str
    automatic: Literal["off", "trial", "on"]
    clean_downloads: bool
    notify_needs: bool
    daily_summary: bool
    remove_after_forge: bool
    download_folders: tuple[str, ...] = ()  # what AirGrabber's rule watches (shown, not chosen)


class RulesSaved(BaseModel, frozen=True):
    saved: bool
    problem: str = ""  # translated; "" when saved
    page: RulesPage | None = None  # as it is now (with a new rule's id), when saved


class _Rules(Protocol):
    @property
    def current(self) -> tuple[Rule, ...]: ...

    async def save(
        self, rules: Sequence[Rule] | None, changes: Mapping[str, Any]
    ) -> tuple[Rule, ...]: ...


class _Settings(Protocol):
    @property
    def current(self) -> ForgeSettings: ...


class _Presets(Protocol):
    async def list(self) -> list[Preset]: ...


class RulesPageService:
    """`unreachable`: the folders the renamer's last look couldn't reach (as it gives them)."""

    def __init__(
        self,
        rules: _Rules,
        settings: _Settings,
        presets: _Presets,
        unreachable: Callable[[], Collection[str]] = tuple,
    ) -> None:
        self._rules = rules
        self._settings = settings
        self._presets = presets
        self._unreachable = unreachable
        self._lock = asyncio.Lock()  # one change at a time: a change reads the list it stores

    async def page(self) -> RulesPage:
        presets = await self._presets.list()
        return self._page(self._rules.current, self._settings.current, presets)

    def _page(
        self, rules: Sequence[Rule], settings: ForgeSettings, presets: Sequence[Preset]
    ) -> RulesPage:
        notes = rule_notes(
            rules,
            settings,
            presets={preset.name for preset in presets},
            unreachable=list(self._unreachable()),
        )
        return RulesPage(
            rules=tuple(rules),
            notes=tuple(
                tuple(NoteView(level=note.level, text=note.text) for note in row) for row in notes
            ),
            presets=tuple(_choice(preset) for preset in presets),
            series_folder=settings.series_folder,
            movies_folder=settings.movies_folder,
            automatic=settings.automatic,
            clean_downloads=settings.clean_downloads,
            notify_needs=settings.notify_needs,
            daily_summary=settings.daily_summary,
            remove_after_forge=settings.remove_after_forge,
            download_folders=tuple(
                use.folder.path
                for use in airgrabber_uses(settings, destinations(rules, settings))
                if use.use == "watched"
            ),
        )

    async def preview(self, rule: Rule, ignored: Ignored | None) -> RulePreview | None:
        """What the editor would say about `rule` as it is now, unsaved (a rule id that isn't
        stored: a new one, last); None when it claims to be AirGrabber's rule and isn't, or the
        other way round. Nothing is stored."""
        from app.forge.core.rule_preview import preview

        rules = list(self._rules.current)
        index = next((i for i, one in enumerate(rules) if rule.id and one.id == rule.id), None)
        theirs = index is not None and rules[index].airgrabber
        if rule.airgrabber != theirs:
            return None
        if index is None:
            index = len(rules)
            rules.append(rule.model_copy(update={"id": 0}))
        else:
            rules[index] = rule.model_copy(update={"folder": ""}) if theirs else rule
        presets = await self._presets.list()
        return await preview(index, rules, self._settings.current, presets, ignored)

    async def save(
        self, rules: Sequence[Rule] | None, changes: Mapping[str, object]
    ) -> RulesSaved:
        """Store `rules` (the whole list in its order; None: as they are) and `changes`."""
        async with self._lock:
            return await self._save(rules, changes)

    async def _save(
        self, rules: Sequence[Rule] | None, changes: Mapping[str, object]
    ) -> RulesSaved:
        if any(name not in FIELDS for name in changes):
            return RulesSaved(saved=False, problem=t(NOT_A_SETTING))
        current = self._settings.current
        try:
            after = ForgeSettings.model_validate({**current.model_dump(), **changes})
        except ValidationError:
            return RulesSaved(saved=False, problem=t(BAD_VALUE))
        wanted = _as_stored(rules, self._rules.current) if rules is not None else None
        if rules is not None and wanted is None:
            return RulesSaved(saved=False, problem=t(NOT_THE_PCS))
        presets = await self._presets.list()
        names = {preset.name for preset in presets}
        problem = rules_refusal(
            wanted if wanted is not None else self._rules.current, after, presets=names
        )
        if problem is not None:
            return RulesSaved(saved=False, problem=problem)
        try:
            saved = await self._rules.save(wanted, dict(changes))
        except Exception as exc:  # forge.db couldn't be written
            log.error("The app's rules couldn't be saved (%s)", type(exc).__name__)
            return RulesSaved(saved=False, problem=t(SAVE_FAILED))
        log.info(
            "The app saved %s rule(s)%s",
            len(saved) if wanted is not None else "no",
            f" and {', '.join(sorted(changes))}" if changes else "",
        )
        return RulesSaved(
            saved=True, page=self._page(saved, self._settings.current, presets)
        )

    # -- one rule at a time (the list read and stored in one step, one change at a time) --------

    async def set_on(self, rule_id: int, on: bool) -> RulesSaved:
        """A rule's switch (AirGrabber's: "Use AirGrabber's downloads")."""
        return await self._change(rule_id, lambda rules, i: _replaced(rules, i, on=on))

    async def set_mode(self, rule_id: int, mode: RuleMode) -> RulesSaved:
        """A rule's Automatic / Manual."""
        return await self._change(rule_id, lambda rules, i: _replaced(rules, i, mode=mode))

    async def move(self, rule_id: int, to: int) -> RulesSaved:
        """The rule to place `to` (from 0) in the order: the first rule that fits takes a file."""

        def moved(rules: list[Rule], index: int) -> list[Rule]:
            rule = rules.pop(index)
            rules.insert(min(max(to, 0), len(rules)), rule)
            return rules

        return await self._change(rule_id, moved)

    async def delete(self, rule_id: int) -> RulesSaved:
        """The rule removed (AirGrabber's own rule can't be: it is switched off instead)."""

        def deleted(rules: list[Rule], index: int) -> list[Rule] | None:
            if rules[index].airgrabber:
                return None
            del rules[index]
            return rules

        return await self._change(rule_id, deleted, refused=t(KEEP_AIRGRABBERS))

    async def add_rule_for(self, folder: str) -> RulesSaved:
        """Settings › Sorting's "Add a rule for this folder" (one of AirGrabber's suggested
        folders): a rule watching it with AirGrabber's rule's routing, last (`rule_for_folder`);
        refused once a rule of the owner's watches it."""
        async with self._lock:
            rules = list(self._rules.current)
            if watched_by_a_rule(folder, rules):
                return RulesSaved(saved=False, problem=t(NOT_THE_PCS))
            airgrabber = next((rule for rule in rules if rule.airgrabber), None)
            return await self._save([*rules, rule_for_folder(folder, airgrabber)], {})

    async def _change(
        self,
        rule_id: int,
        change: Callable[[list[Rule], int], list[Rule] | None],
        *,
        refused: str = "",
    ) -> RulesSaved:
        async with self._lock:
            rules = list(self._rules.current)
            index = next((i for i, rule in enumerate(rules) if rule.id == rule_id), None)
            if index is None:
                return RulesSaved(saved=False, problem=t(NOT_THE_PCS))
            changed = change(rules, index)
            if changed is None:
                return RulesSaved(saved=False, problem=refused or t(NOT_THE_PCS))
            return await self._save(changed, {})


def _replaced(rules: list[Rule], index: int, **update: object) -> list[Rule]:
    rules[index] = rules[index].model_copy(update=update)
    return rules


def _as_stored(rules: Sequence[Rule], stored: Sequence[Rule]) -> list[Rule] | None:
    """`rules` as RuleService takes them: an id that isn't stored made 0 (a new rule), `fresh`
    left to RuleService. None when they aren't a list the PC could have made: a rule twice,
    AirGrabber's rule twice, under another id, or a stored rule made into AirGrabber's."""
    known = {rule.id: rule for rule in stored}
    ids = [rule.id for rule in rules if rule.id in known]
    if len(ids) != len(set(ids)):
        return None
    theirs = [rule for rule in rules if rule.airgrabber]
    if len(theirs) > 1:
        return None
    for rule in rules:
        before = known.get(rule.id)
        if rule.airgrabber and (before is None or not before.airgrabber):
            return None
        if before is not None and before.airgrabber and not rule.airgrabber:
            return None
    return [
        rule.model_copy(update={"id": rule.id if rule.id in known else 0, "fresh": False})
        for rule in rules
    ]
