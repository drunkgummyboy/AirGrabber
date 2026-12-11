"""MediaForge's queue of files added by hand, without the window: what the app's queue page shows
and does through the Server's routes (under `main.py --server` there is no queue page).

The files added with `POST /v1/forge/add` (app/forge/core/adding.py), or by the window's + buttons
and drops before it closed. Each is named by its preset: the one the add or the app chose for it
(`QueueAdder.presets`), else its kind's default as the queue page picks it (`default_preset`:
the one last chosen for that kind, the one last chosen, the library's, the first that fits).
`files()` lists them with their new names (folder names only, never a full path), `set_preset`
chooses one for some, `forge` renames the ready ones as the queue page's Forge does (each file
with its preset's options; one with Move to library folder goes to its library folder, and waits
with its reason while that folder isn't chosen; `top`: the PC's "Use top results" for the unsure
ones first), `undo` puts done ones back as a done band's Undo,
`clear` takes finished ones (or all) off the list. A file MediaForge isn't sure of (it needs a
match) isn't renamed until one is chosen: `search` (its own candidates, or TMDB's for a typed
title) and `choose_match`, as the PC's match picker, which "Wrong film?" opens on any file not
renamed too (the other files of that title follow, as there; a watched download of it that was
held stays held). One run at a time with the renamer's (`run_lock`).

The preset card, as the PC's (app/forge/ui/queue_view.py): each file's choice is its preset, its
options for this item (`PresetOptions`, the extras) and a Custom rule (a one-off naming rule, not
saved); the files of one show or film are one band (`HandFile.band`). The chip (`set_preset`)
changes those files alone, with the preset's own options; a change on the card (`change_card`:
another preset, the extras, Custom) goes for every file not done of that kind, as the PC's bar
does (the owner's decision of 2026-11-11). `use_for_all` copies a band's choice to all films,
all shows or everything, where it fits; `save_to_preset` stores a band's rule and extras in its
preset, `save_as_preset` as a new one. The kind's last preset is remembered as on the PC.
`card_options` lists the card's buttons; `preview` says what Forge would do (names only), nothing
changes. A done file's CC ▾ is `HandFile.cc` (app/forge/core/subtitle_requests.py).

The Server's routes (managers only): `GET /v1/forge/queue`, `PUT /v1/forge/queue/preset`,
`PUT /v1/forge/queue/card`, `POST /v1/forge/queue/use-for-all`, `/save-to-preset`,
`/save-as-preset`, `GET /v1/forge/queue/preview`, `GET /v1/forge/queue/card-options?kind=`,
`POST /v1/forge/queue/forge`, `/undo`, `/clear`, `GET /v1/forge/queue/{id}/search?q=` and
`POST /v1/forge/queue/{id}/choose`.

Watched downloads aren't here: they go by their rules (app/forge/core/owner_waits.py). Logs give
counts only, never a path or a file's name.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Hashable, Mapping, Sequence
from pathlib import Path
from typing import Literal, NamedTuple, Protocol

from pydantic import BaseModel

from app.forge.core.card_options import OPTION_GROUPS, SUBTITLES_OPTION
from app.forge.core.executor import ProgressEvent, RunResult
from app.forge.core.formatter import name_file
from app.forge.core.library import library_folder, route_inputs
from app.forge.core.owner_waits import file_key
from app.forge.core.planner import PlanPart, build_mixed_plan
from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.core.subtitle_requests import CcState, file_key_of
from app.forge.core.undo import UndoResult
from app.forge.models.history import Operation, OpKind, RunSource
from app.forge.models.media import MediaKind, ResolvedMedia, TypeHint
from app.forge.models.plan import Plan, PlanInput
from app.forge.models.preset import (
    Preset,
    PresetOptions,
    has_quality,
    with_options,
    without_quality,
)
from app.forge.models.settings import ForgeSettings
from app.models.tmdb import TMDBTitle
from app.i18n import N_, t, tn

log = logging.getLogger(__name__)

type Clear = Literal["finished", "all"]
type Band = Literal["series", "movies"]
type ForAll = Literal["series", "movies", "all"]

RENAMED_ONE = N_("Renamed {n} file.")
RENAMED_MANY = N_("Renamed {n} files.")
SKIPPED_ONE = N_("{n} file had the right name already.")
SKIPPED_MANY = N_("{n} files had the right name already.")
FAILED_ONE = N_("{n} file couldn't be renamed. The log has the details.")
FAILED_MANY = N_("{n} files couldn't be renamed. The log has the details.")
NO_LIBRARY_ONE = N_("{n} file waits: choose its library folder first.")
NO_LIBRARY_MANY = N_("{n} files wait: choose their library folder first.")
NOTHING_READY = N_("Nothing is ready to rename.")
PUT_BACK_ONE = N_("Put back {n} file")  # the queue page's words
PUT_BACK_MANY = N_("Put back {n} files")
NOTHING_TO_UNDO = N_("Nothing to undo for these files.")
NO_SUCH_PRESET = N_("That preset isn't there any more. Choose another.")
DOESNT_FIT = N_("That preset doesn't name this kind of file.")
NOT_THERE = N_("Already sorted, or AirGrabber restarted.")
TMDB_AWAY = N_("TMDB can't be reached just now, so try again in a moment.")
NOT_ON_TMDB = N_("TMDB doesn't know that title, so search for it again.")
NO_SUCH_EXTRA = N_("AirGrabber doesn't know that extra, so update the app.")
NOT_IN_QUEUE = N_("Those files aren't in the queue any more.")
NO_PRESET = N_("Choose a preset first.")
NO_NAME = N_("Give the preset a name.")
SAVED_TO = N_("Saved to the preset {name}")  # the PC's words
SAVED_AS = N_("Saved the preset {name}")
NAME_TAKEN = N_("There is a preset called {name} already. Replace it?")
USED_FILM_ONE = N_("Used {preset} for {n} film")
USED_FILM_MANY = N_("Used {preset} for {n} films")
USED_SHOW_ONE = N_("Used {preset} for {n} show")
USED_SHOW_MANY = N_("Used {preset} for {n} shows")
USED_ITEM_ONE = N_("Used {preset} for {n} item")
USED_ITEM_MANY = N_("Used {preset} for {n} items")
CUSTOM_LABEL = N_("Custom")
PREVIEW_TITLE = N_("Preview (nothing has been changed):")
MAX_QUERY = 200  # characters of a typed title
MAX_RULE = 300  # characters of a Custom rule
MAX_NAME = 60  # characters of a new preset's name
MAX_RESULTS = 8  # what a search offers


def preset_fits(preset: Preset, kind: MediaKind) -> bool:
    """A preset that can name `kind`: made for it, or for both (Auto)."""
    if preset.type is TypeHint.AUTO:
        return True
    return preset.type is (TypeHint.TV if kind is MediaKind.EPISODE else TypeHint.MOVIE)


def default_preset(
    kind: MediaKind, presets: Sequence[Preset], settings: ForgeSettings
) -> Preset | None:
    """A new band's preset, as the queue page picks it: the one remembered for its kind, the one
    last chosen, the library's, or the first that fits (else the first)."""
    episodes = kind is MediaKind.EPISODE
    remembered = settings.last_show_preset if episodes else settings.last_film_preset
    library = settings.series_preset if episodes else settings.movies_preset
    for name in (remembered, settings.last_preset, library):
        for preset in presets:
            if name and preset.name == name and preset_fits(preset, kind):
                return preset
    return next((p for p in presets if preset_fits(p, kind)), presets[0] if presets else None)


