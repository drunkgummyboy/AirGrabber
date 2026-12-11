"""What the rule editor says about a rule that isn't saved yet: the "Right now in …" lines of its
live check, how its presets would name a film or an episode, its notes and the words that follow
the choices. Shared by the PC's editor (app/forge/ui/rule_editor.py takes its words and examples
from here) and the Server's `POST /v1/forge/rules/preview`.

- `preview(index, rules, settings, presets, ignored)`: all of it for `rules[index]` (the unsaved
  rule in its place), each watched folder read as the editor's check reads it (`rule_check.peek`:
  a thread under the look's time limit). Lines are counts per reason, never a file's name.
- `airgrabber_watched(rules, settings)`: the folders AirGrabber's rule watches (the editor shows
  them instead of a folder).

No Tk. Logs nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.forge.core.airgrabber_folders import airgrabber_uses
from app.forge.core.formatter import name_file
from app.forge.core.rule_check import explain, peek
from app.forge.core.rule_rows import check_lines, last_name, made_name, name_of
from app.forge.core.rules import PRESET_GONE, destinations, rule_notes
from app.forge.core.watch import Ignored
from app.forge.models.media import MediaKind, ParsedMedia, ResolvedMedia
from app.forge.models.naming import SAMPLE_EPISODE, SAMPLE_EXTENSION, SAMPLE_MOVIE
from app.forge.models.preset import Preset, with_options
from app.forge.models.rules import Rule
from app.forge.models.settings import ForgeSettings
from app.i18n import N_, t

NAME_HINT = N_(
    "Shown in the queue as “Rule: {name}”. Leave it empty to have one made from your choices."
)
NAMES_LIKE = N_("This preset names them like: {example}")
TICKS_NOTE = N_("Ticked as in the preset. A change here is for this rule only.")
SORT_NOTE = N_("(the preset's folders are made here, e.g. {example})")
RIGHT_NOW = N_("Right now in {folder}")
UNREACHABLE = N_("Can't reach this folder right now")
NO_DOWNLOADS = N_("No downloads in this folder right now.")

_SAMPLES: dict[MediaKind, ResolvedMedia] = {
    MediaKind.EPISODE: SAMPLE_EPISODE,
    MediaKind.MOVIE: SAMPLE_MOVIE,
}

type Files = list[tuple[Path, ParsedMedia]]
type Peek = Callable[[Path], Awaitable[Files | None]]


class PreviewLine(BaseModel, frozen=True):
    text: str  # translated
    fits: bool  # these files go to this rule (the editor draws the others muted)


class PreviewFolder(BaseModel, frozen=True):
    heading: str  # "Right now in Downloads"
    state: Literal["ok", "unreachable", "empty"]
    lines: tuple[PreviewLine, ...]  # unreachable / empty: the one line that says so


class PreviewNote(BaseModel, frozen=True):
    level: Literal["refuse", "warn", "info"]
    text: str  # translated


class PerKind(BaseModel, frozen=True):
    """A text per kind the rule takes; None for a kind it doesn't take, or nothing to say."""

    shows: str | None = None
    films: str | None = None


class RulePreview(BaseModel, frozen=True):
    folders: tuple[PreviewFolder, ...]  # none while no folder is chosen
    examples: PerKind  # "This preset names them like: …"
    preset_gone: PerKind  # under a kind's preset menu
    name_placeholder: str  # the name made from the choices
    name_hint: str
    sort_note: str  # under "Sort them inside this folder"
    notes: tuple[PreviewNote, ...]


def airgrabber_watched(rules: Sequence[Rule], settings: ForgeSettings) -> list[str]:
    uses = airgrabber_uses(settings, destinations(rules, settings))
    return [use.folder.path for use in uses if use.use == "watched"]


def example(kind: MediaKind, rule: Rule, presets: Sequence[Preset]) -> str | None:
    """How `kind`'s preset (with the rule's ticks) names a made-up film or episode; None when the
    preset is gone."""
    target = rule.target(kind)
    preset = next((one for one in presets if one.name == target.preset), None)
    if preset is None:
        return None
    options = preset.options.model_copy(update=target.extras)
    rendered = name_file(with_options(preset.format, options), _SAMPLES[kind], SAMPLE_EXTENSION)
    return "\\".join(rendered.parts)


def sort_note(rule: Rule, presets: Sequence[Preset], airgrabber_folders: Sequence[str]) -> str:
    if rule.airgrabber:
        folder = last_name(airgrabber_folders[0]) if airgrabber_folders else ""
    else:
        folder = last_name(rule.folder) if rule.folder else ""
    parts = [folder, example(rule.kinds()[0], rule, presets) or "…"]
    return t(SORT_NOTE, example="\\".join(part for part in parts if part))


def _folder(
    index: int, rules: Sequence[Rule], settings: ForgeSettings, folder: Path, files: Files | None
) -> PreviewFolder:
    heading = t(RIGHT_NOW, folder=last_name(str(folder)))
    if files is None:
        line = PreviewLine(text=t(UNREACHABLE), fits=False)
        return PreviewFolder(heading=heading, state="unreachable", lines=(line,))
    if not files:
        line = PreviewLine(text=t(NO_DOWNLOADS), fits=False)
        return PreviewFolder(heading=heading, state="empty", lines=(line,))
    groups = explain(index, rules, settings, folder, files)
    texts = check_lines(groups)  # the lines that fit come first, one per group
    fitting = sum(1 for group in groups if group.reason == "fits")
    lines = tuple(PreviewLine(text=text, fits=i < fitting) for i, text in enumerate(texts))
    return PreviewFolder(heading=heading, state="ok", lines=lines)


async def preview(
    index: int,
    rules: Sequence[Rule],
    settings: ForgeSettings,
    presets: Sequence[Preset],
    ignored: Ignored | None,
    *,
    read: Peek | None = None,
) -> RulePreview:
    rule = rules[index]
    airgrabber_folders = airgrabber_watched(rules, settings) if rule.airgrabber else []
    if rule.airgrabber:
        folders = [Path(folder) for folder in airgrabber_folders]
    else:
        folders = [Path(rule.folder)] if rule.folder.strip() else []

    async def look(folder: Path) -> Files | None:
        if read is not None:
            return await read(folder)
        if not folder.is_absolute():  # never the program's own folder
            return None
        return await peek(folder, ignored)

    found = await asyncio.gather(*(look(folder) for folder in folders))
    names = [preset.name for preset in presets]
    examples: dict[str, str] = {}
    gone: dict[str, str] = {}
    for kind in rule.kinds():
        key = "shows" if kind is MediaKind.EPISODE else "films"
        named = example(kind, rule, presets)
        if named is None:
            gone[key] = t(PRESET_GONE)
        else:
            examples[key] = t(NAMES_LIKE, example=named)
    said = t(PRESET_GONE)  # under its menu already
    notes = rule_notes(rules, settings, presets=names)[index]
    return RulePreview(
        folders=tuple(
            _folder(index, rules, settings, folder, files)
            for folder, files in zip(folders, found, strict=True)
        ),
        examples=PerKind(**examples),
        preset_gone=PerKind(**gone),
        name_placeholder=made_name(rule),
        name_hint=t(NAME_HINT, name=name_of(rule)),
        sort_note=sort_note(rule, presets, airgrabber_folders),
        notes=tuple(
            PreviewNote(level=note.level, text=note.text) for note in notes if note.text != said
        ),
    )
