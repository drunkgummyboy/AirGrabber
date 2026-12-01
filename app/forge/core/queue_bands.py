"""The queue's bands without the window: the rows the PC's queue page shows
(app/forge/core/queue_rows.py's `build_queue_rows`, the same call the window makes), for the
Server's `GET /v1/forge/rows?show=` (under `main.py --server` there is no queue page; the desktop
app draws these).

Each file is named as the PC names it: a file added by hand by its band's choice in the hand
queue (`HandQueue.naming`: its preset, extras and Custom rule, moved to its library folder or
not); a watched download by its rule's route (`route_for_item`; with the preset and options the
window last chose for it when there is one, `naming`, else its rule's; its kind's default preset
when the rule's preset is gone or no rule takes it). A done band's CC ▾ is `SubtitleRequests`'
(any of its files' state, one with a note first). A band held as already in the library says the
two copies' quality and size once read (`replace_facts`, read in the background; a change is
heard through `subscribe`, as CC's are).

`rows(show)` gives `QueueBands`: the rows (texts translated), the counts per filter and per kind,
each band's files, the files "Keep the one I have ▾" leaves alone, the TMDB id each "Is this …?"
names (for "Yes, forge it"), each file's `file_key` (Leave it alone's pairs) and the empty list's
words. Never a full path: names, folder names and TMDB picture paths only. Logs give counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from app.forge.core.auto import NamingChoice
from app.forge.core.hand_queue import CUSTOM_LABEL, HandNaming, default_preset, naming_of
from app.forge.core.library import library_folder
from app.forge.core.list_row import Row
from app.forge.core.owner_waits import file_key
from app.forge.core.queue import QueueItem
from app.forge.core.queue_rows import (
    Kind,
    Show,
    Waits,
    WatchedLook,
    build_queue_rows,
    empty_texts,
)
from app.forge.core.replace_facts import ReplaceFacts, replace_facts
from app.forge.core.rule_rows import name_of
from app.forge.core.rules import Route, in_watched_folder, route_for_item
from app.forge.core.subtitle_desk import CcLook
from app.forge.core.subtitle_requests import CcState, file_key_of
from app.forge.models.preset import Preset, PresetOptions
from app.forge.models.rules import Rule
from app.forge.models.settings import ForgeSettings
from app.i18n import t

log = logging.getLogger(__name__)

type Listener = Callable[[], None]


def waits_of(item: QueueItem, route: Route) -> Waits:
    """Why a watched download's ready band waits: its rule was changed since it took the file,
    its rule's preset is gone (it acts as Manual, whatever its mode), or it is Manual (the rule's
    mode, or taken as Manual once)."""
    if item.rule_changed:
        return "changed"
    if route.preset is None:
        return "no_preset"
    if item.manual or route.rule.mode == "manual":
        return "manual"
    return ""


def watched_look(
    item: QueueItem,
    fmt: str,
    rules: Sequence[Rule],
    settings: ForgeSettings,
    presets: Sequence[Preset],
) -> WatchedLook:
    """How a watched download's band shows (`build_queue_rows(naming=)`): where its rule sends
    it, named by `fmt` (its band's choice); no rule takes it: it says so (Forge holds it with that
    reason)."""
    route = route_for_item(item, rules, settings, presets)
    if route is None:
        why: Waits = "no_rule" if in_watched_folder(item.path, rules, settings) else "unwatched"
        return WatchedLook(fmt, item.watched, False, "", why)
    return WatchedLook(fmt, route.root, route.moves, name_of(route.rule), waits_of(item, route))


class QueueBands(BaseModel):
    """The queue's rows for one filter, as the PC's queue page shows them."""

    model_config = ConfigDict(frozen=True)

    rows: tuple[Row, ...]
    counts: dict[Show, int]  # files per filter (all / needs / ready), whichever is shown
    kinds: dict[Kind, int]  # files not renamed yet, per kind
    bands: dict[int, tuple[int, ...]]  # a band's row key → its files' queue ids
    keeps: dict[int, tuple[int, ...]]  # a band → its files already in the library
    guesses: dict[int, int]  # a band → the TMDB id its "Is this …?" names
    keys: dict[int, str]  # a file's queue id → its `file_key` (Leave it alone's pairs)
    empty_title: str  # the empty list's words ("" while it shows rows)
    empty_hint: str


class _Queue(Protocol):
    @property
    def items(self) -> list[QueueItem]: ...


class _Hand(Protocol):
    def naming(self, item: QueueItem, presets: Sequence[Preset]) -> HandNaming: ...


class _Presets(Protocol):
    async def list(self) -> list[Preset]: ...


class _Cc(Protocol):
    def look(self, key: object, *, gone: bool = False) -> CcState | None: ...


type ReadFacts = Callable[[QueueItem, Path], Awaitable[ReplaceFacts]]


class QueueBandsService:
    def __init__(
        self,
        *,
        queue: _Queue,
        hand: _Hand,
        presets: _Presets,
        rules: Callable[[], Sequence[Rule]],
        settings: Callable[[], ForgeSettings],
        cc: _Cc | None = None,
        chosen: Callable[[], Mapping[int, NamingChoice]] = dict,
        read_facts: ReadFacts = replace_facts,
        today: Callable[[], date] = date.today,
    ) -> None:
        """`chosen`: how the window last named watched downloads in the library (the services'
        `band_naming`); `read_facts`: the two copies' facts (replaceable in tests)."""
        self._queue = queue
        self._hand = hand
        self._presets = presets
        self._rules = rules
        self._settings = settings
        self._cc = cc
        self._chosen = chosen
        self._read_facts = read_facts
        self._today = today
        self._facts: dict[int, tuple[Path, ReplaceFacts | None]] = {}  # item → (its name, facts)
        self._tasks: set[asyncio.Task[None]] = set()
        self._listeners: list[Listener] = []

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call `listener` when a band's facts were read (the rows changed). Returns how to stop."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    async def rows(self, show: Show = "all") -> QueueBands:
        """The queue's rows for the filter `show` (all / needs / ready)."""
        presets = await self._presets.list()
        settings = self._settings()
        rules = list(self._rules())
        chosen = self._chosen()
        items = self._queue.items
        namings: dict[int, HandNaming] = {}

        def named(item: QueueItem) -> HandNaming:
            known = namings.get(item.id)
            if known is None:
                known = namings[item.id] = self._naming(item, presets, settings, rules, chosen)
            return known

        def naming(item: QueueItem) -> WatchedLook:
            return watched_look(item, named(item).rule, rules, settings, presets)

        def moving(item: QueueItem) -> tuple[bool, Path | None]:
            if not named(item).moves:
                return False, None
            return True, library_folder(item.media.kind, settings)

        built = build_queue_rows(
            items,
            lambda item: named(item).rule,
            naming=naming,
            moving=moving,
            show=show,
            today=self._today(),
            chip=lambda item: named(item).chip,
            cc=self._cc_look if self._cc is not None else None,
            facts=self._facts_for,
        )
        self._ask_facts(items, built.held)
        title, hint = ("", "") if built.rows else empty_texts(show, others=bool(items))
        shown = {key for ids in built.bands.values() for key in ids}
        return QueueBands(
            rows=tuple(built.rows),
            counts=dict(built.counts),
            kinds=dict(built.kinds),
            bands={band: tuple(ids) for band, ids in built.bands.items()},
            keeps={band: tuple(ids) for band, ids in built.keeps.items()},
            guesses=dict(built.guesses),
            keys={item.id: file_key(item.path) for item in items if item.id in shown},
            empty_title=title,
            empty_hint=hint,
        )

    def _naming(
        self,
        item: QueueItem,
        presets: Sequence[Preset],
        settings: ForgeSettings,
        rules: Sequence[Rule],
        chosen: Mapping[int, NamingChoice],
    ) -> HandNaming:
        if item.watched is None:
            return self._hand.naming(item, presets)
        picked = chosen.get(item.id)
        if picked is not None:  # the window's choice for it (a Custom rule keeps its preset)
            own = naming_of(picked.preset, picked.options)
            if own.rule == picked.rule:
                return own
            return HandNaming(picked.rule, own.moves, "✎ " + t(CUSTOM_LABEL))
        route = route_for_item(item, rules, settings, presets)
        if route is None or route.preset is None:
            preset = default_preset(item.media.kind, presets, settings)
            return naming_of(preset, preset.options if preset is not None else PresetOptions())
        return naming_of(route.preset, route.options)

    def _cc_look(self, group: Sequence[QueueItem]) -> CcLook | None:
        """A done band's CC ▾: one of its files' states (one with a note first)."""
        assert self._cc is not None
        looks = [self._cc.look(file_key_of(item.id)) for item in group]
        shown = [look for look in looks if look is not None]
        if not shown:
            return None
        look = next((look for look in shown if look.note), shown[0])
        return CcLook(greyed=look.greyed, tip=look.tip, note=look.note)

    def _facts_for(self, item: QueueItem) -> ReplaceFacts | None:
        known = self._facts.get(item.id)
        return known[1] if known is not None else None

    def _ask_facts(
        self, items: Sequence[QueueItem], held: Mapping[int, tuple[QueueItem, Path]]
    ) -> None:
        """Read the copies' facts of the bands in the library not read yet (or whose name in the
        library changed with their band's choice); the rows change once they are read."""
        if self._facts:
            present = {item.id for item in items}
            for gone in [item_id for item_id in self._facts if item_id not in present]:
                del self._facts[gone]
        for item, target in held.values():
            known = self._facts.get(item.id)
            if known is None or known[0] != target:
                self._facts[item.id] = (target, None)
                task = asyncio.create_task(self._read(item, target))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    async def _read(self, item: QueueItem, target: Path) -> None:
        try:
            facts = await self._read_facts(item, target)
        except Exception:
            log.exception("Reading the facts of a band in the library failed")
            return
        known = self._facts.get(item.id)
        if known is None or known[0] != target:
            return
        self._facts[item.id] = (target, facts)
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                log.exception("A queue bands listener failed")

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._listeners.clear()