class HandNaming(NamedTuple):
    """How one file is named now: its naming rule (with the extras), whether it moves to its
    library folder, and its band's chip as the PC shows it ("Movie (Folder) ▾", "✎ Custom")."""

    rule: str
    moves: bool
    chip: str


def naming_of(
    preset: Preset | None, options: PresetOptions, custom: str | None = None
) -> HandNaming:
    """A choice's `HandNaming` (the queue's bands, app/forge/core/queue_bands.py)."""
    choice = _Choice(preset, options, custom)
    chip = choice.label if custom is not None else f"{choice.label} ▾"
    return HandNaming(choice.rule, options.move_to_library, chip)


class HandFile(BaseModel, frozen=True):
    """One file added by hand, as the app's queue shows it."""

    id: int
    key: str  # `file_key` (the phone's `path_key`)
    file_name: str
    title: str  # "Heat (1995)"
    kind: MediaKind
    status: ItemStatus
    message: str  # why it waits or failed (translated), "" otherwise
    preset: str  # its preset's name ("" when there is none)
    chosen: bool  # its preset was chosen for it (by an add or the app), not its kind's default
    moves: bool  # Move to library folder: it goes to its library folder
    no_library: bool  # it would move, but that folder isn't chosen: it waits
    folders: tuple[str, ...]  # where its name puts it (folder names; [0] the library's own)
    new_name: str
    run_id: int | None  # done: the run that renamed it (History)
    band: str = ""  # the files of one show or film share it (one band, one choice)
    extras: PresetOptions = PresetOptions()  # its preset's options as they apply to it
    custom: str | None = None  # its Custom rule (None: its preset's)
    rule: str = ""  # what names it: the preset's format or the Custom rule, with the extras
    extras_changed: bool = False  # extras or rule differ from its preset's ("Save to preset")
    cc: CcState | None = None  # a done file's CC ▾ (None: none shows)
    wants_trailers: bool = False  # not done and its extras ask for a trailer (the tools' question)


class CardButton(BaseModel, frozen=True):
    """One option button of the preset card, as the PC's card shows it."""

    group: str  # "Extras" (translated)
    label: str  # "Poster"
    tip: str
    option: str  # the `PresetOptions` field it switches


class UsedForAll(BaseModel, frozen=True):
    count: int = 0  # the bands it was used for (the one chosen from included)
    message: str = ""  # translated


class PresetSaved(BaseModel, frozen=True):
    saved: bool
    exists: bool = False  # a preset of that name is there: ask, then again with `replace`
    message: str = ""  # translated


