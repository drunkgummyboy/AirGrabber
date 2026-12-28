"""MediaForge's "Move to …" (owner 2026-12-28; docs/companion/2026-12-28-move-to-contract.md): a
film, show, season or episode goes from the downloaded folder to a place of the owner's in one
step, named and given its extras as the rule of that destination does it today.

The caller (AirGrabber, app/services) finds the files and says what each is: a `MoveItem` is a
video file, its kind and TMDB id (never searched by name), the season / episode(s) of an
episode and the library folder it was found in. `MoveTo.look` says what would happen to each
(`Verdict`), `MoveTo.move` does it as one journaled run of the app (`RunSource.APP`: History
shows it, Undo puts everything back, subtitles too), through the same executor as every rename:
the rename (a copy, check and removal between drives), the subtitles along, the names, the move
records Plex scans by, and "Use this one instead" for a taken title (the old copy to Duplicates,
beside its own library folder, in the same run). Nothing is ever deleted; a failure or a cancel
leaves each file whole in one of the two places.

Taken (`taken`): "ask" moves nothing at all while anything is there already (the caller asks
the person first), "skip" leaves those and moves the rest, "replace" sends each old copy to
Duplicates. A taken title is the name it would get (any kind of video), or another file of it
below the place's folder (`upgrade.ElsewhereLike`, as for an upgrade). Two versions of one film
in one request: the better picture goes, the others stay (`Verdict.DUPLICATE`).

All disk work is in worker threads under a time limit: a share asleep never holds the loop
(`PlaceNotAnswering`, nothing touched). Logs give counts and kinds only, never a name or path.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from app.forge.core import fsops, upgrade
from app.forge.core.auto import AutoRenamer, LibraryRun, move_runs
from app.forge.core.executor import ProgressEvent
from app.forge.core.formatter import name_file
from app.forge.core.library import inside, library_folder
from app.forge.core.matcher import Resolution
from app.forge.core.parser import parse_filename
from app.forge.core.queue import ItemStatus, QueueItem
from app.forge.core.rules import Route, destinations
from app.forge.core.upgrade import OldCopy
from app.forge.models.history import RunSource
from app.forge.models.media import MediaKind, ParsedMedia, ResolvedMedia, TypeHint
from app.forge.models.plan import Plan
from app.forge.models.preset import DEFAULT_PRESETS, Preset, with_options
from app.forge.models.rules import Rule

log = logging.getLogger(__name__)

type Taken = Literal["ask", "skip", "replace"]


class MoveBusy(Exception):
    """Another MediaForge run holds the run lock: nothing is waited for (the caller says "busy")."""


class PlaceNotAnswering(Exception):
    """A folder of the move (the place, a share asleep) didn't answer in time: nothing was touched."""


class Verdict(StrEnum):
    GO = "go"
    THERE_ALREADY = "there_already"  # the title is in the place already (taken)
    SAME_PLACE = "same_place"  # the file is inside the chosen folder already
    MISSING = "missing"  # the file is gone
    NO_FOLDER = "no_folder"  # no folder for its kind, or it isn't a folder
    DUPLICATE = "duplicate"  # another file of this request takes its name and is the better one
    OTHER = "other"  # it can't be named: see `ItemLook.why`


class MoveItem(NamedTuple):
    """One video file of a title the person moves. A client never names a path: the caller does."""

    path: Path
    kind: MediaKind
    tmdb_id: int
    season: int | None = None  # an episode needs its season and episode
    episode: int | None = None
    episode_end: int | None = None  # the last episode of a multi-episode file
    # The library folder the file was found in (`…\Downloaded and To See\series`): the folders it
    # leaves empty are removed down to, never including, it. None: none are.
    root: Path | None = None


class MoveRequest(NamedTuple):
    items: tuple[MoveItem, ...]
    shows_folder: Path | None  # the chosen place's two folders
    films_folder: Path | None
    taken: Taken = "ask"


