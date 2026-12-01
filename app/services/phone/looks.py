"""The window's look and page choices, shared with the desktop app (contract
docs/companion/2026-11-30-old-window-contract.md, part 4; hello's `"looks": true`), so the window and the desktop
always show the same: AirGrabber's own `Settings` fields, by their own names (LOOK_FIELDS).

- `GET /v1/looks`: `{"looks": {...}, "choices": {...}}`, each field as stored, and the values each choice field
  takes (its enum's).
- `PATCH /v1/looks` `{"looks": {...}}`: any of them, from a library manager's device (403 `not_manager`), as
  `/v1/settings`' shared fields. All or nothing: a switch strictly true / false, `weeks_to_show` a whole 1–5, a
  choice one of its values (an unknown one is never quietly turned into the default); a bad one is 400
  `bad_request` with nothing stored. Then one `SettingsService.update` (the Settings window's own store: an open
  window follows at once). The answer is the GET body as it is afterward.
- The notice `looks_changed` (no values) when any of them changes, from the window, a device or anywhere
  (`looks_notices`).

Logs: the device's id and the names of the fields, never a value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum
from typing import Any

from pydantic import ValidationError

from app.i18n import N_, t
from app.models import Settings
from app.models.settings import (
    Accent,
    CalendarLayout,
    CardSize,
    InfoLayout,
    TextSize,
    ThemeMode,
    TrackedFilter,
    TrackedSort,
    Weekday,
)
from app.services.phone.server import Handler, Reply, Request, error_reply, manager_only
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

# The choice fields and their values.
CHOICES: dict[str, type[StrEnum]] = {
    "calendar_layout": CalendarLayout,
    "first_day": Weekday,
    "card_size": CardSize,
    "theme_mode": ThemeMode,
    "accent": Accent,
    "text_size": TextSize,
    "info_layout": InfoLayout,
    "tracked_sort": TrackedSort,
    "tracked_filter": TrackedFilter,
}
SWITCHES = (
    "show_suggestions",
    "spotlight_shown",
    "spotlight_motion",
    "hide_owned_discover",  # Discover's "Hide shows I follow"
    "hide_owned_movies",  # Movies' "Hide what I already have"
)
WEEKS = "weeks_to_show"
LOOK_FIELDS = (*CHOICES, WEEKS, *SWITCHES)

UNUSABLE_TEXT = N_("AirGrabber can't use that choice, so pick another.")


class _Bad(Exception):
    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


def looks_of(settings: Settings) -> dict[str, Any]:
    stored = settings.model_dump(mode="json")
    return {name: stored[name] for name in LOOK_FIELDS}


def looks_notices(post: Callable[[], object], initial: Settings) -> Callable[[Settings], None]:
    """A SettingsService listener that `post`s when any look field changed (from `initial` on)."""
    last = [looks_of(initial)]

    def heard(settings: Settings) -> None:
        now = looks_of(settings)
        if now != last[0]:
            last[0] = now
            post()

    return heard


def checked(body: dict[str, Any], current: Settings) -> dict[str, Any]:
    """The changes as `SettingsService.update` takes them; raises _Bad."""
    unknown = body.keys() - set(LOOK_FIELDS)
    if unknown:
        raise _Bad(f"{len(unknown)} unknown field(s)")
    changes: dict[str, Any] = {}
    for name, value in body.items():
        if name in SWITCHES:
            if not isinstance(value, bool):
                raise _Bad(f"{name} not true or false")
        elif name == WEEKS:
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
                raise _Bad(f"{name} not 1 to 5")
        else:
            kind = CHOICES[name]
            if not isinstance(value, str) or value not in {one.value for one in kind}:
                raise _Bad(f"{name} unknown")
            value = kind(value)
        changes[name] = value
    try:
        Settings.model_validate({**current.model_dump(), **changes})
    except ValidationError as exc:
        raise _Bad(f"{exc.error_count()} invalid field(s)") from None
    return changes


class PhoneLooks:
    def __init__(self, settings: SettingsService) -> None:
        self._settings = settings

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/looks"): self._read,
            ("PATCH", "/v1/looks"): manager_only(self._change),
        }

    def _answer(self) -> Reply:
        choices = {name: [one.value for one in kind] for name, kind in CHOICES.items()}
        return Reply(200, {"looks": looks_of(self._settings.current), "choices": choices})

    async def _read(self, request: Request) -> Reply:
        return self._answer()

    async def _change(self, request: Request) -> Reply:
        device = request.phone.id if request.phone is not None else "?"
        body = request.body.get("looks")
        try:
            if not isinstance(body, dict) or request.body.keys() - {"looks", "choices"}:
                raise _Bad("not a looks object")
            changes = checked(body, self._settings.current)
            if changes:
                await self._settings.update(**changes)
        except (_Bad, ValidationError) as exc:
            why = exc.why if isinstance(exc, _Bad) else "didn't validate"
            log.info("A device's looks change was refused (%s): device %s", why, device)
            return error_reply(400, "bad_request", t(UNUSABLE_TEXT))
        if changes:
            log.info("Device %s changed the looks: %s", device, ", ".join(sorted(changes)))
        return self._answer()