class PreviewOutcome(BaseModel, frozen=True):
    lines: tuple[str, ...] = ()  # translated; folder and file names only
    message: str = ""  # translated: the heading, or why there is nothing to show


class Candidate(BaseModel, frozen=True):
    """A TMDB title a file could be."""

    tmdb_id: int
    kind: MediaKind
    title: str
    year: int | None
    poster_path: str | None  # TMDB's (the route makes the picture's link)


class SearchOutcome(BaseModel, frozen=True):
    found: bool  # False: the file isn't waiting for a match any more (`message` says)
    candidates: tuple[Candidate, ...] = ()
    message: str = ""  # translated, when not found or TMDB couldn't be reached


class ChooseOutcome(BaseModel, frozen=True):
    chosen: bool
    message: str = ""  # translated, when not chosen


class ForgeOutcome(BaseModel, frozen=True):
    renamed: int = 0
    skipped: int = 0  # had the right name already
    failed: int = 0
    no_library: int = 0  # left: their library folder isn't chosen
    message: str = ""  # translated


class UndoneOutcome(BaseModel, frozen=True):
    put_back: int = 0
    message: str = ""  # translated


class _Queue(Protocol):
    @property
    def items(self) -> list[QueueItem]: ...

    def get(self, item_id: int) -> QueueItem | None: ...

    def plan_inputs(self, ids: Sequence[int] | None = None) -> list[PlanInput]: ...

    def mark_finished(
        self, item_id: int, new_path: Path | None, run_id: int | None = None
    ) -> None: ...

    def remove(self, item_id: int) -> None: ...

    def remove_many(self, item_ids: Sequence[int]) -> int: ...

    def forget_finished(self) -> int: ...


class _Presets(Protocol):
    async def list(self) -> list[Preset]: ...

    async def save(self, preset: Preset, *, old_name: str | None = None) -> None: ...


class _Cc(Protocol):
    def look(self, key: Hashable, *, gone: bool = False) -> CcState | None: ...


class _Executor(Protocol):
    async def run(
        self,
        plan: Plan,
        *,
        source: RunSource,
        preset_name: str | None,
        on_progress: Callable[[ProgressEvent], None],
        cancel: asyncio.Event,
        kinds: Sequence[MediaKind] | set[MediaKind] = (),
        media: Mapping[int, ResolvedMedia] | None = None,
    ) -> RunResult: ...


class _History(Protocol):
    async def operations(self, run_id: int) -> list[Operation]: ...


class _Undo(Protocol):
    async def undo_card(self, run_id: int, renames: Sequence[int]) -> UndoResult: ...


class _Trailers(Protocol):
    def tools_present(self) -> bool: ...


class _Tmdb(Protocol):
    async def search_movie(self, query: str, year: int | None) -> list[TMDBTitle]: ...

    async def search_tv(self, query: str, year: int | None) -> list[TMDBTitle]: ...

    async def details(self, kind: MediaKind, tmdb_id: int) -> TMDBTitle | None: ...


class _Matching(Protocol):
    async def choose_match(self, item_id: int, chosen: TMDBTitle | None) -> None: ...

    def hold(
        self, item_id: int, reason: str, *, match_problem: bool = False, in_library: bool = False
    ) -> None: ...


def _candidate(title: TMDBTitle, kind: MediaKind) -> Candidate:
    return Candidate(
        tmdb_id=title.id,
        kind=kind,
        title=title.title,
        year=title.year,
        poster_path=title.poster_path,
    )


_STATUS_OF: dict[str, ItemStatus] = {"working": ItemStatus.WORKING, "error": ItemStatus.ERROR}
_FINISHED = (ItemStatus.DONE, ItemStatus.SKIPPED)
# A file whose match the owner can choose (the PC's picker: "Wrong film?" on a ready band too).
_CHOOSABLE = (ItemStatus.READY, ItemStatus.NEEDS_CHOICE, ItemStatus.HELD, ItemStatus.ERROR)


def band_of(kind: MediaKind) -> Band:
    return "series" if kind is MediaKind.EPISODE else "movies"


def band_key(item: QueueItem) -> str:
    """The band a file belongs to: its show or film (as the PC's queue groups them)."""
    media = item.media
    return f"{band_of(media.kind)}|{media.title.casefold()}|{media.year or ''}"


class _Choice:
    """What names one file: its preset, its options and its Custom rule (None: the preset's)."""

    __slots__ = ("custom", "options", "preset")

    def __init__(
        self, preset: Preset | None, options: PresetOptions, custom: str | None = None
    ) -> None:
        self.preset = preset
        self.options = options
        self.custom = custom

    def fits(self, kind: MediaKind) -> bool:
        return self.custom is not None or (
            self.preset is not None and preset_fits(self.preset, kind)
        )

    @property
    def rule(self) -> str:
        own = self.custom if self.custom is not None else (
            self.preset.format if self.preset is not None else "{ny}"
        )
        return with_options(own, self.options)

    @property
    def changed(self) -> bool:
        if self.preset is None:
            return False
        return self.options != self.preset.options or self.rule != self.preset.rule

    @property
    def label(self) -> str:
        if self.custom is not None:
            return "✎ " + t(CUSTOM_LABEL)
        return self.preset.name if self.preset is not None else "…"

    @property
    def key(self) -> tuple[str, str, PresetOptions]:
        """Files with the same key are named alike (one part of a Forge's plan)."""
        return (self.label, self.rule, self.options)


