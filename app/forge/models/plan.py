"""A plan: exactly what a run will do, worked out before anything changes on disk."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.forge.models.media import ResolvedMedia
from app.forge.models.preset import PresetOptions
from app.forge.models.subtitles import SubtitleIdentity


class PlanInput(BaseModel, frozen=True):
    item_id: int
    source: Path
    root: Path
    dropped_folder: Path | None
    media: ResolvedMedia


class PlannedFile(BaseModel, frozen=True):
    item_id: int
    source: Path
    target: Path
    skip_reason: str | None = None


class PlannedPoster(BaseModel, frozen=True):
    kind: Literal["movie", "series", "season", "backdrop"]
    tmdb_path: str
    target: Path
    item_ids: tuple[int, ...] = ()  # created only if one of these files made it


class PlannedNfo(BaseModel, frozen=True):
    target: Path
    content: str
    item_ids: tuple[int, ...] = ()  # created only if one of these files made it


class PlannedTrailer(BaseModel, frozen=True):
    query: str
    title: str
    year: int | None
    target_stem: Path
    item_ids: tuple[int, ...] = ()
    tmdb_id: int | None = None  # a show's, with `season`: that season's own trailer comes first
    season: int | None = None


class PlannedSubtitles(BaseModel, frozen=True):
    """A video that gets its subtitles once it is in its place (the languages are read then)."""

    item_id: int
    video: Path
    identity: SubtitleIdentity


class PlannedAside(BaseModel, frozen=True):
    """A copy in the library that file `item_id` replaces: moved aside (`target`, never inside
    the library) right before that file's rename, with its subtitles; never deleted."""

    item_id: int
    source: Path
    target: Path
    # An old copy in another folder than the file's own place (an upgrade, app/forge/core/upgrade.py):
    # moved only once the file is in its place, so a failure leaves the old copy where it was and
    # the new file stays. `with_files`: what clearly belongs to the old video (its pictures, NFO,
    # trailer) and goes along into `target`'s folder.
    after_rename: bool = False
    with_files: tuple[Path, ...] = ()


class PlannedLeftovers(BaseModel, frozen=True):
    """A download's folder to clear once all of these files have moved out of it."""

    folder: Path
    item_ids: tuple[int, ...] = ()


class Plan(BaseModel, frozen=True):
    files: tuple[PlannedFile, ...]
    posters: tuple[PlannedPoster, ...] = ()
    nfos: tuple[PlannedNfo, ...] = ()
    trailers: tuple[PlannedTrailer, ...] = ()
    subtitles: tuple[PlannedSubtitles, ...] = ()
    clean_roots: tuple[Path, ...] = ()
    prune_dirs: tuple[Path, ...] = ()
    leftovers: tuple[PlannedLeftovers, ...] = ()
    aside: tuple[PlannedAside, ...] = ()  # "Use this one instead": the copies there
    options: PresetOptions = PresetOptions()
