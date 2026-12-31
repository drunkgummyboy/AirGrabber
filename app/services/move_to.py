"""The "Move to …" service (owner 2026-12-28; contract docs/companion/2026-12-28-move-to-contract.md, §3): the
checks before a move, the one move that runs at a time, and what a restart leaves.

A client names a title (`What`: movie / show / season / episode, a TMDB id) and a place, never a path. This
finds the title's files (`move_files.FilesOf`: the folder library's and Plex's, inside known library folders),
leaves out what is in the place already, picks one copy per film or episode (the best one outside the place)
and hands MediaForge's engine (`app/forge/core/move_to.py`, behind `Engine`: the adapter is
`app/services/move_forge.py`) those files, the place's two folders and what to do with a taken title.

- `look` changes nothing: how many files would go (for the watched ones, and for all), which are there already
  (with the two qualities), whether one is playing now, and, when nothing would move, one sentence saying why.
- `start` refuses up front with `NothingToMove`, `Playing` (a player, a cast, a play link or a phone copy holds a
  file), `Busy` (another move, or another MediaForge run, is going), `ThereAlready` (taken "ask" and something is:
  nothing moves), `FolderTimeout` (a share asleep), `ForgeStarting`; otherwise it answers with the job's id and moves
  in the background. `status` / `cancel` read and stop it.
- A job ends `done` (something moved; `problem` holds the first failure when some failed), or `failed` (nothing
  moved, it was stopped, MediaForge was busy, a share didn't answer). `history_id` is MediaForge's run: Undo is
  History's. Nothing is deleted by it; each file is whole in one of the two places at any time.
- Watched marks and places stay: the folder library keeps them by TMDB id (`movie:<tmdb>`,
  `episode:<tmdb>:<s>:<e>`), not by file; `after_move` has the folder library checked and the devices told.
- A restart: jobs are kept in memory and in a small ledger file (`<data>/move-to.json`: this PC's, never in a backup,
  states and counts and a sentence only, no name, path or id). A job the ledger finds still waiting / moving was cut
  short: it turns `failed` ("closed while it moved"); what was moved is in History, MediaForge's own recovery
  finishes or undoes a half-done file, and a new move is allowed at once.

Logs: counts and kinds only, never a name, path, title or id.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from app.i18n import N_, t
from app.models import MovePlace
from app.services.file_jobs import Job, JobBook
from app.services.move_files import Copy, Unit, What
from app.services.move_paths import inside

log = logging.getLogger(__name__)

FILE = "move-to.json"  # in the data folder: this PC's ledger of the last moves (never in a backup)
TAKEN = ("ask", "skip", "replace")

ALL_THERE_TEXT = N_("It is all in {place} already.")
NOT_WATCHED_TEXT = N_("You haven't watched any of it yet, so there is nothing to move.")
NO_FILES_TEXT = N_("AirGrabber has no files of this to move.")
NO_SHOWS_FOLDER_TEXT = N_("{place} has no folder for shows.")
NO_FILMS_FOLDER_TEXT = N_("{place} has no folder for films.")
NOTHING_COULD_GO_TEXT = N_("There was nothing AirGrabber could move.")
STOPPED_TEXT = N_("It was stopped. What was already moved stays moved, and History can undo it.")
CLOSED_TEXT = N_("AirGrabber was closed while it moved. What was moved is in History.")
BUSY_TEXT = N_("MediaForge is busy with something else, so try again in a moment.")
TIMEOUT_TEXT = N_("A folder didn't answer in time, so nothing was moved. Try again in a moment.")
FAILED_TEXT = N_("Something went wrong while moving, so check History for what was moved.")
NOTHING_MOVED_TEXT = N_("Nothing was moved.")


class MoveToRefused(Exception):
    """Base of the refusals a route turns into an answer."""


class PlaceMissing(MoveToRefused):
    """The place isn't in the list (any more)."""


class NothingToMove(MoveToRefused):
    """`str()` is the sentence saying why."""


class Playing(MoveToRefused):
    """A file of it is being played (a player, a cast, a play link, a phone copy)."""


class Busy(MoveToRefused):
    """Another move, or another MediaForge run, is going."""


class FolderTimeout(MoveToRefused):
    """A share (or the place) didn't answer in time; nothing was touched."""


class ForgeStarting(MoveToRefused):
    """MediaForge isn't running yet."""


class ThereAlready(MoveToRefused):
    """Taken "ask" and these are in the place already (`items`: label, have, new); nothing moved."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        super().__init__("there already")
        self.items = items


# -- MediaForge's side, as this module needs it (the adapter in move_forge.py makes these) ----------------------


class EngineBusy(Exception):
    """MediaForge's run lock is held."""


class PlaceTimeout(Exception):
    """The place's folder (a share asleep) didn't answer in time."""


@dataclass(frozen=True, slots=True)
class EngineItem:
    path: str
    kind: Literal["movie", "episode"]
    tmdb_id: int
    season: int | None
    episode: int | None
    episode_end: int | None
    root: str | None  # the library folder it was found in (emptied folders are tidied down to it)