class HandQueue:
    def __init__(
        self,
        *,
        queue: _Queue,
        presets: _Presets,
        settings: Callable[[], ForgeSettings],
        chosen: dict[int, str],
        executor: _Executor,
        history: _History,
        undo: _Undo,
        trailers: _Trailers,
        run_lock: asyncio.Lock,
        tmdb: _Tmdb,
        matching: _Matching,
        cc: _Cc | None = None,
        remember: Callable[[Band, str], Awaitable[None]] | None = None,
        subtitles_available: Callable[[], bool] = lambda: True,
    ) -> None:
        """`chosen`: the presets chosen per queue id (`QueueAdder.presets`, shared);
        `matching`: the queue's `choose_match` and `hold`; `cc`: CC ▾'s states
        (`SubtitleRequests`); `remember`: stores a kind's last preset (the PC's
        `last_show_preset` / `last_film_preset` and `last_preset`); `subtitles_available`: the
        card's Subtitles button shows."""
        self._queue = queue
        self._presets = presets
        self._settings = settings
        self._chosen = chosen
        self._executor = executor
        self._history = history
        self._undo = undo
        self._trailers = trailers
        self._run_lock = run_lock
        self._tmdb = tmdb
        self._matching = matching
        self._cc = cc
        self._remember_preset = remember
        self._subtitles_available = subtitles_available
        self._options: dict[int, PresetOptions] = {}  # a file's own options (not its preset's)
        self._custom: dict[int, str] = {}  # a file's Custom rule

    def _hand_added(self) -> list[QueueItem]:
        items = [item for item in self._queue.items if item.watched is None]
        present = {item.id for item in items}
        for kept in (self._chosen, self._options, self._custom):
            for gone in [item_id for item_id in kept if item_id not in present]:
                del kept[gone]
        return items

    def _preset(self, item: QueueItem, presets: Sequence[Preset]) -> Preset | None:
        name = self._chosen.get(item.id)
        if name is not None:
            found = next((p for p in presets if p.name == name), None)
            if found is not None:
                return found
        return default_preset(item.media.kind, presets, self._settings())

    def _choice(self, item: QueueItem, presets: Sequence[Preset]) -> _Choice:
        preset = self._preset(item, presets)
        own = self._options.get(item.id)
        options = own if own is not None else (preset.options if preset else PresetOptions())
        return _Choice(preset, options, self._custom.get(item.id))

    def _assign(self, items: Sequence[QueueItem], choice: _Choice) -> None:
        """`choice` names these files from now on (only what differs from its preset kept)."""
        for item in items:
            if choice.preset is not None:
                self._chosen[item.id] = choice.preset.name
            if choice.preset is not None and choice.options == choice.preset.options:
                self._options.pop(item.id, None)
            else:
                self._options[item.id] = choice.options
            if choice.custom is None:
                self._custom.pop(item.id, None)
            else:
                self._custom[item.id] = choice.custom

    def _entry(self, item: QueueItem, presets: Sequence[Preset]) -> HandFile:
        choice = self._choice(item, presets)
        preset = choice.preset
        settings = self._settings()
        moves = choice.options.move_to_library
        library = library_folder(item.media.kind, settings) if moves else None
        name = name_file(choice.rule, item.media, item.path.suffix)
        own = (library.name or str(library),) if library is not None else ()
        cc = self._cc.look(file_key_of(item.id)) if self._cc is not None else None
        return HandFile(
            id=item.id,
            key=file_key(item.path),
            file_name=item.path.name,
            title=item.media.ny,
            kind=item.media.kind,
            status=item.status,
            message=item.message,
            preset=preset.name if preset is not None else "",
            chosen=item.id in self._chosen or item.id in self._custom,
            moves=moves,
            no_library=moves and library is None,
            folders=(*own, *name.parts[:-1]),
            new_name=name.parts[-1],
            run_id=item.run_id,
            band=band_key(item),
            extras=choice.options,
            custom=choice.custom,
            rule=choice.rule,
            extras_changed=choice.changed,
            cc=cc if item.status is ItemStatus.DONE else None,
            wants_trailers=choice.options.trailer and item.status not in _FINISHED,
        )

    def naming(self, item: QueueItem, presets: Sequence[Preset]) -> HandNaming:
        """How a file added by hand is named now (its band's choice; `presets`: as listed)."""
        choice = self._choice(item, presets)
        return naming_of(choice.preset, choice.options, choice.custom)

    async def files(self) -> list[HandFile]:
        """The files added by hand, in the queue's order."""
        presets = await self._presets.list()
        return [self._entry(item, presets) for item in self._hand_added()]

    async def set_preset(self, ids: Sequence[int], preset: str) -> str | None:
        """A band's chip: `preset` names these files (not done) from now on, with its own
        options and no Custom rule; it is remembered as their kind's last. None when it was;
        else why not (translated)."""
        presets = await self._presets.list()
        found = next((p for p in presets if p.name == preset), None)
        if found is None:
            return t(NO_SUCH_PRESET)
        items = [item for item in self._hand_added() if item.id in set(ids)]
        if any(not preset_fits(found, item.media.kind) for item in items):
            return t(DOESNT_FIT)
        self._assign(
            [item for item in items if item.status not in _FINISHED],
            _Choice(found, found.options),
        )
        if items:
            await self._remember(band_of(items[0].media.kind), found.name)
        return None

    async def _remember(self, band: Band, name: str) -> None:
        if self._remember_preset is not None:
            await self._remember_preset(band, name)

    def _open(self, ids: Sequence[int]) -> list[QueueItem]:
        """These files added by hand that aren't done, in the queue's order."""
        wanted = set(ids)
        return [
            item
            for item in self._hand_added()
            if item.id in wanted and item.status not in _FINISHED
        ]

    def _spread(self, kind: MediaKind, choice: _Choice) -> None:
        """A change on the card goes for every file not done of its kind (the PC's
        `_spread_bar`), where it fits."""
        if not choice.fits(kind):
            return
        self._assign(
            [
                item
                for item in self._hand_added()
                if item.status not in _FINISHED and band_of(item.media.kind) == band_of(kind)
            ],
            choice,
        )

    def card_options(self, kind: MediaKind) -> tuple[CardButton, ...]:
        """The card's option buttons for a show's or a film's band, as the PC's card."""
        band = band_of(kind)
        buttons: list[CardButton] = []
        for group, specs in OPTION_GROUPS:
            for spec in specs:
                option = getattr(spec, band)
                if option is None:
                    continue
                if option == SUBTITLES_OPTION and not self._subtitles_available():
                    continue
                buttons.append(
                    CardButton(group=t(group), label=t(spec.name), tip=t(spec.tip), option=option)
                )
        return tuple(buttons)

    async def change_card(
        self,
        ids: Sequence[int],
        *,
        preset: str | None = None,
        options: PresetOptions | None = None,
        extras: Mapping[str, bool] | None = None,
        custom: str | None = None,
        custom_off: bool = False,
    ) -> str | None:
        """A change on the card for these files' band: another preset (with its options),
        other options (all of them, or `extras`: only those named, as the card's buttons), a
        Custom rule (or `custom_off`: back to the preset's). It goes for every file not done of
        that kind. None when it was made; else why not (translated)."""
        known = PresetOptions.model_fields
        if extras is not None and any(
            name not in known or not isinstance(on, bool) for name, on in extras.items()
        ):
            return t(NO_SUCH_EXTRA)
        items = self._open(ids)
        if not items:
            return t(NOT_IN_QUEUE)
        presets = await self._presets.list()
        kind = items[0].media.kind
        choice = self._choice(items[0], presets)
        if preset is not None:
            found = next((p for p in presets if p.name == preset), None)
            if found is None:
                return t(NO_SUCH_PRESET)
            if not preset_fits(found, kind):
                return t(DOESNT_FIT)
            choice = _Choice(found, found.options)
            await self._remember(band_of(kind), found.name)
        if extras:
            options = (options or choice.options).model_copy(update=dict(extras))
        if options is not None:
            quality_off = choice.options.quality_in_name and not options.quality_in_name
            if quality_off and has_quality(choice.rule):  # its code stays out of the name
                choice.custom = without_quality(choice.rule)
            choice.options = options
        if custom_off:
            choice.custom = None
        elif custom is not None:
            choice.custom = custom.strip()[:MAX_RULE] or None
        self._assign(items, choice)
        self._spread(kind, choice)
        log.info("The app changed the card (%d file(s) of its kind)", len(items))
        return None

    async def use_for_all(self, ids: Sequence[int], kinds: ForAll) -> UsedForAll:
        """"Use for all ▾": these files' choice for every band not done of these kinds
        (all films, all shows, or everything), each only where it fits."""
        items = self._open(ids)
        if not items:
            return UsedForAll(message=t(NOT_IN_QUEUE))
        presets = await self._presets.list()
        choice = self._choice(items[0], presets)
        wanted: tuple[Band, ...] = ("series", "movies") if kinds == "all" else (kinds,)
        targets = [
            item
            for item in self._hand_added()
            if item.status not in _FINISHED
            and band_of(item.media.kind) in wanted
            and choice.fits(item.media.kind)
        ]
        self._assign(targets, choice)
        count = len({band_key(item) for item in targets})
        if choice.preset is not None and choice.custom is None:
            for band in wanted:
                kind = MediaKind.EPISODE if band == "series" else MediaKind.MOVIE
                if choice.fits(kind):
                    await self._remember(band, choice.preset.name)
        name = choice.label
        if kinds == "all":
            line = tn(USED_ITEM_ONE, USED_ITEM_MANY, count, preset=name)
        elif kinds == "movies":
            line = tn(USED_FILM_ONE, USED_FILM_MANY, count, preset=name)
        else:
            line = tn(USED_SHOW_ONE, USED_SHOW_MANY, count, preset=name)
        log.info("The app used one naming for %d band(s)", count)
        return UsedForAll(count=count, message=line)

    async def save_to_preset(self, ids: Sequence[int]) -> PresetSaved:
        """"Save to preset": these files' rule and options into the preset they show; their
        band (and every file not done of their kind) takes it as it is now."""
        items = self._open(ids)
        if not items:
            return PresetSaved(saved=False, message=t(NOT_IN_QUEUE))
        choice = self._choice(items[0], await self._presets.list())
        preset = choice.preset
        if preset is None:
            return PresetSaved(saved=False, message=t(NO_PRESET))
        rule = choice.rule  # the option stays the option: its code doesn't go in the format too
        fmt = without_quality(rule) if choice.options.quality_in_name else rule
        saved = preset.model_copy(update={"format": fmt, "options": choice.options})
        await self._presets.save(saved)
        fresh = _Choice(saved, saved.options)
        self._assign(items, fresh)
        self._spread(items[0].media.kind, fresh)
        log.info("The app saved an item's changes to a preset")
        return PresetSaved(saved=True, message=t(SAVED_TO, name=preset.name))

    async def save_as_preset(
        self, ids: Sequence[int], name: str, *, replace: bool = False
    ) -> PresetSaved:
        """"Save as preset…": these files' rule and options as a new preset for their kind
        (a preset of that name is replaced only with `replace`)."""
        name = " ".join(name.split())[:MAX_NAME]
        if not name:
            return PresetSaved(saved=False, message=t(NO_NAME))
        items = self._open(ids)
        if not items:
            return PresetSaved(saved=False, message=t(NOT_IN_QUEUE))
        presets = await self._presets.list()
        if not replace and any(p.name == name for p in presets):
            return PresetSaved(saved=False, exists=True, message=t(NAME_TAKEN, name=name))
        kind = items[0].media.kind
        choice = self._choice(items[0], presets)
        hint = TypeHint.TV if kind is MediaKind.EPISODE else TypeHint.MOVIE
        preset = Preset(name=name, type=hint, format=choice.rule, options=choice.options)
        await self._presets.save(preset)
        fresh = _Choice(preset, preset.options)
        self._assign(items, fresh)
        self._spread(kind, fresh)
        await self._remember(band_of(kind), name)
        log.info("The app saved a new preset")
        return PresetSaved(saved=True, message=t(SAVED_AS, name=name))

    async def preview(self, ids: Sequence[int] | None = None) -> PreviewOutcome:
        """What Forge would do with these (None: all) files that are ready; nothing changes."""
        items = self._ready(ids)
        if not items:
            return PreviewOutcome(message=t(NOTHING_READY))
        parts, _groups, _left = await self._plan_parts(items)
        if not parts:
            return PreviewOutcome(message=t(NOTHING_READY))
        plan = await asyncio.to_thread(build_mixed_plan, parts)
        log.info("The app's preview of %d file(s); nothing changed", len(plan.files))
        return PreviewOutcome(lines=tuple(_described(plan)), message=t(PREVIEW_TITLE))

    def _needing_match(self, item_id: int, key: str) -> QueueItem | None:
        """The file added by hand whose match can be chosen (one that waits for it, or "Wrong
        film?" on one not renamed, as the PC's picker: not while it is looked up, renamed or
        done), when `key` still says it is this one."""
        item = self._queue.get(item_id)
        if item is None or item.watched is not None or item.status not in _CHOOSABLE:
            return None
        return item if file_key(item.path) == key else None

    async def search(self, item_id: int, key: str, query: str = "") -> SearchOutcome:
        """What the file could be: its own candidates (no `query`), else TMDB's for `query`."""
        item = self._needing_match(item_id, key)
        if item is None:
            return SearchOutcome(found=False, message=t(NOT_THERE))
        kind = item.parsed.kind
        query = query.strip()[:MAX_QUERY]
        if not query:
            known = item.resolution.candidates if item.resolution else ()
            return SearchOutcome(found=True, candidates=tuple(_candidate(c, kind) for c in known))
        from app.forge.clients.tmdb import TmdbError  # not at import time (httpx)

        try:
            if kind is MediaKind.EPISODE:
                found = await self._tmdb.search_tv(query, None)
            else:
                found = await self._tmdb.search_movie(query, None)
        except TmdbError as exc:
            log.warning("TMDB search from the app failed (%s)", type(exc).__name__)
            return SearchOutcome(found=True, message=t(TMDB_AWAY))
        return SearchOutcome(
            found=True, candidates=tuple(_candidate(c, kind) for c in found[:MAX_RESULTS])
        )

    async def choose_match(self, item_id: int, key: str, tmdb_id: int) -> ChooseOutcome:
        """The owner's choice of what the file is (one of its candidates or a searched one); the
        other files of that title follow, as on the PC. Nothing is renamed: `forge` does that."""
        from app.forge.clients.tmdb import TmdbError  # not at import time (httpx)
        from app.forge.core.matcher import match_key

        item = self._needing_match(item_id, key)
        if item is None:
            return ChooseOutcome(chosen=False, message=t(NOT_THERE))
        kind = item.parsed.kind
        known = item.resolution.candidates if item.resolution else ()
        title = next((c for c in known if c.id == tmdb_id), None)
        if title is None:  # it came from a search
            try:
                title = await self._tmdb.details(kind, tmdb_id)
            except TmdbError as exc:
                log.warning("TMDB lookup from the app failed (%s)", type(exc).__name__)
                return ChooseOutcome(chosen=False, message=t(TMDB_AWAY))
            if title is None:
                return ChooseOutcome(chosen=False, message=t(NOT_ON_TMDB))
        async with self._run_lock:  # never while a run marks files
            if self._needing_match(item_id, key) is None:
                return ChooseOutcome(chosen=False, message=t(NOT_THERE))
            show = match_key(item.parsed)
            held = [
                (other.id, other.message, other.match_problem, other.in_library)
                for other in self._queue.items
                if other.watched is not None
                and other.status is ItemStatus.HELD
                and match_key(other.parsed) == show
            ]
            await self._matching.choose_match(item_id, title)
            for other_id, reason, match_problem, in_library in held:  # they keep their reason
                self._matching.hold(
                    other_id, reason, match_problem=match_problem, in_library=in_library
                )
        log.info("The app chose a match (%d held download(s) kept as they were)", len(held))
        return ChooseOutcome(chosen=True)

    async def forge(self, ids: Sequence[int] | None = None, *, top: bool = False) -> ForgeOutcome:
        """Rename these (None: all) files added by hand that are ready; `top`: the ones TMDB
        wasn't sure of too, with its top result."""
        async with self._run_lock:
            if top:
                self._use_top_results(ids)
            return await self._forge(ids)

    def _use_top_results(self, ids: Sequence[int] | None) -> None:
        """The PC's "Use top results" (queue_view's `_settle_uncertain`): the files that wait for
        a match are ready as TMDB's top result names them; nothing is remembered."""
        wanted = None if ids is None else set(ids)
        taken = 0
        for item in self._hand_added():
            if item.status is ItemStatus.NEEDS_CHOICE and (wanted is None or item.id in wanted):
                item.status, item.message = ItemStatus.READY, ""
                taken += 1
        if taken:
            log.info("The app took TMDB's top result for %d file(s)", taken)

    def _ready(self, ids: Sequence[int] | None) -> list[QueueItem]:
        wanted = None if ids is None else set(ids)
        return [
            item
            for item in self._hand_added()
            if item.status is ItemStatus.READY and (wanted is None or item.id in wanted)
        ]

    async def _plan_parts(
        self, items: Sequence[QueueItem]
    ) -> tuple[list[PlanPart], list[str], int]:
        """The plan's parts (files named alike together, each with its own options), the
        choices' names, and how many wait for their library folder."""
        presets = await self._presets.list()
        settings = self._settings()
        inputs = {i.item_id: i for i in self._queue.plan_inputs([item.id for item in items])}
        groups: dict[tuple[str, str, PresetOptions], tuple[_Choice, list[PlanInput]]] = {}
        for item in items:
            choice = self._choice(item, presets)
            if (choice.preset is not None or choice.custom is not None) and item.id in inputs:
                groups.setdefault(choice.key, (choice, []))[1].append(inputs[item.id])
        trailers = self._trailers.tools_present()
        parts: list[PlanPart] = []
        left = 0
        for choice, group in groups.values():
            mine, waiting = route_inputs(group, choice.options, settings)
            left += len(waiting)
            options = choice.options
            if not trailers and options.trailer:  # never tried without the tools
                options = options.model_copy(update={"trailer": False})
            if mine:
                parts.append((mine, choice.rule, options))
        names = list(dict.fromkeys(choice.label for choice, _group in groups.values()))
        return parts, names, left

    async def _forge(self, ids: Sequence[int] | None) -> ForgeOutcome:
        items = self._ready(ids)
        if not items:
            return ForgeOutcome(message=t(NOTHING_READY))
        settings = self._settings()
        parts, names, left = await self._plan_parts(items)
        if not parts:
            return ForgeOutcome(no_library=left, message=_forged(RunResult(), left))
        plan = await asyncio.to_thread(build_mixed_plan, parts)
        targets = {f.item_id: f.target for f in plan.files}
        queue = self._queue

        def progress(event: ProgressEvent) -> None:
            if event.item_id is None or event.copying:
                return
            if event.status == "done":
                queue.mark_finished(event.item_id, targets.get(event.item_id))
            elif event.status == "skipped":
                queue.mark_finished(event.item_id, None)
            elif (item := queue.get(event.item_id)) is not None:
                item.status, item.message = _STATUS_OF[event.status], event.message

        planned = [item for item in items if item.id in targets]
        result = await self._executor.run(
            plan,
            source=RunSource.APP,
            preset_name=" + ".join(names) or None,
            on_progress=progress,
            cancel=asyncio.Event(),
            kinds={item.media.kind for item in planned},
            media={item.id: item.media for item in planned},
        )
        for item in planned:  # a done file's Undo needs the run
            if item.status is ItemStatus.DONE and item.run_id is None:
                item.run_id = result.run_id
            elif item.status is ItemStatus.WORKING:
                item.status, item.message = ItemStatus.READY, ""
        if settings.remove_after_forge:
            queue.forget_finished()
        log.info(
            "The app renamed %d file(s), %d already right, %d failed, %d waiting for a folder",
            result.renamed,
            result.skipped,
            result.failed,
            left,
        )
        return ForgeOutcome(
            renamed=result.renamed,
            skipped=result.skipped,
            failed=result.failed,
            no_library=left,
            message=_forged(result, left),
        )

    async def undo(self, ids: Sequence[int]) -> UndoneOutcome:
        """A done band's Undo: these files put back with what their run made for them alone
        (`UndoService.undo_card`); they leave the queue."""
        wanted = set(ids)
        items = [
            item
            for item in self._hand_added()
            if item.id in wanted and item.run_id is not None
        ]
        by_run: dict[int, list[int]] = {}
        async with self._run_lock:
            for item in items:
                for op in await self._history.operations(item.run_id or 0):
                    if op.kind is OpKind.RENAME and op.dst == str(item.path) and op.undoable:
                        by_run.setdefault(op.run_id, []).append(op.id)
            if not by_run:
                return UndoneOutcome(message=t(NOTHING_TO_UNDO))
            files = 0
            for run_id, renames in by_run.items():
                result = await self._undo.undo_card(run_id, renames)
                files += len(set(renames).intersection(result.undone_ids))
        for item in items:
            self._queue.remove(item.id)
        log.info("The app put back %d file(s)", files)
        return UndoneOutcome(put_back=files, message=tn(PUT_BACK_ONE, PUT_BACK_MANY, files))

    def clear(self, what: Clear = "finished") -> int:
        """Take the finished files added by hand off the list (or all of them, `all`, except
        one being renamed). How many went."""
        finished = (ItemStatus.DONE, ItemStatus.SKIPPED)
        gone = [
            item.id
            for item in self._hand_added()
            if item.status in finished or (what == "all" and item.status is not ItemStatus.WORKING)
        ]
        for item_id in gone:
            self._chosen.pop(item_id, None)
        return self._queue.remove_many(gone)

    def remove(self, ids: Sequence[int]) -> int:
        """Take these files added by hand off the list, whatever their state, except one being
        renamed (the confirm window's Cancel, from the desktop app). How many went."""
        wanted = set(ids)
        gone = [
            item.id
            for item in self._hand_added()
            if item.id in wanted and item.status is not ItemStatus.WORKING
        ]
        for item_id in gone:
            self._chosen.pop(item_id, None)
        return self._queue.remove_many(gone)


