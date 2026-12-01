"""MediaForge's naming as the app's Settings page shows and changes it (the Server's routes; under
`main.py --server` there is no Settings › Naming): the presets with a sample name each, the names
language and the remembered matches.

As Settings › Naming does it, one change at a time and each stored at once:
- `save_preset(preset, old_name)` adds a preset (last; `old_name` None) or changes one in place
  (renamed too). A name is needed and no two may be the same (ignoring case: the right-click
  menu's keys don't tell them apart); an empty format names a file by its name (year).
- `delete_preset(name)`, never the last one.
- After a rename or a delete: the rules for watched folders follow a renamed preset
  (`RuleService.presets_renamed`; a deleted one leaves its rules saying "its preset is gone", as on
  the PC), the stored Series / Movies presets follow (a deleted one handed to the first of its
  type, else Auto, else the first), the queue's remembered ones (`last_preset`, `last_show_preset`,
  `last_film_preset`) follow (a deleted one to the first of its type, or forgotten), and the
  right-click menu's chosen presets follow and the menu is rewritten
  (`context_menu.follow_presets` / `refresh_from`, Windows only).
- `set_language(code)`: one of `LANGUAGES`.
- `forget_match(key)` / `forget_all_matches()`: what the owner picked for uncertain matches.

`sample(fmt, type)` gives a format's sample path(s) and the codes it doesn't know, for an editor's
live sample. Logs give counts only, never a preset's name.

The Server's routes (managers only; a refusal is 409 `naming_refused` with the sentence and the
page): `GET /v1/forge/naming`, `POST /v1/forge/presets`, `PUT` / `DELETE /v1/forge/presets/{name}`,
`GET /v1/forge/presets/sample?format=&type=`, `PUT /v1/forge/naming/language`,
`DELETE /v1/forge/matches/{key}` and `DELETE /v1/forge/matches`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from pydantic import BaseModel

from app.forge.core.formatter import render
from app.forge.models.match import RememberedMatch
from app.forge.models.media import MediaKind, TypeHint
from app.forge.models.naming import DEFAULT_FORMAT, LANGUAGES, SAMPLE_EXTENSION, SAMPLES
from app.forge.models.preset import Preset, PresetOptions
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t

log = logging.getLogger(__name__)

NAME_NEEDED = N_("Give every preset a name.")  # Settings › Naming's words
NAME_TWICE = N_("Two presets are called “{name}”. Give each its own name.")
KEEP_ONE = N_("Keep at least one preset.")
PRESET_GONE = N_("That preset isn't there any more. Choose another.")
NOT_A_LANGUAGE = N_("That language isn't one MediaForge offers.")
MATCH_GONE = N_("That match isn't remembered any more.")
SAVE_FAILED = N_("MediaForge's settings couldn't be saved. The log has the details.")
MATCH_SHOW = N_("{title} → {label} · show")
MATCH_MOVIE = N_("{title} → {label} · movie")

_CHOICES: dict[str, TypeHint] = {"series_preset": TypeHint.TV, "movies_preset": TypeHint.MOVIE}
_LAST = ("last_preset", "last_show_preset", "last_film_preset")


class Sample(BaseModel, frozen=True):
    lines: tuple[str, ...]  # the sample episode's and / or film's path ("\\" between folders)
    unknown: tuple[str, ...]  # codes the formatter doesn't know, each once


class PresetView(BaseModel, frozen=True):
    name: str
    type: TypeHint
    format: str
    options: PresetOptions
    sample: Sample


class MatchView(BaseModel, frozen=True):
    key: str  # which one (`match_key`), to forget it
    kind: MediaKind
    title: str  # the title as the file names it, normalised
    year: int | None
    text: str  # as Settings lists it ("Dune (2021) → Dune (2021) · movie"), translated
    uses_tmdb: bool  # False: "Don't use TMDB" for this title


class NamingPage(BaseModel, frozen=True):
    presets: tuple[PresetView, ...]
    tmdb_language: str
    languages: tuple[str, ...]  # the codes on offer (the app names them)
    matches: tuple[MatchView, ...]


class NamingSaved(BaseModel, frozen=True):
    saved: bool
    problem: str = ""  # translated; "" when saved
    page: NamingPage | None = None  # as it is now, when saved


class _Presets(Protocol):
    async def list(self) -> list[Preset]: ...

    async def replace_all(self, presets: Sequence[Preset]) -> None: ...


class _Settings(Protocol):
    @property
    def current(self) -> ForgeSettings: ...

    async def update(self, **changes: Any) -> ForgeSettings: ...


class _Rules(Protocol):
    async def presets_renamed(self, renamed: Mapping[str, str]) -> None: ...


class _Matches(Protocol):
    async def list(self) -> list[RememberedMatch]: ...

    async def forget(self, match: RememberedMatch) -> None: ...

    async def clear(self) -> None: ...


def sample(fmt: str, type_hint: TypeHint) -> Sample:
    """`fmt` on the sample episode and / or film (Settings › Naming's live sample)."""
    lines: list[str] = []
    unknown: list[str] = []
    for media in SAMPLES[type_hint]:
        rendered = render(fmt or DEFAULT_FORMAT, media, SAMPLE_EXTENSION)
        lines.append("\\".join(rendered.parts))
        unknown.extend(code for code in rendered.unknown if code not in unknown)
    return Sample(lines=tuple(lines), unknown=tuple(unknown))


def match_key(match: RememberedMatch) -> str:
    return f"{match.kind.value}:{match.year or ''}:{match.norm_title}"


def _match_view(match: RememberedMatch) -> MatchView:
    title = f"{match.norm_title} ({match.year})" if match.year else match.norm_title
    text = MATCH_SHOW if match.kind is MediaKind.EPISODE else MATCH_MOVIE
    return MatchView(
        key=match_key(match),
        kind=match.kind,
        title=match.norm_title,
        year=match.year,
        text=t(text, title=title, label=t(match.label)),  # "Don't use TMDB" is stored in English
        uses_tmdb=match.tmdb_id is not None,
    )


def name_problem(names: Sequence[str]) -> str | None:
    """Why these preset names can't be stored (translated), or None."""
    if any(not name for name in names):
        return t(NAME_NEEDED)
    seen: set[str] = set()
    for name in names:
        if name.casefold() in seen:
            return t(NAME_TWICE, name=name)
        seen.add(name.casefold())
    return None


def _first_of(presets: Sequence[Preset], wanted: TypeHint) -> str | None:
    for type_hint in (wanted, TypeHint.AUTO):
        found = next((p.name for p in presets if p.type is type_hint), None)
        if found is not None:
            return found
    return presets[0].name if presets else None


def followed(
    settings: ForgeSettings,
    before: Sequence[Preset],
    now: Sequence[Preset],
    renamed: Mapping[str, str],
    removed: Sequence[str],
) -> dict[str, Any]:
    """The settings that follow a renamed or deleted preset (only those that change)."""
    changes: dict[str, Any] = {}
    for field, wanted in _CHOICES.items():
        value: str = getattr(settings, field)
        if value in renamed:
            changes[field] = renamed[value]
        elif value in removed:
            fallback = _first_of(now, wanted)
            if fallback is not None:
                changes[field] = fallback
    for field in _LAST:
        last: str | None = getattr(settings, field)
        if last is None:
            continue
        if last in renamed:
            changes[field] = renamed[last]
        elif last in removed:
            kind = next((p.type for p in before if p.name == last), None)
            changes[field] = next((p.name for p in now if p.type is kind), None)
    return changes


class NamingService:
    def __init__(
        self,
        presets: _Presets,
        settings: _Settings,
        rules: _Rules,
        matches: _Matches,
        *,
        menu: Callable[[Sequence[str], Mapping[str, str], Sequence[str]], Any] | None = None,
    ) -> None:
        """`menu(names, renamed, removed)`: the right-click menu follows a change (default:
        app/forge/context_menu.py's `follow_presets` and `refresh_from`; tests pass a fake)."""
        self._presets = presets
        self._settings = settings
        self._rules = rules
        self._matches = matches
        self._menu = menu
        self._lock = asyncio.Lock()  # one change at a time: a change reads what it stores

    async def page(self) -> NamingPage:
        presets = await self._presets.list()
        matches = await self._matches.list()
        return NamingPage(
            presets=tuple(
                PresetView(
                    name=p.name,
                    type=p.type,
                    format=p.format,
                    options=p.options,
                    sample=sample(p.rule, p.type),
                )
                for p in presets
            ),
            tmdb_language=self._settings.current.tmdb_language,
            languages=LANGUAGES,
            matches=tuple(_match_view(m) for m in matches),
        )

    async def save_preset(self, preset: Preset, old_name: str | None = None) -> NamingSaved:
        """Add `preset` (last) or, with `old_name`, change that one in place (renamed too)."""
        preset = preset.model_copy(
            update={"name": preset.name.strip(), "format": preset.format.strip() or DEFAULT_FORMAT}
        )
        async with self._lock:
            stored = await self._presets.list()
            if old_name is None:
                now = [*stored, preset]
            else:
                index = next((i for i, p in enumerate(stored) if p.name == old_name), None)
                if index is None:
                    return NamingSaved(saved=False, problem=t(PRESET_GONE))
                now = [*stored[:index], preset, *stored[index + 1 :]]
            problem = name_problem([p.name for p in now])
            if problem is not None:
                return NamingSaved(saved=False, problem=problem)
            renamed = (
                {old_name: preset.name}
                if old_name is not None and old_name != preset.name
                else {}
            )
            return await self._store(stored, now, renamed, ())

    async def delete_preset(self, name: str) -> NamingSaved:
        async with self._lock:
            stored = await self._presets.list()
            if not any(p.name == name for p in stored):
                return NamingSaved(saved=False, problem=t(PRESET_GONE))
            now = [p for p in stored if p.name != name]
            if not now:
                return NamingSaved(saved=False, problem=t(KEEP_ONE))
            return await self._store(stored, now, {}, (name,))

    async def _store(
        self,
        before: Sequence[Preset],
        now: Sequence[Preset],
        renamed: Mapping[str, str],
        removed: Sequence[str],
    ) -> NamingSaved:
        try:
            await self._presets.replace_all(now)
            if renamed:
                await self._rules.presets_renamed(renamed)
            changes = followed(self._settings.current, before, now, renamed, removed)
            if changes:
                await self._settings.update(**changes)
        except Exception as exc:  # forge.db couldn't be written
            log.error("The app's preset change couldn't be saved (%s)", type(exc).__name__)
            return NamingSaved(saved=False, problem=t(SAVE_FAILED))
        if renamed or removed or len(now) != len(before):
            await self._follow_menu([p.name for p in now], renamed, removed)
        log.info(
            "The app stored the presets: %d now (%d renamed, %d removed)",
            len(now),
            len(renamed),
            len(removed),
        )
        return NamingSaved(saved=True, page=await self.page())

    async def _follow_menu(
        self, names: Sequence[str], renamed: Mapping[str, str], removed: Sequence[str]
    ) -> None:
        if self._menu is not None:
            await self._menu(names, renamed, removed)
            return
        from app.forge import context_menu  # not at import time (the registry, Windows only)

        try:
            chosen = list(self._settings.current.context_menu_presets)
            after = context_menu.follow_presets(chosen, names, renamed, removed)
            if after != chosen:
                await self._settings.update(context_menu_presets=after)
        except Exception as exc:  # the presets are stored; the menu catches up at Forge's start
            log.error("The right-click menu's presets couldn't follow (%s)", type(exc).__name__)
            return
        await context_menu.refresh_from(_MenuSources(self._presets, self._settings))

    async def set_language(self, code: str) -> NamingSaved:
        if code not in LANGUAGES:
            return NamingSaved(saved=False, problem=t(NOT_A_LANGUAGE))
        async with self._lock:
            try:
                if self._settings.current.tmdb_language != code:
                    await self._settings.update(tmdb_language=code)
            except Exception as exc:
                log.error("The names language couldn't be saved (%s)", type(exc).__name__)
                return NamingSaved(saved=False, problem=t(SAVE_FAILED))
            log.info("The app set the names language")
            return NamingSaved(saved=True, page=await self.page())

    async def forget_match(self, key: str) -> NamingSaved:
        async with self._lock:
            found = next((m for m in await self._matches.list() if match_key(m) == key), None)
            if found is None:
                return NamingSaved(saved=False, problem=t(MATCH_GONE))
            await self._matches.forget(found)
            log.info("The app forgot 1 remembered match")
            return NamingSaved(saved=True, page=await self.page())

    async def forget_all_matches(self) -> NamingSaved:
        async with self._lock:
            count = len(await self._matches.list())
            await self._matches.clear()
            log.info("The app forgot %d remembered match(es)", count)
            return NamingSaved(saved=True, page=await self.page())


class _MenuSources:
    """What `context_menu.refresh_from` reads: the presets and the settings."""

    def __init__(self, presets: _Presets, settings: _Settings) -> None:
        self.presets = presets
        self.settings = settings
