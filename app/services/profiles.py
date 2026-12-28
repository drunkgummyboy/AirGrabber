"""People ("accounts"): the family sharing one AirGrabber, each with their own followed series,
film watchlist and calendar. Everything else is shared: the settings, the folders, the torrent
program, the Downloads page and the download history, "I already have this" and the
shows' cache. The automatic downloads look after everyone's lists, whoever is selected
(app/services/auto_download.py).

`ProfileService` (`services.profiles`): the people (`people`), who is selected (`current`,
kept as the `current_profile` setting, so AirGrabber opens as the last one chosen), adding,
renaming / recolouring (`update`), removing (never the last; their followed series and watchlist
go with them, downloads stay) and switching. Listeners (`subscribe`) hear every change: PEOPLE
(someone added, renamed, recoloured, removed or given other rights) or SWITCHED (another person
selected; the watchlist in memory is theirs by then).

What each may do (app/models/rights.py) is kept here too (`rights`, `set_rights`); a new person
starts as `FAMILY`. At `load`, people from before there were rights get them: the first person and
anyone with a manager's device everything, the others what a viewer's phone could do. A device
that wasn't a manager's is marked `unpicked` then, and keeps a viewer's limits until someone picks
its person (devices.py's `rights_of`), as does one paired later without a person. Someone
always keeps the Settings right (`can_manage`), and without a window (`needs_device`) that person
has a paired device: a change that would end that raises LastManagerPerson.

Who is selected is read where a page or window loads and handed on as an id (`profile_id`) to
every per-person call, so work that finishes after a switch still belongs to the person it was
started for.

Log hygiene: people's names are never logged, only their ids.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from enum import StrEnum

from app.database import ProfileRepository
from app.i18n import N_, t
from app.models import (
    FAMILY,
    FIRST_PROFILE_ID,
    MANAGER,
    VIEWER_BEFORE,
    PairedPhone,
    Profile,
    ProfileColour,
    Rights,
)
from app.models.profiles import NAME_MAX
from app.services.settings import SettingsService
from app.services.watchlist import WatchlistService

log = logging.getLogger(__name__)


# What the desktop app on this PC was paired as before devices said so (`PairedPhone.this_pc`), in
# both languages.
THIS_PC_NAMES = ("This PC", "Deze pc")
LAST_MANAGER_PERSON_TEXT = N_(
    "Someone must be able to change Settings, people and devices, so give that right to another "
    "person first."
)
LAST_MANAGER_DEVICE_TEXT = N_(
    "This is the last device that can change Settings, people and devices, so give that right to "
    "another connected person first."
)


def can_manage(
    people: Sequence[Profile], phones: Sequence[PairedPhone], *, needs_device: bool
) -> bool:
    """Whether someone can still change Settings, people and devices: a person with the right,
    and with `needs_device` (no window) a paired device of theirs, or this PC's."""
    managers = {one.id for one in people if one.rights is not None and one.rights.settings}
    if not needs_device:
        return bool(managers)
    return any(
        phone.this_pc
        or (not phone.unpicked and phone.kind != "tv" and phone.profile_id in managers)
        for phone in phones
    )


class ProfileChange(StrEnum):
    PEOPLE = "people"  # someone was added, renamed, recoloured or removed
    SWITCHED = "switched"  # another person is selected


ProfileListener = Callable[[ProfileChange], None]


class ProfileError(ValueError):
    """A change that can't be made; `str()` says why in plain words."""


class LastManagerPerson(ProfileError):
    """The change would leave nobody who can manage (`can_manage`)."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def clean_name(name: str | None) -> str:
    """A typed name as stored: spaces at the ends dropped, inner runs of spaces made one."""
    return " ".join((name or "").split())


def name_problem(
    name: str | None, people: Iterable[Profile], *, required: bool = True, own: int | None = None
) -> str | None:
    """Why `name` (cleaned) can't be a person's name, else None: empty while `required`, longer
    than NAME_MAX, or another person's (`own`: the person being renamed) ignoring case."""
    text = clean_name(name)
    if not text:
        return t("Type a name") if required else None
    if len(text) > NAME_MAX:
        return t("Use at most {count} characters", count=NAME_MAX)
    folded = text.casefold()
    for person in people:
        if person.id != own and person.name is not None and person.name.casefold() == folded:
            return t("Someone is called {name} already", name=person.name)
    return None


def next_colour(people: Iterable[Profile]) -> ProfileColour:
    """The first swatch nobody has yet (all taken: the first)."""
    taken = {person.colour for person in people}
    return next((colour for colour in ProfileColour if colour not in taken), ProfileColour.BLUE)