@dataclass(frozen=True, slots=True)
class EngineLook:
    item: EngineItem
    verdict: str  # "go" | "there_already" | "same_place" | "missing" | "no_folder" | "duplicate" | "other"
    have: str | None = None
    new: str | None = None


@dataclass(frozen=True, slots=True)
class EngineResult:
    moved: int = 0
    replaced: int = 0
    failed: tuple[str, ...] = ()  # one sentence each
    cancelled: bool = False
    run_id: int | None = None


Progress = Callable[[int, int, float], None]  # done, total, fraction


class Engine(Protocol):
    def busy(self) -> bool: ...

    async def look(self, items: list[EngineItem], shows: str, films: str, taken: str) -> list[EngineLook]: ...

    async def move(
        self, items: list[EngineItem], shows: str, films: str, taken: str,
        on_progress: Progress, cancel: asyncio.Event,
    ) -> EngineResult: ...


class Places(Protocol):
    def get(self, place_id: int) -> MovePlace | None: ...


class Files(Protocol):
    async def units(self, what: What, *, person: int) -> list[Unit] | None: ...


# -- the answers -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Look:
    files: int  # how many would move for what was asked (`which`)
    watched: int  # … if only the watched ones
    all: int  # … if all of them
    there_already: list[dict[str, Any]]
    nothing: str | None  # one sentence when `files` is 0
    playing: bool  # a file that would move is being played now


@dataclass(slots=True)
class _Plan:
    place: MovePlace
    folder: str
    chosen: list[tuple[Unit, Copy]]
    watched: int
    all: int
    nothing: str | None


