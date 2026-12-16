"""`python -m app.player_host --server https://host:port --fingerprint <sha256> [--language nl]` (design §2), or
`python -m app.player_host --file PATH [--language nl]` (Explorer's "Open with": no server, no pipes), or
`python -m app.player_host --forge [--confirm] [--preset P] FILE… [--language nl]` (Explorer's MediaForge menu: the files
handed to the desktop app, handover.py).

The desktop app starts it with stdin / stdout piped (control.py): the first line is the device token, then `play` /
`close` lines; stdin's end closes the window. The host says `ready` once the server's certificate is the pinned one
and the VLC engine is there, `closed` when it ends. Its data folder (the window's size and place, the log) is
`%LOCALAPPDATA%\\AirGrabber Player` unless AIRGRABBER_DATA_DIR says otherwise; the player's process inherits it.

One thread reads stdin (a pipe asyncio can't read on Windows) and hands each line to the loop with
`call_soon_threadsafe`; everything else runs on the loop.

With `--file` the host plays that file (its place kept in the data folder, `LocalPlaces`) and ends when the window
closes; nothing is read from stdin or written to stdout. Without VLC it says so in a Windows message box.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import threading
from collections.abc import Callable, Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TextIO

from app.config import DATA_DIR_ENV
from app.i18n import N_, set_language, t
from app.identity import NAMES, PLAYER_FULL_NAME, PLAYER_NAME
from app.local_files import PLACES_FILE, LocalPlaces
from app.player_host import handover, running
from app.player_host.file_subtitles import FileSubtitles
from app.player_host.client import NoServer, PlayServer, ServerProblem, pinned_context
from app.player_host.control import CloseLine, PlayLine, TokenLine, event_line, read_control
from app.player_host.host import StandaloneHost, problem_text
from app.vlc_lookup import find_engine

log = logging.getLogger("app.player_host")

DATA_FOLDER = f"{NAMES.folder} Player"
LOG_FILE = "player.log"
EXIT_DONE = 0
EXIT_USAGE = 3
EXIT_NOT_READY = 5  # no token, the wrong server, no engine

NO_ENGINE_TEXT = N_("{player} needs VLC installed (64-bit).")  # {player}: PLAYER_NAME, "Beam"
_MB_ICONINFORMATION = 0x40


def parse(argv: Sequence[str]) -> argparse.Namespace | None:
    """The options: `--file`, or both `--server` and `--fingerprint`; None when they aren't."""
    parser = argparse.ArgumentParser(prog="app.player_host", add_help=False)
    parser.add_argument("--server")
    parser.add_argument("--fingerprint")
    parser.add_argument("--file")
    parser.add_argument("--forge", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--preset")
    parser.add_argument("--language", default="en")
    parser.add_argument("files", nargs="*")
    try:
        options = parser.parse_args(list(argv))
    except SystemExit:
        return None
    if options.forge:
        return options if options.files and not options.file else None
    if options.files:
        return None
    if options.file:
        return options
    return options if options.server and options.fingerprint else None


def message_box(text: str) -> None:
    """A Windows message box with `text` (a file from Explorer has no desktop app to say it); nothing elsewhere."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.user32.MessageBoxW(None, text, PLAYER_FULL_NAME, _MB_ICONINFORMATION)  # seen from outside
    except (AttributeError, OSError):
        pass


def data_folder() -> Path:
    """The player's own data folder (set in the environment, so the player's process uses it too)."""
    if override := os.environ.get(DATA_DIR_ENV):
        return Path(override)
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    folder = base / DATA_FOLDER
    os.environ[DATA_DIR_ENV] = str(folder)
    return folder


def start_logging(folder: Path) -> None:
    logs = folder / "logs"
    try:
        logs.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            logs / LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore"):  # their lines hold URLs
        logging.getLogger(noisy).setLevel(logging.WARNING)


def output(stream: TextIO | None) -> Callable[..., None]:
    """emit(kind, **fields): a line for the desktop app (nothing when stdout is gone)."""

    def emit(kind: str, **fields: Any) -> None:
        if stream is None:
            return
        try:
            stream.write(event_line(kind, **fields) + "\n")
            stream.flush()
        except (OSError, ValueError):
            pass

    return emit


def read_lines(stdin: Any, loop: asyncio.AbstractEventLoop, lines: asyncio.Queue[str | None]) -> None:
    """The stdin thread: each line to the loop, then None at its end."""
    try:
        for raw in stdin:
            loop.call_soon_threadsafe(lines.put_nowait, raw.decode("ascii", "replace").strip())
    except (OSError, ValueError):
        pass
    finally:
        try:
            loop.call_soon_threadsafe(lines.put_nowait, None)
        except RuntimeError:  # the loop has closed
            pass


async def run(
    options: argparse.Namespace,
    lines: asyncio.Queue[str | None],
    emit: Callable[..., None],
    *,
    find: Callable[[], Any] = find_engine,
    make_server: Callable[..., Any] = PlayServer,
    pin: Callable[..., Any] = pinned_context,
    host_options: dict[str, Any] | None = None,
) -> int:
    first = await lines.get()
    token = read_control(first) if first is not None else None
    if not isinstance(token, TokenLine):
        log.warning("The player host got no token")
        emit("closed")
        return EXIT_NOT_READY
    try:
        context = await pin(options.server, options.fingerprint)
    except ServerProblem as problem:
        log.warning("The player host can't use the server (%s)", problem.kind)
        emit("problem", text=problem_text(problem))
        emit("closed")
        return EXIT_NOT_READY
    engine = await asyncio.to_thread(find)
    if engine is None:
        log.info("The player host found no VLC engine")
        emit("problem", text=t(NO_ENGINE_TEXT, player=PLAYER_NAME))
        emit("closed")
        return EXIT_NOT_READY
    server = make_server(options.server, token.token, verify=context)
    host = StandaloneHost(server, engine.folder, emit=emit, **(host_options or {}))
    emit("ready")
    reading = asyncio.create_task(lines.get())
    idle = asyncio.create_task(host.idle.wait())
    try:
        while True:
            done, _ = await asyncio.wait({reading, idle}, return_when=asyncio.FIRST_COMPLETED)
            if idle in done:
                break
            line = reading.result()
            if line is None:
                break
            control = read_control(line)
            if isinstance(control, PlayLine):
                host.play(control.key, ask_resume=control.ask_resume)
            elif isinstance(control, CloseLine):
                host.close()
            reading = asyncio.create_task(lines.get())
    finally:
        reading.cancel()
        idle.cancel()
        await host.aclose()
        await host.settled()
        await server.aclose()
        emit("closed")
    return EXIT_DONE


async def run_file(
    path: str,
    *,
    find: Callable[[], Any] = find_engine,
    tell: Callable[[str], None] = message_box,
    host_options: dict[str, Any] | None = None,
) -> int:
    """Explorer's "Open with": play `path` without a server; end when the window closes."""
    engine = await asyncio.to_thread(find)
    if engine is None:
        log.info("The player host found no VLC engine")
        await asyncio.to_thread(tell, t(NO_ENGINE_TEXT, player=PLAYER_NAME))
        return EXIT_NOT_READY
    said: list[str] = []
    host = StandaloneHost(
        NoServer(), engine.folder, emit=lambda kind, **fields: said.append(fields.get("text", "")),
        **(host_options or {}),
    )
    host.play_file(path)
    try:
        await host.idle.wait()
    finally:
        await host.aclose()
        await host.settled()
    for text in said:  # what no window was open to show ("That video isn't there any more.")
        if text:
            await asyncio.to_thread(tell, text)
    return EXIT_DONE


def main(argv: Sequence[str] | None = None) -> int:
    options = parse(sys.argv[1:] if argv is None else argv)
    if options is None:
        return EXIT_USAGE
    set_language(options.language if options.language in ("en", "nl") else "en")
    folder = data_folder()
    start_logging(folder)
    if options.forge:  # only hands over: no player, no mutex
        request = handover.request_from(options.files, confirm=options.confirm, preset=options.preset)
        return handover.hand_over(request)
    running.hold()  # an update waits while it runs (Windows lets go when the process ends)
    places: dict[str, Any] = {"places": LocalPlaces(folder / PLACES_FILE), "file_subtitles": FileSubtitles()}
    if options.file:
        log.info("The player host opens a file from Explorer")
        return asyncio.run(run_file(options.file, host_options=places))
    emit = output(sys.stdout)

    async def start() -> int:
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue[str | None] = asyncio.Queue()
        threading.Thread(
            target=read_lines, args=(sys.stdin.buffer, loop, lines), name="player host stdin", daemon=True
        ).start()
        return await run(options, lines, emit, host_options=places)

    return asyncio.run(start())


if __name__ == "__main__":
    sys.exit(main())