class ItemLook(NamedTuple):
    item: MoveItem
    verdict: Verdict
    name: str | None = None  # the file name it will get ("Dune (2021).mkv"), no folder
    have: str | None = None  # THERE_ALREADY: the old copy's quality as words ("1080p", "4K") …
    new: str | None = None  # … and the new file's; None: not known (names and the lookup only)
    identical: bool = False  # THERE_ALREADY, the same size: the same file is there already
    why: str | None = None  # OTHER: "no_tmdb" | "no_episode" | "held"


class MoveLook(NamedTuple):
    items: tuple[ItemLook, ...]

    def count(self, verdict: Verdict) -> int:
        return sum(1 for entry in self.items if entry.verdict is verdict)


class MoveProgress(NamedTuple):
    done: int
    total: int
    fraction: float  # 0..1; a copy between drives counts partly


class Failed(NamedTuple):
    item: MoveItem
    reason: str  # one translated sentence, never a path


class MoveResult(NamedTuple):
    moved: int = 0
    replaced: int = 0  # old copies sent to Duplicates (taken="replace")
    skipped: tuple[ItemLook, ...] = ()  # left alone, with why (a verdict other than GO)
    asked: tuple[ItemLook, ...] = ()  # taken="ask" and these are there already: nothing moved
    failed: tuple[Failed, ...] = ()
    cancelled: bool = False
    run_id: int | None = None  # History's run (Undo); None when nothing moved


class ResolverLike(Protocol):
    async def resolve_id(self, parsed: ParsedMedia, tmdb_id: int) -> ResolvedMedia | None: ...


def quality_label(height: int | None) -> str | None:
    """A picture height as words: "4K" for 2160, else "1080p"; None when it isn't known."""
    if height is None:
        return None
    return "4K" if height >= 2160 else f"{height}p"


def _key(path: Path) -> str:
    return os.path.normcase(str(path))


class _Entry:
    """What is known of one item while a request is looked at."""

    __slots__ = (
        "index", "item", "verdict", "why", "parsed", "media", "route", "wanted", "size", "queue_item",
        "look",
    )

    def __init__(self, index: int, item: MoveItem) -> None:
        self.index = index
        self.item = item
        self.verdict: Verdict | None = None
        self.why: str | None = None
        self.parsed: ParsedMedia | None = None
        self.media: ResolvedMedia | None = None
        self.route: Route | None = None
        self.wanted: Path | None = None  # the full path the name would give
        self.size: int | None = None
        self.queue_item: QueueItem | None = None
        self.look: ItemLook | None = None

    @property
    def queue_id(self) -> int:
        return self.index + 1


class _Prepared(NamedTuple):
    request: MoveRequest
    entries: list[_Entry]
    routes: dict[int, Route | None]
    roots: list[Path]
    elsewhere: dict[int, tuple[OldCopy, ...]]
    target_sizes: dict[int, int]  # per queue id: the size of the file under the wanted name


