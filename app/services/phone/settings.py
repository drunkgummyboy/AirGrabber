"""The phone's Settings screen, the PC's side: `GET /v1/settings` and `PATCH /v1/settings`
(docs/companion/2026-11-21-phone-settings-contract.md; `/v1/hello` says `"settings": true`).

`phone.calendar_only_watchlist` is the choice of the phone's person (any phone, for the person it
follows): their calendar shows their watchlist films only (calendar_films.py). `phone.remove_ready_films`
is a choice of the same kind: their followed films leave their list by themselves once they are really
ready (ready_films.py; docs/companion/2026-12-28-remove-ready-films-contract.md).

`shared` is a few of AirGrabber's own `Settings` fields, by their own names: the subtitle
languages, the two "download automatically" switches, the tray menu's pause and the two
qualities, with every quality the Settings window offers (`quality_choices`, labelled in
English: the phone shows its own words). `phone` is the asking phone itself: its name, the
person whose lists it follows, the people there are, and whether it is a library manager's.

A PATCH sends any part of that. `shared` and `phone.profile_id` only from a library manager's
phone (403 `not_manager`); `phone.name` from any phone, for itself (cleaned up as Settings'
rename does, `PhoneService.change_phone`). All or nothing: every field is checked first (the
Settings model's own validators; switches strictly true / false; a quality one of
QualityProfile's values; subtitle languages a list that keeps at least one code AirGrabber
knows, unknown ones dropped as the model drops them; the pause an ISO time with a time zone or
null; a person who is there), and a bad one is 400 `bad_request` with one plain sentence, with
nothing stored. Then one `SettingsService.update` (the Settings window's own store, so an open
window shows the change at once, without its "Saved · Undo" bar) and the phone's own change.
A pause that has already ended is a resume; a longer one than the tray menu's longest is cut to
that (`longest_pause`). The answer is the whole GET body as it is afterward. Fields the phone
can't change (`quality_choices`, `profiles`, `manager`) may be sent back and change nothing; any
other field is a 400.

Logs: the phone's id and the names of the fields, never a value, a name or a language.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import ValidationError

from app.i18n import N_, Language, current_language, t
from app.models import LibraryViewChoice, PairedPhone, PlayIn, QualityProfile, Settings
from app.models.settings import (
    AUTO_WAIT_CHOICES,
    QUALITY_NAMES,
    STUCK_CHOICES,
    HearingImpaired,
)
from app.media_player_logic import language_key
from app.services.auto_pause import longest_pause
from app.services.discover_hide import (
    FILM_GENRE_CHOICES,
    SHOW_GENRE_CHOICES,
    genre_choices,
    genre_groups,
    language_choices,
)
from app.services.library_source import library_shown
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    not_manager,
)
from app.services.phone.devices import LastManager
from app.services.profiles import LAST_MANAGER_DEVICE_TEXT, ProfileService
from app.services.settings import SettingsService

log = logging.getLogger(__name__)

# The `shared` fields a phone may change: AirGrabber's own Settings fields.
SHARED_FIELDS = (
    "subtitle_languages",
    "auto_download_new_shows",
    "auto_download_new_films",
    "auto_paused_until",
    "quality_tv",
    "quality_movie",
    # Added 2026-11-30 (the parity list): Settings › Automatic's waits, the subtitles' hearing
    # impaired choice and the PC's language (applies at its next start).
    "auto_wait_hours",
    "stuck_swap_hours",
    "subtitles_hearing_impaired",
    "language",
    # Added 2026-11-30 (Player): the player's Always pick, for the standalone player host.
    "always_audio",
    "always_subtitles",
    # Added 2026-11-30 (the desktop app's Settings): Quality & sources' size limits per kind (GB,
    # null: no limit; the min and the max are checked together, as the window's box does) and
    # Playing's "Play in".
    "size_tv_min_gb",
    "size_tv_max_gb",
    "size_movie_min_gb",
    "size_movie_max_gb",
    "play_in",
    # Added 2026-12-10: the Library as "two" parts or "one" list.
    "library_view",
    # Added 2026-12-12: what the discovery lists leave out (app/services/discover_hide.py).
    "discover_hide_languages",
    "discover_hide_film_genres",
    "discover_hide_show_genres",
)
_SWITCHES = frozenset({"auto_download_new_shows", "auto_download_new_films"})
_QUALITIES = frozenset({"quality_tv", "quality_movie"})
_QUALITY_IDS = frozenset(profile.value for profile in QualityProfile)
_SHARED_SHOWN = frozenset(
    {
        "quality_choices",
        "wait_choices",
        "stuck_choices",
        "hearing_choices",
        "language_choices",
        "language_running",
        "play_in_choices",
        "library_view_choices",
        "library_view_offered",
        "discover_language_choices",
        "discover_film_genre_choices",
        "discover_show_genre_choices",
        "discover_genre_choices",
    }
)
_HOURS: dict[str, tuple[int, ...]] = {
    "auto_wait_hours": AUTO_WAIT_CHOICES,
    "stuck_swap_hours": STUCK_CHOICES,
}
_HEARING = frozenset(choice.value for choice in HearingImpaired)
_LANGUAGES = frozenset(language.value for language in Language)  # in the answer only: sent back, it changes nothing
_ALWAYS = frozenset({"always_audio", "always_subtitles"})
_SIZES = frozenset({"size_tv_min_gb", "size_tv_max_gb", "size_movie_min_gb", "size_movie_max_gb"})
_PLAY_IN = frozenset(choice.value for choice in PlayIn)
_LIBRARY_VIEWS = frozenset(choice.value for choice in LibraryViewChoice)
_CODE_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyz-_")
_HIDDEN_GENRES = frozenset({"discover_hide_film_genres", "discover_hide_show_genres"})
_MOST_HIDDEN = 100  # far more than there are to choose from
_PHONE_FIELDS = frozenset(
    {"name", "profile_id", "library_view", "calendar_only_watchlist", "remove_ready_films"}
)
# The person's own switches: Settings fields holding the ids of the people who have them on.
_PERSON_SWITCHES = ("calendar_only_watchlist", "remove_ready_films")
_PHONE_SHOWN = frozenset({"profiles", "manager", "library_view_choices"})
# A device's own "Show my library as": "pc" is the same as the PC.
_OWN_VIEWS = ("pc", *(choice.value for choice in LibraryViewChoice))

QUALITY_TEXT = N_("AirGrabber doesn't offer that quality, so choose another one.")
LANGUAGES_TEXT = N_("Choose at least one subtitle language that AirGrabber offers.")
PAUSE_TEXT = N_(
    "AirGrabber couldn't read that pause time, so try again or update the AirGrabber app."
)
PERSON_TEXT = N_("That person isn't in AirGrabber any more, so choose someone else.")
SIZE_TEXT = N_(
    "A size is a number of GB above 0, and the smallest can't be more than the largest."
)
UNUSABLE_TEXT = N_("AirGrabber couldn't use that setting, so try another one.")
ME_TEXT = N_("Me")  # the first person while they have no name (as the PC shows them)


class ChangePhone(Protocol):
    """`PhoneService.change_phone`: a phone's new name (cleaned up), person or library view."""

    def __call__(
        self,
        id: str,
        *,
        name: str | None = None,
        profile_id: int | None = None,
        library_view: str | None = None,
        keep_a_manager: bool = False,
    ) -> Awaitable[None]: ...