class ProfileService:
    """The people and who is selected (see the module docstring). `load` once at startup
    (Services.create), before anything reads `current`."""

    def __init__(
        self,
        repository: ProfileRepository,
        settings: SettingsService,
        watchlist: WatchlistService,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        """`watchlist`: kept in memory for the selected person; loaded for whoever is switched
        to before the listeners hear it. `clock`: the current UTC instant (tests)."""
        self._repository = repository
        self._settings = settings
        self._watchlist = watchlist
        self._clock = clock
        self._people: tuple[Profile, ...] = ()
        self._listeners: list[ProfileListener] = []
        self._lock = asyncio.Lock()  # one change at a time: two quick switches stay in order
        # True where there is no window (the phone connection sets it): the last manager then
        # needs a paired device.
        self.needs_device: Callable[[], bool] = lambda: False

    # -- listeners -------------------------------------------------------------------------------

    def subscribe(self, listener: ProfileListener) -> Callable[[], None]:
        """Call `listener` after every change (PEOPLE / SWITCHED). Returns a function that
        unsubscribes it."""
        self._listeners.append(listener)
        subscribed = True

        def unsubscribe() -> None:
            nonlocal subscribed
            if subscribed:
                subscribed = False
                self._listeners.remove(listener)

        return unsubscribe

    def _notify(self, change: ProfileChange) -> None:
        for listener in list(self._listeners):
            try:
                listener(change)
            except Exception:
                log.exception("Profile listener %r failed", listener)

    # -- reading ---------------------------------------------------------------------------------

    @property
    def people(self) -> tuple[Profile, ...]:
        """Everyone, oldest first."""
        return self._people

    @property
    def current(self) -> Profile:
        """The selected person (the first one when the setting names nobody known)."""
        wanted = self._settings.current.current_profile
        for person in self._people:
            if person.id == wanted:
                return person
        if self._people:
            return self._people[0]
        # Before `load`: the person the database always has.
        return Profile(id=FIRST_PROFILE_ID, created_at=datetime(1970, 1, 1, tzinfo=UTC))

    @property
    def current_id(self) -> int:
        return self.current.id

    def get(self, profile_id: int) -> Profile | None:
        return next((person for person in self._people if person.id == profile_id), None)

    def rights(self, profile_id: int) -> Rights:
        """What a person may do; nothing for somebody who is gone."""
        person = self.get(profile_id)
        if person is None:
            return Rights()
        return person.rights if person.rights is not None else FAMILY

    def _keep_a_manager(self, after: Sequence[Profile]) -> None:
        phones = self._settings.current.phone_devices
        needs = self.needs_device()
        if can_manage(self._people, phones, needs_device=needs) and not can_manage(
            after, phones, needs_device=needs
        ):
            raise LastManagerPerson(t(LAST_MANAGER_PERSON_TEXT))

    async def load(self) -> None:
        """Read the people; a selection naming nobody (a removed person, a copied database)
        becomes the first person; the watchlist is loaded for the selected one."""
        async with self._lock:
            await self._read()

    async def reload(self) -> None:
        """Read everything again (a backup was loaded: people may have come or gone, their
        lists changed) and tell the listeners: PEOPLE, and SWITCHED when the selected person
        went (the first one is selected then)."""
        before = self.current_id
        async with self._lock:
            await self._read()
        self._notify(ProfileChange.PEOPLE)
        if self.current_id != before:
            self._notify(ProfileChange.SWITCHED)

    async def _give_rights(self) -> None:
        """People without stored rights are from before there were any (see the module
        docstring); and somebody must always be able to manage."""
        people = await self._repository.all()
        missing = [person for person in people if person.rights is None]
        if missing:
            phones = self._settings.current.phone_devices
            managing = {phone.profile_id for phone in phones if phone.manager}
            for person in missing:
                first = person.id == people[0].id
                rights = MANAGER if first or person.id in managing else VIEWER_BEFORE
                await self._repository.set_rights(person.id, rights)
            # A manager's device that is this PC's, or one that keeps a viewer's limits until
            # someone picks its person.
            marked = tuple(
                phone.model_copy(update={"unpicked": True})
                if not (phone.manager or phone.this_pc)
                else phone.model_copy(update={"this_pc": True})
                if phone.manager and phone.name in THIS_PC_NAMES
                else phone
                for phone in phones
            )
            if marked != phones:
                await self._settings.update(phone_devices=marked)
            log.info("Rights given to %d person(s) from before rights", len(missing))
            people = await self._repository.all()
        if people and not can_manage(people, (), needs_device=False):
            log.info("Nobody could manage: the first person can again")
            await self._repository.set_rights(people[0].id, MANAGER)

    async def _read(self) -> None:
        await self._give_rights()
        self._people = tuple(await self._repository.all())
        selected = self.current.id
        if selected != self._settings.current.current_profile:
            log.info("The selected person is gone: person %d is selected", selected)
            await self._settings.update(current_profile=selected)
        await self._watchlist.load(selected)

    # -- changes ---------------------------------------------------------------------------------

    async def add(self, name: str, colour: ProfileColour) -> Profile:
        """Add a person (an empty list, nothing selected yet). Raises ProfileError for a name
        that can't be one (`name_problem`)."""
        async with self._lock:
            if (problem := name_problem(name, self._people)) is not None:
                raise ProfileError(problem)
            person = await self._repository.add(clean_name(name), colour, self._clock(), FAMILY)
            self._people = tuple(await self._repository.all())
        log.info("Added person %d", person.id)
        self._notify(ProfileChange.PEOPLE)
        return person

    async def update(self, profile_id: int, *, name: str | None, colour: ProfileColour) -> Profile:
        """A person's new name and colour. An empty name (None) leaves them unnamed ("Me"),
        which only one person can be. Raises ProfileError for a name that can't be theirs or
        a person that is gone."""
        async with self._lock:
            person = self.get(profile_id)
            if person is None:
                raise ProfileError(t("That person isn't there any more"))
            text = clean_name(name) or None
            if text is None:
                if any(other.id != profile_id and other.name is None for other in self._people):
                    raise ProfileError(t("Type a name"))
            elif (problem := name_problem(text, self._people, own=profile_id)) is not None:
                raise ProfileError(problem)
            if text != person.name or colour is not person.colour:
                await self._repository.update(profile_id, name=text, colour=colour)
                self._people = tuple(await self._repository.all())
                log.info("Changed person %d's name or colour", profile_id)
                changed = True
            else:
                changed = False
            updated = self.get(profile_id) or person
        if changed:
            self._notify(ProfileChange.PEOPLE)
        return updated

    async def _forget_choices(self, profile_id: int) -> None:
        """A removed person's own choices kept in Settings: their number may be given out again."""
        current = self._settings.current
        gone = {
            name: tuple(one for one in chosen if one != profile_id)
            for name, chosen in (
                ("calendar_only_watchlist", current.calendar_only_watchlist),
                ("remove_ready_films", current.remove_ready_films),
            )
            if profile_id in chosen
        }
        if gone:
            await self._settings.update(**gone)

    async def _mirror(self, profile_id: int, settings: bool) -> None:
        """A person's devices say their Settings right themselves too (`PairedPhone.manager`,
        what an older version reads)."""
        phones = self._settings.current.phone_devices
        after = tuple(
            phone.model_copy(update={"manager": settings})
            if phone.profile_id == profile_id and not (phone.this_pc or phone.unpicked)
            else phone
            for phone in phones
        )
        if after != phones:
            await self._settings.update(phone_devices=after)

    async def set_rights(self, profile_id: int, rights: Rights) -> Profile:
        """What a person may do from now on. Raises ProfileError for a person that is gone,
        LastManagerPerson when nobody could manage any more."""
        async with self._lock:
            person = self.get(profile_id)
            if person is None:
                raise ProfileError(t("That person isn't there any more"))
            changed = person.rights != rights
            if changed:
                self._keep_a_manager(
                    [
                        one.model_copy(update={"rights": rights}) if one.id == profile_id else one
                        for one in self._people
                    ]
                )
                await self._repository.set_rights(profile_id, rights)
                self._people = tuple(await self._repository.all())
                await self._mirror(profile_id, rights.settings)
                log.info("Changed person %d's rights", profile_id)
            updated = self.get(profile_id) or person
        if changed:
            self._notify(ProfileChange.PEOPLE)
        return updated

    async def remove(self, profile_id: int) -> None:
        """Remove a person with their followed series and watchlist (downloads stay). The
        selected person's removal first switches to the first other one. Raises ProfileError
        for the last person."""
        switched = False
        async with self._lock:
            if self.get(profile_id) is None:
                return
            if len(self._people) <= 1:
                raise ProfileError(t("The last person can't be removed"))
            self._keep_a_manager([one for one in self._people if one.id != profile_id])
            if profile_id == self.current_id:
                other = next(person for person in self._people if person.id != profile_id)
                await self._select(other.id)
                switched = True
            await self._repository.remove(profile_id)
            self._people = tuple(await self._repository.all())
            await self._mirror(profile_id, False)
            await self._forget_choices(profile_id)
        log.info("Removed person %d", profile_id)
        self._notify(ProfileChange.PEOPLE)
        if switched:
            self._notify(ProfileChange.SWITCHED)

    async def switch(self, profile_id: int) -> None:
        """Select another person: saved (AirGrabber opens as them next time), their watchlist
        read, then the listeners hear SWITCHED. Selecting the selected person does nothing;
        raises ProfileError for a person that is gone."""
        async with self._lock:
            if self.get(profile_id) is None:
                raise ProfileError(t("That person isn't there any more"))
            if profile_id == self.current_id:
                return
            await self._select(profile_id)
        log.info("Switched to person %d", profile_id)
        self._notify(ProfileChange.SWITCHED)

    async def _select(self, profile_id: int) -> None:
        await self._settings.update(current_profile=profile_id)
        await self._watchlist.load(profile_id)
