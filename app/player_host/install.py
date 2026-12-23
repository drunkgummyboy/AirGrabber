"""What the standalone player's own install holds (design §6): only what its two processes import.

`PLAYER_ENTRIES` are paths relative to the folder holding `app/` (a folder entry takes all of it). The host
(`python -m app.player_host`) and the window process (`python -m app.media_player`, whose `main` imports the window
and its seams) import nothing outside it: tests/test_player_host.py checks that against what they really import.
Packages: PLAYER_PACKAGES (requirements.txt's names), plus VLC itself (64-bit).
"""

from __future__ import annotations

PLAYER_ENTRIES: tuple[str, ...] = (
    "app/__init__.py",
    "app/config.py",
    "app/i18n.py",
    "app/i18n_nl.py",
    "app/i18n_nl_forge.py",  # app.i18n's Dutch is both catalogs
    "app/identity.py",
    "app/windows_user.py",
    "app/vlc_lookup.py",
    "app/local_files.py",  # places of files from Explorer
    "app/media_protocol.py",
    "app/media_player.py",
    "app/media_player_logic.py",
    "app/media_player_window.py",
    "app/media_preview.py",
    "app/media_keys.py",
    "app/sound_device.py",
    "app/taskbar_buttons.py",
    "app/trailer_player.py",  # the work area under the pointer
    "app/models",  # the window's theme reads its enums
    "app/pack_seasons.py",  # app.models.domain's DownloadRecord reads it
    "app/player_host",
    "app/forge/__init__.py",
    "app/forge/ui/__init__.py",
    "app/forge/ui/file_drops.py",  # Explorer drops on the window
    "app/ui/__init__.py",
    "app/ui/borderless.py",
    "app/ui/branding.py",
    "app/ui/gc_guard.py",
    "app/ui/missing_control.py",
    "app/ui/palettes.py",
    "app/ui/plain_popup.py",
    "app/ui/scrollable.py",
    "app/ui/theme.py",
    "app/ui/tooltip.py",
    "app/assets/player.ico",
    "app/assets/airgrabber.ico",  # the hidden root's icon
)

PLAYER_PACKAGES: tuple[str, ...] = ("customtkinter", "Pillow", "pydantic", "httpx", "python-vlc")


def covers(entry_paths: tuple[str, ...], relative: str) -> bool:
    """`relative` (a/b/c.py, forward slashes) is one of `entry_paths` or inside a folder entry of it."""
    return any(relative == entry or relative.startswith(entry.rstrip("/") + "/") for entry in entry_paths)
