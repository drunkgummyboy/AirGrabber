"""The record of files MediaForge moved into a Deleted folder (forge.db v6: `deleted_groups`,
`deleted_files`, `deleted_areas`, `deleted_meta`).

It is the only memory "the end" (app/forge/core/deleted.py) trusts: a file is removed for good only
when it has a row here. History's runs are cut to the newest 500, so the journal can't be it. Paths
are kept as the executor moved them; `held_key` is `os.path.normcase`. Nothing here touches the
disk or logs a path."""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.forge.db.database import Database
from app.forge.models.media import MediaKind

LAST_LOOK = "last_look"  # the time of the last daily look (`DeletedFiles.expire`)
LOOK_PREFIX = "look:"  # + a day number: a day a daily look really happened


def area_key(area: Path | str) -> str:
    return os.path.normcase(str(area))


@dataclass(frozen=True, slots=True)
class HeldFile:
    """One file moved into a Deleted folder: where it was (`src`), where it is (`held`), what it
    was then (`size`, `mtime_ns`), the Deleted folder (`area`) and library folder it belongs to."""

    src: Path
    held: Path
    area: Path
    library: Path
    size: int
    mtime_ns: int
    video: bool
    op_id: int | None = None
    kind: MediaKind | None = None  # a video's: what it is, for the "deleted on purpose" mark
    tmdb_id: int | None = None
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None
    id: int = 0
    group_id: int = 0


@dataclass(frozen=True, slots=True)
class GroupRow:
    id: int
    run_id: int | None
    title: str
    label: str
    deleted_at: float
    due_seen_at: float | None


_FILE_COLUMNS = (
    "id, group_id, op_id, src, held, area, library, size, mtime_ns, video, "
    "kind, tmdb_id, season, episode, episode_end"
)


def _held(row: Sequence[object]) -> HeldFile:
    (
        id_, group_id, op_id, src, held, area, library, size, mtime_ns, video,
        kind, tmdb_id, season, episode, episode_end,
    ) = row  # fmt: skip
    return HeldFile(
        src=Path(str(src)),
        held=Path(str(held)),
        area=Path(str(area)),
        library=Path(str(library)),
        size=int(str(size)),
        mtime_ns=int(str(mtime_ns)),
        video=bool(video),
        op_id=None if op_id is None else int(str(op_id)),
        kind=MediaKind(str(kind)) if kind is not None else None,
        tmdb_id=None if tmdb_id is None else int(str(tmdb_id)),
        season=None if season is None else int(str(season)),
        episode=None if episode is None else int(str(episode)),
        episode_end=None if episode_end is None else int(str(episode_end)),
        id=int(str(id_)),
        group_id=int(str(group_id)),
    )


