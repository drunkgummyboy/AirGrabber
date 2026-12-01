"""The Settings window's pages (app/ui/settings_dialog.py; docs/settings/2026-11-19-settings-redesign.md
§2): grouped by what the user wants to do, not by which part of the app does it.

A page is its icon, its muted line and its parts, in order (`PAGES`); the sidebar lists the pages
under their groups (`GROUPS`: Overview above the groups, without a label). A part is one block of
boxes: AirGrabber's are built by the window when it opens (it knows each by its name); `FORGE`
marks where a page's MediaForge part goes (app/forge/ui/settings_pages.py's `FORGE_PARTS`), built
at the page's first visit, Forge started then. A page with nothing to show (its service not given)
is left out, and so is a group without a page.

A page's name (`PAGE_*`) is its key everywhere (the window's `section=`, `show_section`,
`go_to_spot`, the tests) and its shown name, through t(). Itself i18n only; imported by the
window's modules (after the package check) and Settings' Overview (app/services/settings_overview.py)."""

from __future__ import annotations

# Moved to app/services/settings_registry.py (2026-11-30); the names stay here.
from app.services.settings_registry import (
    FOLDERS_SPOT as FOLDERS_SPOT,
    FORGE as FORGE,
    GROUPS as GROUPS,
    GROUP_APP as GROUP_APP,
    GROUP_DOWNLOADING as GROUP_DOWNLOADING,
    GROUP_FILES as GROUP_FILES,
    GROUP_WATCHING as GROUP_WATCHING,
    PAGES as PAGES,
    PAGE_ACCOUNTS as PAGE_ACCOUNTS,
    PAGE_AUTOMATIC as PAGE_AUTOMATIC,
    PAGE_FOLDERS as PAGE_FOLDERS,
    PAGE_LOOKS as PAGE_LOOKS,
    PAGE_NAMING as PAGE_NAMING,
    PAGE_ORDER as PAGE_ORDER,
    PAGE_OVERVIEW as PAGE_OVERVIEW,
    PAGE_PAGES as PAGE_PAGES,
    PAGE_PHONE as PAGE_PHONE,
    PAGE_PLAYING as PAGE_PLAYING,
    PAGE_PLEX as PAGE_PLEX,
    PAGE_QUALITY as PAGE_QUALITY,
    PAGE_SORTING as PAGE_SORTING,
    PAGE_SUBTITLES as PAGE_SUBTITLES,
    PAGE_TORRENT as PAGE_TORRENT,
    PAGE_UPDATES as PAGE_UPDATES,
    PAGE_WINDOWS as PAGE_WINDOWS,
    PageSpec as PageSpec,
)
