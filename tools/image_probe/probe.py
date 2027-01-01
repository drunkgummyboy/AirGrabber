"""The side of tools/image_check.py that runs inside the container: `python probe.py WHAT [ARG]`
prints one line of JSON. Facts only (numbers, names of programs, yes or no): never a code, a token,
an address or a setting's value."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

DATA = Path(os.environ.get("AIRGRABBER_DATA_DIR") or "/data")
DATABASES = ("airgrabber.db", "forge/forge.db")
PROWLARR_WAIT_S = 120.0


def processes() -> Any:
    """The container's own processes (process 1 and what came of it, so not this look, nor Docker's
    health check): each one's user and program."""
    found = {}
    for folder in Path("/proc").iterdir():
        if not folder.name.isdigit():
            continue
        try:
            words = folder.joinpath("cmdline").read_bytes().split(b"\0")
            status = folder.joinpath("status").read_text(encoding="ascii", errors="replace")
        except OSError:
            continue  # it just ended
        lines = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
        name = Path(words[0].decode("utf-8", "replace")).name
        found[int(folder.name)] = {
            "pid": int(folder.name),
            "parent": int(lines["PPid"]),
            "uid": int(lines["Uid"].split()[1]),
            "gid": int(lines["Gid"].split()[1]),
            "groups": [int(one) for one in lines.get("Groups", "").split()],
            "program": name,
            "server": b"main.py" in words and b"--server" in words,
            "tini": name == "tini",
        }
    return own(found)


def own(found: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Process 1 and its descendants (a `docker exec` has parent 0)."""

    def first(pid: int) -> int:
        while (parent := found[pid]["parent"]) in found:
            pid = parent
        return pid

    return [one for pid, one in sorted(found.items()) if first(pid) == 1]


def owners() -> Any:
    """Which users own what is in the data folder, the folder included."""
    seen = {DATA.stat().st_uid}
    for folder, folders, files in os.walk(DATA):
        for name in (*folders, *files):
            try:
                seen.add(Path(folder, name).lstat().st_uid)
            except OSError:
                continue
    return sorted(seen)


def databases() -> Any:
    """Each database's schema and whether SQLite finds it whole; the server isn't running."""
    found: dict[str, dict[str, Any] | None] = {}
    for name in DATABASES:
        path = DATA / name
        if not path.is_file():
            found[name] = None
            continue
        with closing(sqlite3.connect(path)) as connection:
            whole = connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        found[name] = {"whole": whole, "schema": version}
    return found


def version() -> Any:
    from app import __version__

    return __version__


def schema() -> Any:
    """The schema this image's AirGrabber migrates its database to."""
    from app.database import MIGRATIONS

    return len(MIGRATIONS)


def older() -> Any:
    """A database as the version before the last migration left it, where the server finds it."""
    import aiosqlite

    from app import database, pack_seasons

    database.MIGRATIONS = database.MIGRATIONS[:-1]

    async def make() -> None:
        # Its migrations alone: `open` also checks the columns the newest version knows.
        connection = await aiosqlite.connect(DATA / DATABASES[0], isolation_level=None)
        try:
            connection.row_factory = aiosqlite.Row
            await connection.create_function("pack_covers", 3, pack_seasons.covers, deterministic=True)
            await database.Database(connection)._migrate()
        finally:
            await connection.close()

    asyncio.run(make())
    return len(database.MIGRATIONS)


def newer() -> Any:
    """The database as a newer image would leave it: that image's copy of before its migration in
    `.previous`, and a schema this one doesn't know."""
    from app import db_guard, image_guard

    path = DATA / DATABASES[0]
    now = image_guard.schema(path)
    kept = DATA / image_guard.PREVIOUS_DIR
    kept.mkdir(exist_ok=True)
    db_guard.copy_database(path, kept / f"{path.name}.v{now}")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"PRAGMA user_version = {now + 1}")
    return now


