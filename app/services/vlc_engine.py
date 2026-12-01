"""VLC's engine for AirGrabber's own player: app/vlc_lookup.py (stdlib only, so the standalone
player's host can use it without `app.services`), re-exported for the PC window."""

from __future__ import annotations

from app.vlc_lookup import (
    HEAD_BYTES as HEAD_BYTES,
    LIBVLC as LIBVLC,
    LIBVLCCORE as LIBVLCCORE,
    MACHINE_X64 as MACHINE_X64,
    Engine as Engine,
    EngineProblem as EngineProblem,
    engine_problem as engine_problem,
    find_engine as find_engine,
    pe_machine as pe_machine,
)