class MoveToService:
    def __init__(
        self,
        places: Places,
        files: Files,
        engine: Callable[[], Engine | None],
        in_use: Callable[[Unit], bool],
        *,
        title_of: Callable[[What], Awaitable[str]] | None = None,
        on_finished: Callable[[Job, int], None] | None = None,
        after_move: Callable[[], None] | None = None,
        ledger: Path | None = None,
    ) -> None:
        """`engine`: MediaForge's (None while it isn't running). `in_use`: a player, cast, play link or phone copy
        holds one of the unit's files. `on_finished` hears each ended job (and the person who asked);
        `after_move` that something moved."""
        self._places = places
        self._files = files
        self._engine = engine
        self._in_use = in_use
        self._title_of = title_of
        self._on_finished = on_finished or (lambda _job, _person: None)
        self._after_move = after_move or (lambda: None)
        self._book = JobBook(ledger, name="Move to", closed_text=lambda: t(CLOSED_TEXT))
        self._starting = False

    @property
    def working(self) -> bool:
        """A move is starting or under way."""
        return self._starting or self._book.running() is not None

    # -- looking -----------------------------------------------------------------------------------------------

    async def look(self, what: What, place_id: int, *, person: int) -> Look:
        plan = await self._plan(what, place_id, person)
        playing = any(self._in_use(unit) for unit, _copy in plan.chosen)
        already: list[dict[str, Any]] = []
        if plan.chosen:
            engine = self._engine()
            if engine is None:
                raise ForgeStarting
            already = await self._already(engine, plan, "ask")
        return Look(len(plan.chosen), plan.watched, plan.all, already, plan.nothing, playing)

    async def _plan(self, what: What, place_id: int, person: int) -> _Plan:
        place = self._places.get(place_id)
        if place is None:
            raise PlaceMissing
        films = what.kind == "movie"
        folder = (place.films_folder if films else place.shows_folder).strip()
        units = await self._files.units(what, person=person)
        if units is None:
            raise FolderTimeout
        if not folder:
            text = NO_FILMS_FOLDER_TEXT if films else NO_SHOWS_FOLDER_TEXT
            return _Plan(place, folder, [], 0, 0, t(text, place=place.name))
        outside: list[tuple[Unit, Copy]] = []
        for unit in units:
            copy = next((one for one in unit.copies if not inside(one.path, folder)), None)
            if copy is not None:
                outside.append((unit, copy))
        watched = [pair for pair in outside if pair[0].watched]
        chosen = watched if what.which == "watched" else outside
        nothing: str | None = None
        if not chosen:
            if not units:
                nothing = t(NO_FILES_TEXT)
            elif not outside:
                nothing = t(ALL_THERE_TEXT, place=place.name)
            else:
                nothing = t(NOT_WATCHED_TEXT)
        return _Plan(place, folder, chosen, len(watched), len(outside), nothing)

    @staticmethod
    def _items(plan: _Plan) -> list[EngineItem]:
        return [
            EngineItem(
                copy.path, unit.kind, unit.tmdb_id, unit.season, unit.episode, unit.episode_end, copy.root or None
            )
            for unit, copy in plan.chosen
        ]

    @staticmethod
    def _folders(plan: _Plan) -> tuple[str, str]:
        return plan.place.shows_folder.strip(), plan.place.films_folder.strip()

    async def _looked(self, engine: Engine, plan: _Plan, taken: str) -> list[EngineLook]:
        shows, films = self._folders(plan)
        try:
            return await engine.look(self._items(plan), shows, films, taken)
        except PlaceTimeout:
            raise FolderTimeout from None

    async def _already(self, engine: Engine, plan: _Plan, taken: str) -> list[dict[str, Any]]:
        looks = await self._looked(engine, plan, taken)
        return self._already_from(plan, looks)

    @staticmethod
    def _already_from(plan: _Plan, looks: list[EngineLook]) -> list[dict[str, Any]]:
        by_path = {copy.path: (unit, copy) for unit, copy in plan.chosen}
        found: list[dict[str, Any]] = []
        for one in looks:
            if one.verdict != "there_already":
                continue
            unit, copy = by_path[one.item.path]
            found.append({"label": unit.label, "have": one.have, "new": one.new or copy.quality})
        return found

    # -- starting ----------------------------------------------------------------------------------------------

    async def start(self, what: What, place_id: int, taken: str, *, person: int) -> str:
        if taken not in TAKEN:
            raise ValueError("taken")
        if self._starting or self._book.running() is not None:
            raise Busy
        self._starting = True
        try:
            plan = await self._plan(what, place_id, person)
            if not plan.chosen:
                raise NothingToMove(plan.nothing or t(NO_FILES_TEXT))
            if any(self._in_use(unit) for unit, _copy in plan.chosen):
                raise Playing
            engine = self._engine()
            if engine is None:
                raise ForgeStarting
            if engine.busy():
                raise Busy
            looks = await self._looked(engine, plan, taken)
            already = self._already_from(plan, looks)
            if taken == "ask" and already:
                raise ThereAlready(already)
            movable = [one for one in looks if one.verdict == "go" or (taken == "replace" and one.verdict == "there_already")]
            if not movable:
                raise NothingToMove(t(NOTHING_COULD_GO_TEXT))
            job = Job(secrets.token_hex(6), "waiting", total=len(plan.chosen))
            job.place = plan.place.name
            job.title = await self._title(what)
            self._book.add(job)
            job.task = asyncio.create_task(
                self._run(job, engine, plan, taken, person), name="move-to"
            )
        finally:
            self._starting = False
        log.info("Move to: started (%d file(s), taken %s)", job.total, taken)
        return job.id

    async def _title(self, what: What) -> str:
        if self._title_of is None:
            return ""
        try:
            return await self._title_of(what)
        except Exception as exc:  # a title is only for the notice
            log.info("Move to: a title wasn't found (%s)", type(exc).__name__)
            return ""

    # -- the job -----------------------------------------------------------------------------------------------

    async def _run(self, job: Job, engine: Engine, plan: _Plan, taken: str, person: int) -> None:
        job.state = "moving"
        self._book.save()
        shows, films = self._folders(plan)

        def progress(done: int, total: int, fraction: float) -> None:
            job.done, job.total = done, total
            job.percent = max(0, min(99, round(fraction * 100)))

        try:
            result = await engine.move(self._items(plan), shows, films, taken, progress, job.cancel)
        except EngineBusy:
            self._fail(job, t(BUSY_TEXT))
        except PlaceTimeout:
            self._fail(job, t(TIMEOUT_TEXT))
        except asyncio.CancelledError:
            self._fail(job, t(STOPPED_TEXT))
            self._finished(job, person)
            raise
        except Exception as exc:  # by its type only: a message could hold a path
            log.warning("Move to: the engine failed (%s)", type(exc).__name__)
            self._fail(job, t(FAILED_TEXT))
        else:
            self._end(job, result)
        self._finished(job, person)

    def _end(self, job: Job, result: EngineResult) -> None:
        job.moved = result.moved
        job.history_id = result.run_id
        first_failure = result.failed[0] if result.failed else None
        if result.cancelled:
            job.state, job.problem = "failed", t(STOPPED_TEXT)
        elif result.moved == 0:
            job.state, job.problem = "failed", first_failure or t(NOTHING_MOVED_TEXT)
        else:
            job.state, job.problem = "done", first_failure
            job.done, job.percent = job.total, 100
        log.info(
            "Move to: ended %s (%d moved, %d failed%s)",
            job.state, result.moved, len(result.failed), ", stopped" if result.cancelled else "",
        )
        if result.moved:
            self._after_move()
        self._book.save()

    def _fail(self, job: Job, problem: str) -> None:
        job.state, job.problem = "failed", problem
        self._book.save()

    def _finished(self, job: Job, person: int) -> None:
        try:
            self._on_finished(job, person)
        except Exception as exc:  # telling the devices must never undo a move
            log.warning("Move to: the notice failed (%s)", type(exc).__name__)

    # -- reading and stopping ----------------------------------------------------------------------------------

    def status(self, job_id: str) -> dict[str, Any] | None:
        return self._book.status(job_id)

    def cancel(self, job_id: str) -> bool:
        """Ask a running move to stop (read between files); False when there is no such running move."""
        return self._book.cancel(job_id)

    async def aclose(self) -> None:
        """Closing: a running move is asked to stop and given a moment (each file stays whole either way)."""
        await self._book.aclose()
