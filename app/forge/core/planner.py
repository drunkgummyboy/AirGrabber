"""Work out every file's final name, plus the posters, trailers, subtitles and cleanup a run
needs."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Literal

from app.forge.core import fsops
from app.forge.core.formatter import name_file, sanitize_segment
from app.forge.core.nfo import episode_nfo, movie_nfo, show_nfo
from app.forge.core.parser import is_video
from app.forge.models.media import MediaKind, ResolvedMedia
from app.forge.models.plan import (
    Plan,
    PlanInput,
    PlannedFile,
    PlannedNfo,
    PlannedPoster,
    PlannedSubtitles,
    PlannedTrailer,
)
from app.forge.models.preset import PresetOptions
from app.forge.models.subtitles import SubtitleIdentity
from app.i18n import N_, t, tn

ALREADY_NAMED = N_("already correctly named")  # a skip reason: t() it where it is shown

type PosterKind = Literal["movie", "series", "season", "backdrop"]

# What follows a video's stem in the name of a subtitle that goes with it: ".<lang>.srt",
# ".<lang>.forced.srt", ".<lang>.sdh.srt" (AirGrabber saves "<stem>.<lang>.srt", the language
# as OpenSubtitles spells it: "en", "pt-BR"), and the other ones of a language that Find other
# subtitles saves beside the first: ".<lang>.2.srt" … (subtitles.py's `subtitle_serial`).
_SUBTITLE_TAIL = re.compile(
    r"\.[a-z]{2,3}(?:-[a-z0-9]{2,4})?(?:\.(?:forced|sdh))?(?:\.[2-9])?\.srt", re.IGNORECASE
)


def _key(path: Path) -> str:
    return os.path.normcase(str(path))


def _free_target(
    wanted: Path, source: Path, taken: set[str], exists: Callable[[Path], bool]
) -> Path:
    """The wanted name, or "name (n).ext" if something else already has it."""
    n = 0
    while True:
        candidate = wanted if n == 0 else wanted.with_name(f"{wanted.stem} ({n}){wanted.suffix}")
        is_source = _key(candidate) == _key(source)  # case-only rename of the same file
        if _key(candidate) not in taken and (is_source or not exists(candidate)):
            return candidate
        n += 1


def subtitle_of(video: Path, other: Path) -> bool:
    """Whether `other` is `video`'s subtitle: beside it, "<its stem>.<lang>[.forced|.sdh][.2-.9].srt"."""
    stem = video.stem
    name = other.name
    return (
        _key(video.parent) == _key(other.parent)
        and name[: len(stem)].casefold() == stem.casefold()
        and _SUBTITLE_TAIL.fullmatch(name[len(stem) :]) is not None
    )


def identity_of(media: ResolvedMedia) -> SubtitleIdentity:
    """What OpenSubtitles finds a video by, from what the queue knows of it."""
    return SubtitleIdentity(
        kind=media.kind,
        title=media.title,
        year=media.year,
        tmdb_id=media.tmdb_id,
        season=media.season,
        episode=media.episode,
        release=media.parsed.source_name,
    )


def subtitle_moves(
    source: Path,
    target: Path,
    names: Iterable[str],
    exists: Callable[[Path], bool] = fsops.exists,
) -> list[tuple[Path, Path]]:
    """The subtitles beside `source` that go along when it becomes `target`, each with its new
    name beside `target`: "<stem>.<lang>.srt" (also ".<lang>.forced.srt" / ".<lang>.sdh.srt" and
    the numbered ".<lang>.2.srt", the stem compared without case) → "<target stem>.<lang>….srt". `names`: the file names in
    `source`'s folder. Left where they are: "<another video's stem>.srt" (that video's own
    subtitle, e.g. "Film.en.srt" beside "Film.en.mkv"), and one whose new name something else
    has already (`exists`; a change of case only is no clash)."""
    listed = list(names)
    stem, new_stem = source.stem, target.stem
    others = {Path(n).stem.casefold() for n in listed if is_video(Path(n))}
    moves: list[tuple[Path, Path]] = []
    for name in sorted(listed):
        if name[: len(stem)].casefold() != stem.casefold():
            continue
        tail = name[len(stem) :]
        if not _SUBTITLE_TAIL.fullmatch(tail) or name[: -len(".srt")].casefold() in others:
            continue
        src = source.parent / name
        dst = target.parent / f"{new_stem}{tail}"
        if str(src) == str(dst):
            continue
        if _key(src) != _key(dst) and exists(dst):
            continue
        moves.append((src, dst))
    return moves