class DeletedRepo:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def add_group(
        self,
        title: str,
        label: str,
        run_id: int | None,
        deleted_at: float,
        files: Iterable[HeldFile],
    ) -> tuple[int, dict[str, int]]:
        """Record a delete run's files as one group; returns its id and the new revision of each
        area it touched (`area_key` → rev), bumped in the same transaction."""
        rows = list(files)
        revs: dict[str, int] = {}
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO deleted_groups (run_id, title, label, deleted_at) VALUES (?, ?, ?, ?)",
                (run_id, title, label, deleted_at),
            )
            group_id = cursor.lastrowid
            assert group_id is not None
            for f in rows:
                await conn.execute(
                    "INSERT INTO deleted_files (group_id, op_id, src, held, held_key, area, "
                    "library, size, mtime_ns, video, kind, tmdb_id, season, episode, episode_end) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        group_id, f.op_id, str(f.src), str(f.held), area_key(f.held), str(f.area),
                        str(f.library), f.size, f.mtime_ns, int(f.video),
                        f.kind.value if f.kind else None, f.tmdb_id, f.season, f.episode,
                        f.episode_end,
                    ),
                )  # fmt: skip
            for area in {f.area for f in rows}:
                revs[area_key(area)] = await self._bump(conn, area)
        return group_id, revs

    @staticmethod
    async def _bump(conn: object, area: Path) -> int:
        assert hasattr(conn, "execute")
        key = area_key(area)
        await conn.execute(
            "INSERT INTO deleted_areas (area_key, area, rev) VALUES (?, ?, 1) "
            "ON CONFLICT(area_key) DO UPDATE SET rev = rev + 1",
            (key, str(area)),
        )
        cursor = await conn.execute("SELECT rev FROM deleted_areas WHERE area_key = ?", (key,))
        row = await cursor.fetchone()
        assert row is not None
        return int(row[0])

    async def groups(self) -> list[GroupRow]:
        rows = await self._db.fetch_all(
            "SELECT id, run_id, title, label, deleted_at, due_seen_at FROM deleted_groups "
            "ORDER BY deleted_at DESC, id DESC"
        )
        return [GroupRow(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]

    async def group(self, group_id: int) -> GroupRow | None:
        row = await self._db.fetch_one(
            "SELECT id, run_id, title, label, deleted_at, due_seen_at FROM deleted_groups "
            "WHERE id = ?",
            (group_id,),
        )
        return None if row is None else GroupRow(row[0], row[1], row[2], row[3], row[4], row[5])

    async def files(self, group_id: int | None = None) -> list[HeldFile]:
        if group_id is None:
            rows = await self._db.fetch_all(
                f"SELECT {_FILE_COLUMNS} FROM deleted_files ORDER BY group_id, id"
            )
        else:
            rows = await self._db.fetch_all(
                f"SELECT {_FILE_COLUMNS} FROM deleted_files WHERE group_id = ? ORDER BY id",
                (group_id,),
            )
        return [_held(r) for r in rows]

    async def files_of_ops(self, op_ids: Sequence[int]) -> list[HeldFile]:
        if not op_ids:
            return []
        marks = ",".join("?" for _ in op_ids)
        rows = await self._db.fetch_all(
            f"SELECT {_FILE_COLUMNS} FROM deleted_files WHERE op_id IN ({marks}) ORDER BY id",
            tuple(op_ids),
        )
        return [_held(r) for r in rows]

    async def drop_files(self, file_ids: Sequence[int]) -> dict[str, int]:
        """Forget these files (put back, or gone for good); a group left with none goes too.
        Returns the new revision of each area they were in."""
        if not file_ids:
            return {}
        revs: dict[str, int] = {}
        marks = ",".join("?" for _ in file_ids)
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                f"SELECT DISTINCT area FROM deleted_files WHERE id IN ({marks})", tuple(file_ids)
            )
            areas = [Path(str(r[0])) for r in await cursor.fetchall()]
            await conn.execute(f"DELETE FROM deleted_files WHERE id IN ({marks})", tuple(file_ids))
            await conn.execute(
                "DELETE FROM deleted_groups WHERE id NOT IN (SELECT DISTINCT group_id FROM deleted_files)"
            )
            for area in areas:
                revs[area_key(area)] = await self._bump(conn, area)
        return revs

    async def set_due_seen(self, group_id: int, when: float | None) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE deleted_groups SET due_seen_at = ? WHERE id = ?", (when, group_id)
            )

    async def rev(self, area: Path) -> int | None:
        row = await self._db.fetch_one(
            "SELECT rev FROM deleted_areas WHERE area_key = ?", (area_key(area),)
        )
        return None if row is None else int(row[0])

    async def meta(self, key: str) -> float | None:
        row = await self._db.fetch_one("SELECT value FROM deleted_meta WHERE key = ?", (key,))
        return None if row is None else float(row[0])

    async def note_look(self, day: int, when: float, keep_from_day: int) -> None:
        """A daily look really happened on `day` (days since 1970); looks older than
        `keep_from_day` are forgotten. Several looks on a day are one."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO deleted_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"{LOOK_PREFIX}{day}", when),
            )
            for row in await (
                await conn.execute("SELECT key FROM deleted_meta WHERE key LIKE ?", (LOOK_PREFIX + "%",))
            ).fetchall():
                if int(str(row[0])[len(LOOK_PREFIX):]) < keep_from_day:
                    await conn.execute("DELETE FROM deleted_meta WHERE key = ?", (row[0],))

    async def look_days(self) -> set[int]:
        """The days a daily look really happened (the last ones)."""
        rows = await self._db.fetch_all(
            "SELECT key FROM deleted_meta WHERE key LIKE ?", (LOOK_PREFIX + "%",)
        )
        return {int(str(r[0])[len(LOOK_PREFIX):]) for r in rows}

    async def set_meta(self, key: str, value: float) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO deleted_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