class MoveTo:
    """`ForgeServices.move_to`: looks at and does a request to move titles to a place."""

    STEP_TIMEOUT_S = 8.0  # one batch of disk work may take this long (a share asleep: PlaceNotAnswering)
    BATCH = 25  # files read per step

    def __init__(
        self,
        auto: AutoRenamer,
        resolver: ResolverLike,
        *,
        aside_place: Callable[[], Path | None] = lambda: None,
    ) -> None:
        self.auto = auto
        self._resolver = resolver
        self._aside_place = aside_place  # where old copies of a share or drive root go (replace)

    # --- the two calls -------------------------------------------------------------------------

    async def look(self, request: MoveRequest) -> MoveLook:
        """What `move` would do with each item, changing nothing."""
        prepared = await self._prepare(request)
        runs = await self._runs(prepared, replace=False)
        looks = self._looks(prepared, runs)
        counts = Counter(entry.verdict.value for entry in looks)
        log.info("Move to: looked at %d file(s) (%s)", len(looks), _counts(counts))
        return MoveLook(tuple(looks))

    async def move(
        self,
        request: MoveRequest,
        on_progress: Callable[[MoveProgress], None] | None = None,
        cancel: asyncio.Event | None = None,
    ) -> MoveResult:
        """Move what can go, as one journaled run. Raises `MoveBusy` (another run is going) and
        `PlaceNotAnswering` (nothing touched)."""
        lock = self.auto.parts.run_lock
        if lock.locked():
            raise MoveBusy
        await lock.acquire()  # unlocked: no wait, no other task between the check and this
        try:
            return await self._move_locked(request, on_progress, cancel or asyncio.Event())
        finally:
            lock.release()

    # --- looking -------------------------------------------------------------------------------

    async def _step[T](self, work: Callable[..., T], *args: Any) -> T:
        """`work(*args)` in a worker thread under the time limit."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(work, *args), self.STEP_TIMEOUT_S)
        except TimeoutError:
            log.warning("Move to: a folder didn't answer in time")
            raise PlaceNotAnswering from None

    async def _prepare(self, request: MoveRequest) -> _Prepared:
        parts = self.auto.parts
        settings = parts.settings.current
        entries = [_Entry(i, item) for i, item in enumerate(request.items)]

        # The place's folders: one that isn't there is NO_FOLDER (nothing is created above it).
        folders: dict[MediaKind, Path | None] = {
            MediaKind.EPISODE: request.shows_folder,
            MediaKind.MOVIE: request.films_folder,
        }
        usable: dict[MediaKind, bool] = {}
        for kind, folder in folders.items():
            if folder is None or not any(e.item.kind is kind for e in entries):
                usable[kind] = False
                continue
            usable[kind] = await self._step(fsops.is_dir, folder)
        for entry in entries:
            if not usable[entry.item.kind]:
                entry.verdict = Verdict.NO_FOLDER

        # The files: gone, or already inside the place.
        todo = [e for e in entries if e.verdict is None]
        for start in range(0, len(todo), self.BATCH):
            chunk = todo[start : start + self.BATCH]
            sizes = await self._step(_sizes, [e.item.path for e in chunk])
            for entry, size in zip(chunk, sizes, strict=True):
                entry.size = size
                folder = folders[entry.item.kind]
                if size is None:
                    entry.verdict = Verdict.MISSING
                elif folder is not None and inside(entry.item.path, folder):
                    entry.verdict = Verdict.SAME_PLACE

        # What each file is: TMDB's title by its id, named as the destination's rule names it.
        presets = await parts.presets.list()
        rules = self.auto.current_rules()
        for entry in [e for e in entries if e.verdict is None]:
            await self._name(entry, folders, presets, rules, settings)

        # Two files of one request taking one name: the better picture goes.
        self._pick_twins(entries)

        # What is under the wanted names already, and what the lookup knows of other copies.
        going = [e for e in entries if e.verdict is None]
        target_sizes: dict[int, int] = {}
        for start in range(0, len(going), self.BATCH):
            chunk = going[start : start + self.BATCH]
            found = await self._step(_sizes, [e.wanted for e in chunk])
            for entry, size in zip(chunk, found, strict=True):
                if size is not None:
                    target_sizes[entry.queue_id] = size
        elsewhere = await self._old_copies(entries, going, folders)

        routes: dict[int, Route | None] = {}
        for entry in going:
            assert entry.parsed is not None and entry.media is not None
            item = entry.item
            watched = (
                item.root
                if item.root is not None and inside(item.path, item.root)
                else item.path.parent
            )
            entry.queue_item = QueueItem(
                id=entry.queue_id,
                path=item.path,
                dropped_folder=None,
                parsed=entry.parsed,
                resolution=Resolution(media=entry.media),
                status=ItemStatus.READY,
                watched=watched,
            )
            routes[entry.queue_id] = entry.route
        roots = {_key(r): r for r in destinations(rules, settings)}
        for folder in folders.values():
            if folder is not None:
                roots.setdefault(_key(folder), folder)
        return _Prepared(request, entries, routes, list(roots.values()), elsewhere, target_sizes)

    async def _name(
        self,
        entry: _Entry,
        folders: Mapping[MediaKind, Path | None],
        presets: Sequence[Preset],
        rules: Sequence[Rule],
        settings: Any,
    ) -> None:
        item = entry.item
        folder = folders[item.kind]
        assert folder is not None
        if item.kind is MediaKind.EPISODE and (item.season is None or item.episode is None):
            entry.verdict, entry.why = Verdict.OTHER, "no_episode"
            return
        hint = TypeHint.TV if item.kind is MediaKind.EPISODE else TypeHint.MOVIE
        parsed = await asyncio.to_thread(parse_filename, item.path.name, hint)
        if item.kind is MediaKind.EPISODE:
            end = item.episode_end if item.episode_end not in (None, item.episode) else None
            parsed = parsed.model_copy(
                update={"season": item.season, "episode": item.episode, "episode_end": end}
            )
        media = await self._resolver.resolve_id(parsed, item.tmdb_id)
        if media is None:
            entry.verdict, entry.why = Verdict.OTHER, "no_tmdb"
            return
        route = _route_for(item.kind, folder, presets, rules, settings)
        assert route.preset is not None
        rule = with_options(route.preset.format, route.options)
        entry.parsed, entry.media, entry.route = parsed, media, route
        entry.wanted = folder.joinpath(*name_file(rule, media, item.path.suffix).parts)

    @staticmethod
    def _pick_twins(entries: Sequence[_Entry]) -> None:
        groups: dict[str, list[_Entry]] = {}
        for entry in entries:
            if entry.verdict is None and entry.wanted is not None:
                groups.setdefault(_key(entry.wanted.with_suffix("")), []).append(entry)
        for group in groups.values():
            if len(group) < 2:
                continue
            best = max(
                reversed(group),  # the first of equals wins
                key=lambda e: (
                    upgrade.new_height_of(e.parsed.quality if e.parsed else None, e.item.path.name)
                    or 0,
                    e.size or 0,
                ),
            )
            for entry in group:
                if entry is not best:
                    entry.verdict = Verdict.DUPLICATE

    async def _old_copies(
        self,
        entries: Sequence[_Entry],
        going: Sequence[_Entry],
        folders: Mapping[MediaKind, Path | None],
    ) -> dict[int, tuple[OldCopy, ...]]:
        """Per item, the other files of its title below the place's folder that AirGrabber knows
        (never a file of this request, nor in a folder they were found in). Nothing known when the
        lookup fails or is slow; the rest of the request isn't asked then."""
        lookup = self.auto.parts.elsewhere
        found: dict[int, tuple[OldCopy, ...]] = {}
        if lookup is None:
            return found
        mine = {_key(e.item.path) for e in entries}
        sources = [e.item.root for e in entries if e.item.root is not None]
        for entry in going:
            item, folder = entry.item, folders[entry.item.kind]
            if folder is None:
                continue
            episodes: tuple[int, ...] = ()
            if item.kind is MediaKind.EPISODE:
                assert item.episode is not None
                episodes = tuple(range(item.episode, (item.episode_end or item.episode) + 1))
            try:
                answer = await asyncio.wait_for(
                    lookup.copies(item.path, item.kind, item.tmdb_id, item.season, episodes),
                    upgrade.LOOKUP_TIMEOUT_S,
                )
            except Exception as exc:  # noqa: BLE001 - nothing known: the move goes on as before
                log.warning("Move to: looking for old copies failed (%s)", type(exc).__name__)
                break
            if answer is None or not answer.files:
                continue
            candidates = [
                c
                for c in answer.files
                if inside(c.path, folder)
                and _key(c.path) not in mine
                and not any(inside(c.path, root) for root in sources)
            ]
            copies = await asyncio.to_thread(
                upgrade.usable, candidates, download=item.path, watched=(), exists=fsops.exists
            )
            if copies:
                found[entry.queue_id] = copies
        return found

    async def _runs(self, prepared: _Prepared, *, replace: bool) -> list[LibraryRun]:
        items = [e.queue_item for e in prepared.entries if e.queue_item is not None]
        if not items:
            return []
        settings = self.auto.parts.settings.current
        place = self._aside_place() if replace else None
        return await asyncio.to_thread(
            move_runs,
            items,
            prepared.routes,
            fsops.exists,
            roots=prepared.roots,
            replace=replace,
            clean_downloads=settings.clean_downloads,
            place=place,
            elsewhere=prepared.elsewhere,
        )

    def _looks(self, prepared: _Prepared, runs: Sequence[LibraryRun]) -> list[ItemLook]:
        """Every item's verdict, in request order, from the runs' plans and holds."""
        targets: dict[int, Path] = {}
        there: set[int] = set()
        old: dict[int, tuple[OldCopy, ...]] = {}
        held: dict[int, str] = {}
        for run in runs:
            for planned in run.plan.files:
                if not planned.skip_reason:
                    targets[planned.item_id] = planned.target
            there |= run.in_library
            old.update(run.old)
            held.update(run.held)
        looks: list[ItemLook] = []
        for entry in prepared.entries:
            qid = entry.queue_id
            if entry.verdict is not None:
                look = ItemLook(entry.item, entry.verdict, why=entry.why)
            elif qid in there:
                look = self._there(prepared, entry, old.get(qid, ()))
            elif qid in held:
                look = ItemLook(entry.item, Verdict.OTHER, why="held")
            elif qid in targets:
                look = ItemLook(entry.item, Verdict.GO, name=targets[qid].name)
            else:
                look = ItemLook(entry.item, Verdict.OTHER, why="held")
            entry.look = look
            looks.append(look)
        return looks

    def _there(self, prepared: _Prepared, entry: _Entry, old: Sequence[OldCopy]) -> ItemLook:
        assert entry.parsed is not None and entry.wanted is not None
        have = next((h for c in old if (h := upgrade.old_height_of(c))), None)
        new = upgrade.new_height_of(entry.parsed.quality, entry.item.path.name)
        size = prepared.target_sizes.get(entry.queue_id)
        return ItemLook(
            entry.item,
            Verdict.THERE_ALREADY,
            name=entry.wanted.name,
            have=quality_label(have),
            new=quality_label(new),
            identical=size is not None and size == entry.size,
        )

    # --- moving --------------------------------------------------------------------------------

    async def _move_locked(
        self,
        request: MoveRequest,
        on_progress: Callable[[MoveProgress], None] | None,
        cancel: asyncio.Event,
    ) -> MoveResult:
        parts = self.auto.parts
        prepared = await self._prepare(request)
        replace = request.taken == "replace"
        runs = await self._runs(prepared, replace=replace)
        looks = self._looks(prepared, runs)
        counts = Counter(entry.verdict.value for entry in looks)
        taken = tuple(e for e in looks if e.verdict is Verdict.THERE_ALREADY)
        if request.taken == "ask" and taken:
            log.info("Move to: nothing moved, %d already there (%s)", len(taken), _counts(counts))
            return MoveResult(
                skipped=tuple(e for e in looks if e.verdict is not Verdict.THERE_ALREADY), asked=taken
            )
        plan, preset_name = _one_plan(runs, prepared)
        skipped = tuple(e for e in looks if e.verdict is not Verdict.GO)
        if not plan.files:
            log.info("Move to: nothing to move (%s)", _counts(counts))
            return MoveResult(skipped=skipped)

        by_queue_id = {e.queue_id: e for e in prepared.entries}
        failed: list[Failed] = []
        total = len(plan.files)
        done = 0
        reached = 0.0

        def tell(event: ProgressEvent) -> None:
            nonlocal done, reached
            if event.item_id is None:
                return
            if event.status in ("done", "skipped", "error"):
                done += 1
            if event.status == "error" and event.item_id in by_queue_id:
                failed.append(Failed(by_queue_id[event.item_id].item, event.message))
            fraction = event.fraction if event.copying else done / total
            reached = max(reached, min(fraction, 1.0))
            if on_progress is not None:
                on_progress(MoveProgress(done, total, 1.0 if done >= total else reached))

        result = await parts.executor.run(
            plan,
            source=RunSource.APP,
            preset_name=preset_name,
            on_progress=tell,
            cancel=cancel,
            kinds={e.item.kind for e in prepared.entries if e.queue_item is not None},
            media={
                e.queue_id: e.media
                for e in prepared.entries
                if e.media is not None and e.queue_item is not None
            },
        )
        log.info(
            "Move to: %d moved, %d replaced, %d skipped, %d failed%s",
            result.renamed,
            result.replaced,
            len(skipped),
            len(failed),
            ", cancelled" if result.cancelled else "",
        )
        return MoveResult(
            moved=result.renamed,
            replaced=result.replaced,
            skipped=skipped,
            failed=tuple(failed),
            cancelled=result.cancelled,
            run_id=result.run_id,
        )