def _series_root(item: PlanInput, folders: tuple[str, ...], target: Path) -> Path:
    """The first destination folder holding the series title; like the legacy app, the
    first folder when none does, and the file's own folder in a flat layout."""
    if not folders:
        return target.parent
    title = sanitize_segment(item.media.title).casefold()  # folders are sanitized too
    for i, folder in enumerate(folders):
        if title in folder.casefold():
            return item.root.joinpath(*folders[: i + 1])
    return item.root / folders[0]


def _show_folder(item: PlanInput, folders: tuple[str, ...]) -> Path | None:
    """The show's own folder, when the layout gives it one: only there can a file with a fixed
    name (tvshow.nfo, fanart.jpg) belong to this show alone."""
    title = sanitize_segment(item.media.title).casefold()
    for i, folder in enumerate(folders):
        if title in folder.casefold():
            return item.root.joinpath(*folders[: i + 1])
    return None


def trailer_words(title: str, year: int | None, season: int | None = None) -> str:
    """What a trailer search looks for: "The Boys 2019 season 4 official trailer" (a
    season's), "Dune 2021 official trailer"."""
    words = [title]
    if year:
        words.append(str(year))
    if season is not None:
        words += ["season", str(season)]
    return " ".join(words) + " official trailer"


def trailer_name(ny: str) -> str:
    """A film's or show's trailer, without its extension: "Dune (2021)-trailer". Plex takes a
    file beside the video for its trailer only when the name ends in exactly "-trailer"; else it
    lists it as another version of the film or episode."""
    return f"{ny}-trailer"


def season_trailer_name(ny: str, season: int) -> str:
    """A season's trailer, without its extension: "The Boys (2019) - Season 04-trailer"."""
    return f"{ny} - Season {season:02d}-trailer"


def old_trailer_name(ny: str) -> str:
    """What a trailer was called up to 3.12.0 ("Dune (2021) - Trailer"): one by that name counts
    as there, so it isn't fetched again."""
    return f"{ny} - Trailer"


def _trailer_query(title: str, year: int | None, season: int | None = None) -> str:
    """yt-dlp's search for a trailer: the first video found for `trailer_words`; a
    season's says the season (when TMDB lists no trailer of its own for it)."""
    return f"ytsearch1:{trailer_words(title, year, season)}"


