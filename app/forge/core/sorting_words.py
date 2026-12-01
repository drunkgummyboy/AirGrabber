"""The words of Settings › Sorting's "Ignored" and "AirGrabber's downloads" boxes, light (only
app/i18n.py): the window's page (app/forge/ui/settings_pages.py, light at import) and the app's
boxes without the window (app/forge/core/sorting_boxes.py) say the same."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.i18n import N_

if TYPE_CHECKING:
    from app.forge.models.ignored import IgnoredPath

AIRGRABBER_TITLE = N_("AirGrabber's downloads")
AIRGRABBER_HINT = N_(
    "The folders where AirGrabber's downloads end up, as AirGrabber's settings say. AirGrabber's "
    "rule watches them; a suggested folder is only watched once you add a rule for it."
)
ADD_RULE_FOR = N_("Add a rule for this folder")
IGNORED_TITLE = N_("Ignored")
IGNORED_TEXT = N_("Files and folders Sorting leaves alone.")
NOTHING_IGNORED = N_("Nothing ignored.")
STOP_IGNORING = N_("Stop ignoring")
FOLDER_MARK = "📁"  # before an ignored folder


def ignored_text(entry: IgnoredPath) -> str:
    """An ignored entry as the list shows it: its name (the whole path is its tooltip), a folder
    with 📁 before it."""
    return f"{FOLDER_MARK}  {entry.name}" if entry.folder else entry.name
