"""The Downloads page's words for a row, shared by the window (app/ui/views/downloads_view.py) and the desktop app's
Downloads page (app/services/phone/downloads_page.py, `meta` and `tried_text`), so both say the same: a grab's
"Today 14:32 · Sent to Download Station · Renamed → Series › Gold Rush › Season 17", a task's "Recognised as
Severance · 2.1 GB", "Couldn't find automatically"'s "Last searched Today 14:32". Moved here from the window's
module on 2026-11-30; no Tk."""

from __future__ import annotations

from datetime import datetime

from app.i18n import N_, month_short, number, t
from app.models import DownloadEntry, DownloadState, GrabOutcome, TaskEntry
from app.models.downloads import MovedTo
from app.services.download_status import Located

SENT_BY_TEXT = N_("sent by AirGrabber")
RECOGNISED_TEXT = N_("Recognised as {name}")
TRIED_TEXT = N_("Last searched {when}")
NO_FOLDER_TIP = N_("Choose where finished downloads end up first (Settings → Folders)")
NOT_FOUND_TIP = N_("Not found in the folder where finished downloads end up")
UNREACHABLE_TIP = N_("The folder where finished downloads end up can't be reached")


def destination_text(outcome: GrabOutcome | None, program: str) -> str:
    """Where a grab went: "Sent to Download Station", "Saved to folder", "Opened in
    qBittorrent"."""
    if outcome is GrabOutcome.SENT:
        if program:
            return t("Sent to {program}", program=program)
        return t("Sent to your torrent program")
    if outcome is GrabOutcome.SAVED:
        return t("Saved to folder")
    if outcome is GrabOutcome.OPENED:
        if program:
            return t("Opened in {program}", program=program)
        return t("Opened in your torrent program")
    return ""


def when_text(moment: datetime, now: datetime) -> str:
    """"Today 14:32", "Yesterday 09:10", "12 Oct 14:32" (with the year when not this year),
    in local time."""
    local, today = moment.astimezone(), now.astimezone()
    clock = f"{local:%H:%M}"
    days = (today.date() - local.date()).days
    if days == 0:
        return t("Today {time}", time=clock)
    if days == 1:
        return t("Yesterday {time}", time=clock)
    if local.year == today.year:
        return f"{local.day} {month_short(local)} {clock}"
    return f"{local.day} {month_short(local)} {local:%Y}"


def moved_text(moved: MovedTo | None) -> str:
    """Where MediaForge moved it: "Renamed → Series › Gold Rush › Season 17" (from the library
    folder's name on); "" when it didn't."""
    if moved is None or not moved.shown:
        return ""
    return t("Renamed → {folder}", folder=" › ".join(moved.shown))


_VIA_PROGRAM = frozenset({DownloadState.PENDING, DownloadState.NOT_FOUND})


def meta_text(entry: DownloadEntry, now: datetime, *, synced: bool = False) -> str:
    """"Today 14:32 · Sent to Download Station" (in sync, a grab in its program or waiting
    for it: "· sent by AirGrabber"), then where MediaForge moved it when it did
    (" · Renamed → Series › Gold Rush › Season 17")."""
    parts = [when_text(entry.record.downloaded_at, now)]
    if synced and (entry.task is not None or entry.state in _VIA_PROGRAM):
        parts.append(t(SENT_BY_TEXT))
    elif where := destination_text(entry.outcome, entry.program):
        parts.append(where)
    if moved := moved_text(entry.moved_to):
        parts.append(moved)
    return " · ".join(parts)


def task_meta_text(item: TaskEntry) -> str:
    """A task added in the program: "Recognised as Severance · 2.1 GB", or just "5.7 GB"."""
    parts = []
    if item.recognised is not None:
        parts.append(t(RECOGNISED_TEXT, name=item.recognised.name))
    if item.task.size:
        parts.append(size_text(item.task.size))
    return " · ".join(parts)


def size_text(size: int) -> str:
    """"12 GB", "4.5 GB", "1.2 TB" (binary units, as Windows shows them; a decimal comma in
    Dutch)."""
    gb = size / 1024**3
    if gb >= 1000:
        return f"{number(gb / 1024, '.1f')} TB"
    if gb >= 10:
        return f"{gb:.0f} GB"
    return f"{number(gb, '.1f')} GB"


def tried_text(tried_at: datetime | None, now: datetime) -> str:
    """"Couldn't find automatically"'s "Last searched Today 14:32" ("" without a search)."""
    return t(TRIED_TEXT, when=when_text(tried_at, now)) if tried_at is not None else ""


def folder_tip(located: Located) -> str:
    """Why "Open the folder" is greyed out ("" when it isn't)."""
    if located.folder is not None:
        return ""
    if located.problem == "no_folder":
        return t(NO_FOLDER_TIP)
    if located.problem == "unreachable":
        return t(UNREACHABLE_TIP)
    return t(NOT_FOUND_TIP)