def _short(path: Path) -> str:
    """A target as the app shows it: its last folders and its name, never the whole path."""
    return "/".join(path.parts[-3:])


def _described(plan: Plan) -> list[str]:
    """The PC's Preview lines (planner's `describe`), with names instead of full paths."""
    lines = [t("Clean junk in: {folder}", folder=root.name) for root in plan.clean_roots]
    for f in plan.files:
        if f.skip_reason:
            lines.append(t("Skip: {name} ({reason})", name=f.source.name, reason=t(f.skip_reason)))
        else:
            lines.append(t("Rename: {name} → {target}", name=f.source.name, target=_short(f.target)))
    lines += [
        t("Background: {target}", target=_short(p.target))
        if p.kind == "backdrop"
        else t("Poster: {target}", target=_short(p.target))
        for p in plan.posters
    ]
    lines += [t("NFO: {target}", target=_short(n.target)) for n in plan.nfos]
    lines += [
        t("Trailer: {target}", target=_short(Path(f"{tr.target_stem}.mp4"))) for tr in plan.trailers
    ]
    lines += [t("Subtitles for: {name}", name=s.video.name) for s in plan.subtitles]
    if plan.prune_dirs:
        count = len(plan.prune_dirs)
        lines.append(
            tn(
                "Remove empty folders: checks {n} folder",
                "Remove empty folders: checks {n} folders",
                count,
            )
        )
    return lines


def _forged(result: RunResult, left: int) -> str:
    parts = []
    if result.renamed:
        parts.append(tn(RENAMED_ONE, RENAMED_MANY, result.renamed))
    if result.skipped:
        parts.append(tn(SKIPPED_ONE, SKIPPED_MANY, result.skipped))
    if result.failed:
        parts.append(tn(FAILED_ONE, FAILED_MANY, result.failed))
    if left:
        parts.append(tn(NO_LIBRARY_ONE, NO_LIBRARY_MANY, left))
    return " ".join(parts) or t(NOTHING_READY)