def windows_backup() -> Any:
    """A backup as a Windows PC of 4.3.1 wrote it, for the check to load: two people, a followed show, and settings that
    hold that PC's own folders (with drive letters), its own Prowlarr (127.0.0.1) and its own qBittorrent. Made by the
    app's own models, so it is a file the app itself reads."""
    from datetime import UTC, datetime

    from app.models.backup import FORMAT_NAME, FORMAT_VERSION, BackupFile, BackupProfile, BackupShow
    from app.models.domain import Show
    from app.services.backup import encode

    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    backup = BackupFile(
        format=FORMAT_NAME,
        version=FORMAT_VERSION,
        app_version="4.3.1",
        created=now,
        profiles=(BackupProfile(id=1, name="Anna"), BackupProfile(id=2, name="Ben")),
        shows=(BackupShow(profile=1, show=Show(id=82, name="A show from the backup"), tracked_at=now),),
        settings={
            "language": "nl",
            "download_dir": "C:\\Users\\Anna\\Downloads",
            "movie_download_dir": "D:\\Films",
            "subtitles_folder": "D:\\Films",
            "prowlarr_url": "http://127.0.0.1:9696",
            "remote_kind": "qbittorrent",
            "remote_url": "http://127.0.0.1:8080",
            "remote_username": "airgrabber",
        },
    )
    return json.loads(encode(backup))


def names() -> Any:
    """What lies directly in the data folder and in `.previous`."""
    kept = DATA / ".previous"
    return {
        "data": sorted(os.listdir(DATA)),
        "previous": sorted(os.listdir(kept)) if kept.is_dir() else [],
    }


def ytdlp() -> Any:
    """yt-dlp's Linux build, fetched and checked by AirGrabber's own code, and started."""
    import httpx

    from app.services.media_tools import MediaTools

    async def fetch(folder: Path) -> Path:
        async with httpx.AsyncClient(follow_redirects=True) as http:
            tools = MediaTools(folder, http)
            await tools.ensure()
            return tools.ytdlp

    with tempfile.TemporaryDirectory() as folder:
        program = asyncio.run(fetch(Path(folder)))
        return _starts([str(program), "--version"])


def prowlarr() -> Any:
    """AirGrabber's own Prowlarr, fetched, started and ended by its own code, given no sites:
    whether it answers, and whether the system says that our process holds its port."""
    import httpx

    from app.services import builtin_prowlarr as built_in

    async def run(folder: Path) -> dict[str, bool]:
        said = {"fetched": False, "answers": False, "holds_port": False, "ends": False}
        async with httpx.AsyncClient(follow_redirects=True) as http:
            files = built_in.ProwlarrFiles(folder, http)
            await files.ensure()
            program = files.executable()
            if program is None:
                return said
            said["fetched"] = True
            local = built_in.prepare_config(files.data_dir)
            process = await built_in.spawn_process(
                (str(program), f"-data={files.data_dir}", "-nobrowser"),
                files.app_dir,
                built_in._program_env(folder),
            )
            until = time.monotonic() + PROWLARR_WAIT_S
            while time.monotonic() < until and process.returncode is None:
                try:
                    answer = await http.get(f"{local.base_url}/ping", timeout=5.0)
                    said["answers"] = answer.status_code == 200
                except httpx.HTTPError:
                    pass
                if said["answers"]:
                    port = int(local.base_url.rsplit(":", 1)[1])
                    said["holds_port"] = built_in.owns_port(process.pid, port) is True
                    break
                await asyncio.sleep(1.0)
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), built_in.STOP_WAIT_S)
                    said["ends"] = True
                except TimeoutError:
                    process.kill()
                    await process.wait()
        return said

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        return asyncio.run(run(Path(folder)))


def _starts(command: list[str]) -> bool:
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False)
    return done.returncode == 0


LOOKS: dict[str, Callable[[], Any]] = {
    look.__name__: look
    for look in (processes, owners, databases, version, schema, older, newer, windows_backup, names, ytdlp, prowlarr)
}


def main(argv: list[str]) -> int:
    sys.path.insert(0, "/app")  # AirGrabber's own code in the image
    try:
        print(json.dumps(LOOKS[argv[0]]()))
    except Exception as exc:  # by its kind: a message could hold a path or an address
        print(json.dumps({"error": type(exc).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
