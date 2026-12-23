"""Videos opened from Explorer's "Open with": app/local_files.py (stdlib only, so the standalone
player's host can use it without `app.services`), re-exported for the PC window."""

from __future__ import annotations

from app.local_files import (
    FINISHED_SHARE as FINISHED_SHARE,
    MIN_PLACE_MS as MIN_PLACE_MS,
    PLACES_FILE as PLACES_FILE,
    PLACES_LIMIT as PLACES_LIMIT,
    SUBTITLE_SUFFIXES as SUBTITLE_SUFFIXES,
    VIDEO_SUFFIXES as VIDEO_SUFFIXES,
    LocalPlaces as LocalPlaces,
    episode_code as episode_code,
    next_file as next_file,
    video_names as video_names,
)