def _counts(counts: Counter[str]) -> str:
    return ", ".join(f"{word} {n}" for word, n in sorted(counts.items())) or "-"


def _sizes(paths: Sequence[Path | None]) -> list[int | None]:
    """The sizes of the files (None for one that isn't there): a thread's work."""
    return [_size_of(path) for path in paths]


def _size_of(path: Path | None) -> int | None:
    """The file's size, or None when it isn't there (a thread's work)."""
    if path is None:
        return None
    try:
        return os.stat(fsops.long_path(path)).st_size
    except OSError:
        return None


def _destination(rule: Rule, kind: MediaKind, settings: Any) -> Path | None:
    target = rule.target(kind)
    if target.to == "folder":
        return Path(target.folder) if target.folder else None
    return library_folder(kind, settings)


def _route_for(
    kind: MediaKind,
    folder: Path,
    presets: Sequence[Preset],
    rules: Sequence[Rule],
    settings: Any,
) -> Route:
    """How a file going to `folder` is named: the first rule that moves its kind there (its preset
    and its changed extras); else Series (Folder) / Movie (Folder) as they are."""
    for number, rule in enumerate(rules, 1):
        if rule.stays or kind not in rule.kinds():
            continue
        destination = _destination(rule, kind, settings)
        if destination is None or _key(destination) != _key(folder):
            continue
        target = rule.target(kind)
        preset = next((p for p in presets if p.name == target.preset), None)
        if preset is not None:
            options = preset.options.model_copy(update=target.extras)
            return Route(rule, number, kind, preset, options, folder, True)
    name = "Series (Folder)" if kind is MediaKind.EPISODE else "Movie (Folder)"
    plain = next(
        (p for source in (presets, DEFAULT_PRESETS) for p in source if p.name == name),
        DEFAULT_PRESETS[0],
    )
    return Route(Rule(), 0, kind, plain, plain.options, folder, True)