class _Refused(Exception):
    """A PATCH that can't be done: `reply` says why; `kind` is what the log gets."""

    def __init__(self, reply: Reply, kind: str) -> None:
        super().__init__(kind)
        self.reply = reply
        self.kind = kind


def _bad(kind: str, text: str | None = None) -> _Refused:
    reply = error_reply(400, "bad_request", t(text)) if text is not None else bad_request()
    return _Refused(reply, kind)


def _part(body: dict[str, Any], name: str, known: frozenset[str]) -> dict[str, Any]:
    """`body[name]` (a JSON object, {} when it isn't sent); a field it doesn't know is a 400."""
    part = body.get(name, {})
    if not isinstance(part, dict):
        raise _bad(f"{name} not an object")
    unknown = part.keys() - known
    if unknown:
        raise _bad(f"{len(unknown)} unknown field(s) in {name}")
    return part


def _always_ok(value: object, *, subtitles: bool) -> bool:
    """An Always pick rule as the player stores it: "" (no rule), a language code ("nl",
    "en-US", "eng"; what the player's `language_key` reads as a language) or, for subtitles
    only, "off"."""
    if not isinstance(value, str):
        return False
    code = value.strip().lower()
    if not code:
        return True
    if code == "off":
        return subtitles
    return len(code) <= 16 and set(code) <= _CODE_LETTERS and bool(language_key(code))


def _language_code(value: object) -> bool:
    return isinstance(value, str) and 2 <= len(value) <= 3 and value.isascii() and value.isalpha()