def build_plan(
    inputs: Sequence[PlanInput],
    fmt: str,
    options: PresetOptions,
    exists: Callable[[Path], bool] = fsops.exists,
) -> Plan:
    files: list[PlannedFile] = []
    posters: dict[str, PlannedPoster] = {}
    nfos: dict[str, PlannedNfo] = {}
    trailers: dict[str, PlannedTrailer] = {}
    settled_trailers: set[str] = set()  # a folder whose show trailer is there already
    taken: set[str] = set()

    def add_poster(kind: PosterKind, tmdb_path: str | None, target: Path, item_id: int) -> None:
        key = _key(target)
        if key in posters:
            known = posters[key]
            posters[key] = known.model_copy(update={"item_ids": (*known.item_ids, item_id)})
        elif tmdb_path and not exists(target):
            posters[key] = PlannedPoster(
                kind=kind, tmdb_path=tmdb_path, target=target, item_ids=(item_id,)
            )

    def add_nfo(target: Path, content: str, item_id: int) -> None:
        key = _key(target)
        if key in nfos:
            known = nfos[key]
            nfos[key] = known.model_copy(update={"item_ids": (*known.item_ids, item_id)})
        elif not exists(target):
            nfos[key] = PlannedNfo(target=target, content=content, item_ids=(item_id,))

    for item in inputs:
        media = item.media
        rendered = name_file(fmt, media, item.source.suffix)
        wanted = item.root.joinpath(*rendered.parts)
        if str(wanted) == str(item.source):
            files.append(
                PlannedFile(
                    item_id=item.item_id,
                    source=item.source,
                    target=item.source,
                    skip_reason=ALREADY_NAMED,
                )
            )
            taken.add(_key(item.source))
            target = item.source
        else:
            target = _free_target(wanted, item.source, taken, exists)
            taken.add(_key(target))
            files.append(PlannedFile(item_id=item.item_id, source=item.source, target=target))

        ny = sanitize_segment(media.ny)
        item_id = item.item_id
        if media.kind is MediaKind.MOVIE and options.movie_poster:
            add_poster("movie", media.poster_path, target.parent / f"{ny} - Poster.jpg", item_id)
        if media.kind is MediaKind.EPISODE and options.series_poster:
            root = _series_root(item, rendered.parts[:-1], target)
            add_poster("series", media.poster_path, root / f"{ny} - Series Poster.jpg", item_id)
        if media.kind is MediaKind.EPISODE and options.season_poster and media.season is not None:
            name = f"Season {media.season:02d} Poster.jpg"
            add_poster("season", media.season_poster_path, target.parent / name, item_id)
        show_folder = _show_folder(item, rendered.parts[:-1])
        if options.backdrop:
            if media.kind is MediaKind.MOVIE:
                picture = target.parent / f"{target.stem}-fanart.jpg"
            elif show_folder is not None:
                picture = show_folder / "fanart.jpg"
            else:
                root = _series_root(item, rendered.parts[:-1], target)
                picture = root / f"{ny} - Fanart.jpg"
            add_poster("backdrop", media.backdrop_path, picture, item_id)
        if options.nfo and media.tmdb_id is not None:  # without TMDB there is nothing to tell
            beside = target.parent / f"{target.stem}.nfo"
            if media.kind is MediaKind.MOVIE:
                add_nfo(beside, movie_nfo(media), item_id)
            else:
                add_nfo(beside, episode_nfo(media), item_id)
                if show_folder is not None:
                    add_nfo(show_folder / "tvshow.nfo", show_nfo(media), item_id)
        if options.trailer:
            # One trailer per folder; a season's says its season in its name, so a show's
            # season folders don't each hold a trailer named the same.
            plain = target.parent / trailer_name(ny)
            key = _key(plain)
            season = media.season if media.kind is MediaKind.EPISODE else None
            stem = plain if season is None else target.parent / season_trailer_name(ny, season)
            old = target.parent / f"{old_trailer_name(ny)}.mp4"

            def there(stem: Path, old: Path = old) -> bool:
                return exists(stem.with_name(stem.name + ".mp4")) or exists(old)
            if key in settled_trailers:
                pass
            elif key in trailers:
                known = trailers[key]
                update: dict[str, object] = {"item_ids": (*known.item_ids, item_id)}
                if known.season is not None and known.season != season:
                    # One folder, several seasons: the show's trailer, not one season's.
                    update |= {
                        "season": None,
                        "query": _trailer_query(media.title, media.year),
                        "target_stem": plain,
                    }
                    if there(plain):
                        del trailers[key]
                        settled_trailers.add(key)
                        continue
                trailers[key] = known.model_copy(update=update)
            elif not there(stem):
                trailers[key] = PlannedTrailer(
                    query=_trailer_query(media.title, media.year, season),
                    title=media.title,
                    year=media.year,
                    target_stem=stem,
                    item_ids=(item_id,),
                    tmdb_id=media.tmdb_id if media.kind is MediaKind.EPISODE else None,
                    season=season,
                )

    subtitles: list[PlannedSubtitles] = []
    if options.subtitles:
        media_of = {item.item_id: item.media for item in inputs}
        subtitles = [
            PlannedSubtitles(
                item_id=planned.item_id,
                video=planned.target,
                identity=identity_of(media_of[planned.item_id]),
            )
            for planned in files
        ]

    clean_roots: list[Path] = []
    if options.clean_junk:
        for item in inputs:
            if item.dropped_folder and item.dropped_folder not in clean_roots:
                clean_roots.append(item.dropped_folder)

    prune: list[Path] = []
    if options.prune_empty:
        candidates = {_key(p): p for i in inputs for p in (i.source.parent, i.dropped_folder) if p}
        prune = sorted(candidates.values(), key=lambda p: len(p.parts), reverse=True)

    return Plan(
        files=tuple(files),
        posters=tuple(posters.values()),
        nfos=tuple(nfos.values()),
        trailers=tuple(trailers.values()),
        subtitles=tuple(subtitles),
        clean_roots=tuple(clean_roots),
        prune_dirs=tuple(prune),
        options=options,
    )