def _one_plan(runs: Sequence[LibraryRun], prepared: _Prepared) -> tuple[Plan, str | None]:
    """The runs' plans as one (a show's and a film's files, each with its own rule's names, are
    one journaled run), and the preset's name when they share one."""
    planned = [run for run in runs if run.plan.files]
    posters = {_key(p.target): p for run in planned for p in run.plan.posters}
    nfos = {_key(n.target): n for run in planned for n in run.plan.nfos}
    prune = {
        _key(p): p
        for run in planned
        for p in run.plan.prune_dirs
    }
    moving = {f.item_id for run in planned for f in run.plan.files if not f.skip_reason}
    for entry in prepared.entries:
        root = entry.item.root
        if entry.queue_id in moving and root is not None:
            for folder in upgrade.tidy_dirs(entry.item.path, root):
                prune.setdefault(_key(folder), folder)
    flags = {
        name: any(getattr(run.plan.options, name) for run in planned)
        for name in type(planned[0].plan.options).model_fields
    } if planned else {}
    plan = Plan(
        files=tuple(f for run in planned for f in run.plan.files),
        posters=tuple(posters.values()),
        nfos=tuple(nfos.values()),
        trailers=tuple(t for run in planned for t in run.plan.trailers),
        subtitles=tuple(s for run in planned for s in run.plan.subtitles),
        prune_dirs=tuple(sorted(prune.values(), key=lambda p: len(p.parts), reverse=True)),
        leftovers=tuple(x for run in planned for x in run.plan.leftovers),
        aside=tuple(a for run in planned for a in run.plan.aside),
        options=type(planned[0].plan.options)(**flags) if planned else Plan(files=()).options,
    )
    names = {run.preset.name for run in planned}
    return plan, (names.pop() if len(names) == 1 else None)