def _list_of(value: object, ok: Callable[[Any], bool]) -> bool:
    return isinstance(value, list) and len(value) <= _MOST_HIDDEN and all(map(ok, value))


def _whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class PhoneSettings:
    def __init__(
        self,
        settings: SettingsService,
        profiles: ProfileService,
        change_phone: ChangePhone,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`change_phone`: PhoneService's (a phone's name and person, as Settings changes them).
        `now`: for tests."""
        self._settings = settings
        self._profiles = profiles
        self._change_phone = change_phone
        self._now = now

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {("GET", "/v1/settings"): self._read, ("PATCH", "/v1/settings"): self._change}

    # -- the answer ------------------------------------------------------------------------------

    def _answer(self, phone: PairedPhone) -> Reply:
        current = self._settings.current
        return Reply(200, {"shared": self._shared(current), "phone": self._phone(phone)})

    def _shared(self, current: Settings) -> dict[str, Any]:
        until = current.auto_paused_until
        paused = until is not None and until > self._now()
        return {
            "subtitle_languages": list(current.subtitle_languages),
            "auto_download_new_shows": current.auto_download_new_shows,
            "auto_download_new_films": current.auto_download_new_films,
            # Local time with its offset; null when not paused (an ended pause is none).
            "auto_paused_until": (
                until.astimezone().isoformat(timespec="seconds")
                if until is not None and paused
                else None
            ),
            "quality_tv": current.quality_tv.value,
            "quality_movie": current.quality_movie.value,
            # The Settings window's menu, in its order, in English (the key is the English text).
            "quality_choices": [
                {"id": profile.value, "label": label} for profile, label in QUALITY_NAMES.items()
            ],
            # Added 2026-11-30: one of `wait_choices` (hours); `stuck_choices` (0: never swap).
            "auto_wait_hours": current.auto_wait_hours,
            "wait_choices": list(AUTO_WAIT_CHOICES),
            "stuck_swap_hours": current.stuck_swap_hours,
            "stuck_choices": list(STUCK_CHOICES),
            "subtitles_hearing_impaired": current.subtitles_hearing_impaired.value,
            "hearing_choices": [choice.value for choice in HearingImpaired],
            # The PC's language: a change applies at its next start (`language_running` now).
            "language": current.language.value,
            "language_running": current_language().value,
            "language_choices": [
                {"id": language.value, "name": language.native_name} for language in Language
            ],
            # Added 2026-11-30: the player's Always pick ("" no rule; subtitles also "off").
            "always_audio": current.always_audio,
            "always_subtitles": current.always_subtitles,
            "size_tv_min_gb": current.size_tv_min_gb,
            "size_tv_max_gb": current.size_tv_max_gb,
            "size_movie_min_gb": current.size_movie_min_gb,
            "size_movie_max_gb": current.size_movie_max_gb,
            "play_in": current.play_in.value,
            "play_in_choices": [choice.value for choice in PlayIn],
            # Added 2026-12-10: show the choice only while `library_view_offered` (both Plex
            # and the folders).
            "library_view": current.library_view.value,
            "library_view_choices": [choice.value for choice in LibraryViewChoice],
            "library_view_offered": library_shown(current) is not None,
            # Added 2026-12-12: left out of the discovery lists; the choices with their names.
            "discover_hide_languages": list(current.discover_hide_languages),
            "discover_hide_film_genres": list(current.discover_hide_film_genres),
            "discover_hide_show_genres": list(current.discover_hide_show_genres),
            "discover_language_choices": [
                {"id": code, "name": name}
                for code, name in language_choices(current.discover_hide_languages)
            ],
            "discover_film_genre_choices": [
                {"id": genre_id, "name": name}
                for genre_id, name in genre_choices(FILM_GENRE_CHOICES)
            ],
            "discover_show_genre_choices": [
                {"id": genre_id, "name": name}
                for genre_id, name in genre_choices(SHOW_GENRE_CHOICES)
            ],
            # One choice per genre for films and series together.
            "discover_genre_choices": [
                {
                    "id": group.key,
                    "name": group.name,
                    "film_genres": list(group.film_ids),
                    "show_genres": list(group.show_ids),
                }
                for group in genre_groups()
            ],
        }

    def _phone(self, phone: PairedPhone) -> dict[str, Any]:
        return {
            "name": phone.name,
            "profile_id": phone.profile_id,
            "profiles": [
                {"id": person.id, "name": person.name or t(ME_TEXT)}
                for person in self._profiles.people
            ],
            "manager": phone.manager,
            # Any phone sets its own (offered only while `shared.library_view_offered`).
            "library_view": phone.library_view.value if phone.library_view else "pc",
            # The person's, not this phone's: their calendar without the popular new films.
            "calendar_only_watchlist": phone.profile_id
            in self._settings.current.calendar_only_watchlist,
            # Added 2026-12-28: their followed films go once they are really ready (default off).
            "remove_ready_films": phone.profile_id in self._settings.current.remove_ready_films,
            "library_view_choices": list(_OWN_VIEWS),
        }

    def _as_stored(self, phone: PairedPhone) -> PairedPhone:
        """The phone as the settings hold it now (the request's copy is from before a change)."""
        return next(
            (one for one in self._settings.current.phone_devices if one.id == phone.id), phone
        )

    # -- the routes ------------------------------------------------------------------------------

    async def _read(self, request: Request) -> Reply:
        assert request.phone is not None  # the server lets only paired phones through
        return self._answer(self._as_stored(request.phone))

    async def _change(self, request: Request) -> Reply:
        phone = request.phone
        assert phone is not None  # the server lets only paired phones through
        try:
            unknown = request.body.keys() - {"shared", "phone"}
            if unknown:
                raise _bad(f"{len(unknown)} unknown field(s)")
            shared = _part(request.body, "shared", frozenset(SHARED_FIELDS) | _SHARED_SHOWN)
            own = _part(request.body, "phone", _PHONE_FIELDS | _PHONE_SHOWN)
            wanted = [name for name in SHARED_FIELDS if name in shared]
            if (wanted or "profile_id" in own) and not phone.manager:
                raise _Refused(not_manager(), "not a manager's phone")
            changes = self._checked(shared, wanted)
            name, profile_id, view = self._own_changes(own)
            switches: dict[str, bool] = {}
            for field in _PERSON_SWITCHES:
                chosen = own.get(field)
                if chosen is not None and not isinstance(chosen, bool):
                    raise _bad(f"{field} not true or false")
                if chosen is not None:
                    switches[field] = chosen
        except _Refused as refused:
            log.info("A phone's settings change was refused (%s): phone %s", refused.kind, phone.id)
            return refused.reply
        if changes:
            try:
                await self._settings.update(**changes)
            except ValidationError as exc:  # checked above; another change came in between
                log.info(
                    "A phone's settings change didn't validate: phone %s, %d error(s)",
                    phone.id,
                    exc.error_count(),
                )
                return error_reply(400, "bad_request", t(UNUSABLE_TEXT))
        if name is not None or profile_id is not None or view is not None:
            try:
                await self._change_phone(
                    phone.id,
                    name=name,
                    profile_id=profile_id,
                    library_view=view,
                    keep_a_manager=True,
                )
            except LastManager:
                log.info("A phone's person was refused (the last manager): phone %s", phone.id)
                return error_reply(409, "last_manager", t(LAST_MANAGER_DEVICE_TEXT))
        # For the person the phone followed as it asked: a body that also moves it to another
        # person and echoes the old one's switch must not give it to the new one.
        for field, chosen in switches.items():
            if await self._choose_for_person(field, phone.profile_id, chosen):
                changes[field] = chosen
        mine = (("name", name), ("profile_id", profile_id), ("library_view", view))
        fields = sorted([*changes, *(key for key, value in mine if value is not None)])
        if fields:
            log.info("Phone %s changed settings: %s", phone.id, ", ".join(fields))
        return self._answer(self._as_stored(phone))

    async def _choose_for_person(self, field: str, person: int, on: bool) -> bool:
        """Store a person's own switch (`_PERSON_SWITCHES`: "Only my watchlist", "Take films off my
        list once they are ready"); False when it was so already."""
        chosen: tuple[int, ...] = getattr(self._settings.current, field)
        if (person in chosen) is on or self._profiles.get(person) is None:
            return False
        others = [one for one in chosen if one != person]
        await self._settings.update(**{field: tuple(sorted([*others, person] if on else others))})
        return True

    # -- checking --------------------------------------------------------------------------------

    def _checked(self, shared: dict[str, Any], wanted: list[str]) -> dict[str, Any]:
        """The `shared` fields as `SettingsService.update` takes them, each checked; then all of
        them together through the Settings model, as `update` will."""
        changes: dict[str, Any] = {}
        for name in wanted:
            value = shared[name]
            if name in _SWITCHES:
                if not isinstance(value, bool):
                    raise _bad(f"{name} not true or false")
                changes[name] = value
            elif name in _QUALITIES:
                if not isinstance(value, str) or value not in _QUALITY_IDS:
                    raise _bad(f"{name} unknown", QUALITY_TEXT)
                changes[name] = QualityProfile(value)
            elif name in _HOURS:
                if not _whole_number(value) or value not in _HOURS[name]:
                    raise _bad(f"{name} not one of the choices", UNUSABLE_TEXT)
                changes[name] = value
            elif name == "subtitles_hearing_impaired":
                if not isinstance(value, str) or value not in _HEARING:
                    raise _bad(f"{name} unknown", UNUSABLE_TEXT)
                changes[name] = HearingImpaired(value)
            elif name == "language":
                if not isinstance(value, str) or value not in _LANGUAGES:
                    raise _bad(f"{name} unknown", UNUSABLE_TEXT)
                changes[name] = Language(value)
            elif name in _ALWAYS:
                if not _always_ok(value, subtitles=name == "always_subtitles"):
                    raise _bad(f"{name} not a language", UNUSABLE_TEXT)
                changes[name] = value.strip().lower()
            elif name in _SIZES:
                if value is not None and (
                    isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0
                ):
                    raise _bad(f"{name} not a size", SIZE_TEXT)
                changes[name] = value
            elif name == "play_in":
                if not isinstance(value, str) or value not in _PLAY_IN:
                    raise _bad(f"{name} unknown", UNUSABLE_TEXT)
                changes[name] = PlayIn(value)
            elif name == "library_view":
                if not isinstance(value, str) or value not in _LIBRARY_VIEWS:
                    raise _bad(f"{name} unknown", UNUSABLE_TEXT)
                changes[name] = LibraryViewChoice(value)
            elif name == "subtitle_languages":
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise _bad(f"{name} not a list of codes", LANGUAGES_TEXT)
                changes[name] = value
            elif name == "discover_hide_languages":
                if not _list_of(value, _language_code):
                    raise _bad(f"{name} not a list of codes", UNUSABLE_TEXT)
                changes[name] = value
            elif name in _HIDDEN_GENRES:
                if not _list_of(value, lambda item: _whole_number(item) and item > 0):
                    raise _bad(f"{name} not a list of ids", UNUSABLE_TEXT)
                changes[name] = value
            else:  # auto_paused_until
                changes[name] = self._pause(value)
        if not changes:
            return changes
        try:
            tried = Settings.model_validate({**self._settings.current.model_dump(), **changes})
        except ValidationError as exc:
            text = SIZE_TEXT if _SIZES & changes.keys() else UNUSABLE_TEXT
            raise _bad(f"{exc.error_count()} invalid field(s)", text) from None
        if "subtitle_languages" in changes:
            if not tried.subtitle_languages:  # none AirGrabber knows (the model drops those)
                raise _bad("no known subtitle language", LANGUAGES_TEXT)
            changes["subtitle_languages"] = tried.subtitle_languages
        for name in changes.keys() & (_HIDDEN_GENRES | {"discover_hide_languages"}):
            changes[name] = getattr(tried, name)  # as the model tidies them
        return changes

    def _pause(self, value: object) -> datetime | None:
        """When the pause ends (UTC), or None to resume: an ISO time with a time zone (one in
        the past resumes; a later one than the tray menu's longest is cut to that), or null."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise _bad("auto_paused_until not a time", PAUSE_TEXT)
        try:
            until = datetime.fromisoformat(value)
        except ValueError:
            raise _bad("auto_paused_until not a time", PAUSE_TEXT) from None
        if until.utcoffset() is None:
            raise _bad("auto_paused_until without a time zone", PAUSE_TEXT)
        now = self._now()
        if until <= now:
            return None
        return min(until, longest_pause(now)).astimezone(UTC)

    def _own_changes(self, own: dict[str, Any]) -> tuple[str | None, int | None, str | None]:
        """The phone's new name, person and library view (None: as it is)."""
        name = own.get("name")
        if name is not None and not isinstance(name, str):
            raise _bad("name not a text")
        profile_id = own.get("profile_id")
        if profile_id is not None:
            if not _whole_number(profile_id):
                raise _bad("profile_id not a number")
            if self._profiles.get(profile_id) is None:
                raise _bad("profile_id unknown", PERSON_TEXT)
        view = own.get("library_view")
        if view is not None and (not isinstance(view, str) or view not in _OWN_VIEWS):
            raise _bad("library_view unknown", UNUSABLE_TEXT)
        return name, profile_id, view