type PlanPart = tuple[Sequence[PlanInput], str, PresetOptions]
"""Files named by one rule: (inputs, naming rule, options)."""


def build_mixed_plan(
    parts: Sequence[PlanPart], exists: Callable[[Path], bool] = fsops.exists
) -> Plan:
    """One plan for files named by different rules (the queue's Forge: shows and films, each with
    its own preset). The parts are planned in turn and a later part never takes a name an earlier
    one took; junk is cleaned and empty folders removed where a part's options ask for it, and
    the plan's options are every part's together."""
    taken: set[str] = set()

    def in_use(path: Path) -> bool:
        return _key(path) in taken or exists(path)

    plans: list[Plan] = []
    for inputs, fmt, options in parts:
        if not inputs:
            continue
        plan = build_plan(inputs, fmt, options, exists=in_use)
        taken.update(_key(f.target) for f in plan.files)
        plans.append(plan)
    if len(plans) == 1:
        return plans[0]
    posters = {_key(p.target): p for plan in plans for p in plan.posters}
    nfos = {_key(n.target): n for plan in plans for n in plan.nfos}
    clean = {_key(root): root for plan in plans for root in plan.clean_roots}
    prune = {_key(path): path for plan in plans for path in plan.prune_dirs}
    flags = {
        name: any(getattr(plan.options, name) for plan in plans)
        for name in PresetOptions.model_fields
    }
    return Plan(
        files=tuple(f for plan in plans for f in plan.files),
        posters=tuple(posters.values()),
        nfos=tuple(nfos.values()),
        trailers=tuple(tr for plan in plans for tr in plan.trailers),
        subtitles=tuple(s for plan in plans for s in plan.subtitles),
        clean_roots=tuple(clean.values()),
        prune_dirs=tuple(sorted(prune.values(), key=lambda p: len(p.parts), reverse=True)),
        options=PresetOptions(**flags),
    )


def describe(plan: Plan) -> list[str]:
    """Plain-language lines for the Preview log (translated)."""
    lines = [t("Clean junk in: {folder}", folder=root) for root in plan.clean_roots]
    for f in plan.files:
        if f.skip_reason:
            lines.append(t("Skip: {name} ({reason})", name=f.source.name, reason=t(f.skip_reason)))
        else:
            lines.append(t("Rename: {name} → {target}", name=f.source.name, target=f.target))
    lines += [
        t("Background: {target}", target=p.target)
        if p.kind == "backdrop"
        else t("Poster: {target}", target=p.target)
        for p in plan.posters
    ]
    lines += [t("NFO: {target}", target=n.target) for n in plan.nfos]
    lines += [t("Trailer: {target}", target=f"{tr.target_stem}.mp4") for tr in plan.trailers]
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
