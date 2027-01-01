"""Send to the TV app (docs/companion/2026-12-30-send-to-tv-contract.md; hello's `tv_orders`): a phone or tablet at home
tells a TV that has the AirGrabber app to play a film or episode, as the person who sent it.

- `GET /v1/tvs`: the TVs of ours (a paired device of kind `tv` that said `X-Companion-Can: tv-orders`), each `open` (its app waits on
  `/v1/events` now or asked something in the last OPEN_FOR_S) or `closed`, `linked` (the PC can open the app by itself: tv_link),
  `can_link` (the asker may link and this PC can) and what it `playing`.
- `POST /v1/tvs/{id}/play {key, from_start?, instead?}`: the same video checks as `GET /v1/play/{key}`, made for the **sender's**
  person, before anything reaches the TV; 409 `tv_busy` (with `title`) while the TV app plays something else (paused counts) unless
  `instead`; 409 `tv_closed` (with `can_link`) while the app is closed and can't be opened; else 202 `{order, state}`.
- `GET /v1/tvs/orders/{order}` (the sender only): `opening` | `waiting` | `taken` | `playing` | `failed` (+ `why`). `playing` only after a
  progress report of that TV for that video says it plays (`progress`, told by play.py), never on the TV's word that it took the
  order. An order lives ORDER_WAIT_S until it is taken, then PLAY_WAIT_S until it plays; after that it says `failed` / `no_answer`
  by itself, so none ever hangs. One order per TV: a newer one replaces the one before (which says `failed` / `no_answer`
  unless it already plays). In memory only.
- For the TV app: notice `tv_order` (to that device only, with nothing in it), `POST /v1/tv/order/take` (the order, once; 204 when
  there is none) and `POST /v1/tv/order/{order}/failed` (the sender then hears `cannot_play`).
- Linking (the Settings right, at home): `POST /v1/tvs/{id}/link/start` (the TV shows a code), `…/link/finish {code}`,
  `DELETE …/link`. What a link is, is tv_link/service.py's; what is kept is the TV's certificate's fingerprint with the device.

Where it asked from: the TV app's own TCP peer, kept (home addresses only) with the device, is the only address the link ever
connects to. Never logged: an address, a name, a title, a key, a code; the log gets states and counts.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

from app.i18n import N_, t
from app.models import PairedPhone
from app.services.folder_library.playing import canonical_item
from app.services.phone.now_playing import NowPlaying
from app.services.phone.proxy_line import is_tailnet_address
from app.services.phone.server import (
    TV_ORDERS,
    Handler,
    Reply,
    Request,
    bad_request,
    error_reply,
    is_home_address,
    not_allowed,
    not_manager,
    says,
)
from app.services.profiles import ProfileService
from app.services.tv_link.service import LinkLost, Unavailable, Unreachable, WrongCode

log = logging.getLogger(__name__)

OPEN_FOR_S = 20.0  # an app that asked something this recently is open
ORDER_WAIT_S = 60.0  # an order the TV app doesn't take ends this long after it was sent
PLAY_WAIT_S = 60.0  # an order that is taken but doesn't play ends this long after it was taken
LINK_START_S = 120  # what `link/start` says a started link lasts (tv_link.service.LIFETIME_S)
NUDGE_S = 5.0  # a linked TV's order that is still waiting this long gets the app opened through the link, once
KEEP_S = 600.0  # an ended order can be asked about this long
MOST_ORDERS = 100
_MOST_KEY = 200
_ID = 64

NO_TV_TEXT = N_("AirGrabber doesn't know that TV any more, so look at the list of TVs again.")
HOME_ONLY_TEXT = N_("Sending to a TV only works at home.")
BUSY_TEXT = N_("The TV is playing something else, so choose to play this instead, or leave it.")
CLOSED_TEXT = N_("Open AirGrabber on the TV first, then try again.")
UNREACHABLE_TEXT = N_("The TV didn't answer, so check that it is on and on the same network, then try again.")
WRONG_CODE_TEXT = N_("That code didn't work, so start again to get a new one from the TV.")
NO_LINK_TEXT = N_("This PC can't link to a TV, because a part AirGrabber needs for it isn't installed.")

Check = Callable[[Request], Awaitable["tuple[str, str, str, int | None] | Reply"]]
"""`PhonePlay.can_play`: a play request's (canonical key, title, kind, TMDB id), or the answer `GET /v1/play/{key}` would give."""


class TvLinkPort(Protocol):
    """What this page needs of tv_link.service.TvLink."""

    @property
    def available(self) -> bool: ...

    async def start(self, tv_id: str, address: str) -> None: ...

    async def finish(self, tv_id: str, code: str) -> str: ...

    async def cancel(self, tv_id: str) -> None: ...

    async def open(self, address: str, pin: str) -> None: ...


class TvDevices(Protocol):
    """What this page needs of PhoneService."""

    def phones(self) -> tuple[PairedPhone, ...]: ...

    async def remember_tv(self, id: str, *, address: str | None) -> None: ...

    async def set_tv_pin(self, id: str, pin: str | None) -> bool: ...


def canonical_key(key: str) -> str | None:
    """A play key as the progress reports name it (a Plex ratingKey as it is, a folder video's item in its one spelling)."""
    if key.startswith("plex:"):
        return key
    return canonical_item(key)


@dataclass(slots=True)
class _Order:
    id: str
    tv_id: str
    sender_id: str
    person: int
    person_name: str
    key: str
    title: str
    kind: str
    tmdb_id: int | None
    from_start: bool
    created: float
    state: str = "waiting"  # opening | waiting | taken | playing | failed
    why: str | None = None
    taken_at: float = 0.0
    nudged: bool = False  # the app was opened through the link for this order already (once per order)


class TvOrders:
    def __init__(
        self,
        profiles: ProfileService,
        playing: NowPlaying,
        check: Check,
        link: TvLinkPort,
        post: Callable[[str], object],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`check`: `PhonePlay.can_play`. `link`: tv_link.service.TvLink. `post(device_id)`: the `tv_order` notice, for that
        device only (Notices.post_tv_order). `clock`: tests' own."""
        self._profiles = profiles
        self._playing = playing
        self._check = check
        self._link = link
        self._post = post
        self._clock = clock
        self.devices: TvDevices | None = None  # set once the phone service exists (`attach`)
        self._orders: dict[str, _Order] = {}
        self._current: dict[str, str] = {}  # a TV's device id -> the order it holds
        self._asked: dict[str, float] = {}  # a TV app's last request (this run), by device id
        self._waiting: dict[str, int] = {}  # a TV app's `/v1/events` requests waiting now
        self._lost: set[str] = set()  # TVs whose link failed this run (their certificate differs, or they refuse our key)
        self._opening: dict[str, asyncio.Task[None]] = {}
        self._nudges: dict[str, asyncio.Task[None]] = {}  # a waiting order's wait before the app is opened for it

    def attach(self, devices: TvDevices) -> None:
        self.devices = devices

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("GET", "/v1/tvs"): self._list,
            ("POST", "/v1/tvs/{id}/play"): self._play,
            ("GET", "/v1/tvs/orders/{order}"): self._order,
            ("POST", "/v1/tvs/{id}/link/start"): self._link_start,
            ("POST", "/v1/tvs/{id}/link/finish"): self._link_finish,
            ("DELETE", "/v1/tvs/{id}/link"): self._link_delete,
            ("POST", "/v1/tv/order/take"): self._take,
            ("POST", "/v1/tv/order/{order}/failed"): self._failed,
        }

    async def aclose(self) -> None:
        tasks = [*self._opening.values(), *self._nudges.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._opening.clear()
        self._nudges.clear()

    # -- who is there ------------------------------------------------------------------------------

    async def heard(self, phone: PairedPhone, headers: Mapping[str, str], peer: str) -> None:
        """Every request of a paired device (PhoneServer's `heard`): a TV app that says `tv-orders` is there, and where it asked from
        (a home address) is kept with it, once, when that changes."""
        if phone.kind != "tv" or phone.this_pc or not says(headers, TV_ORDERS):
            return
        self._asked[phone.id] = self._clock()
        address = peer if is_home_address(peer) and not is_tailnet_address(peer) else None
        if self.devices is not None and (not phone.tv_orders or (address is not None and address != phone.tv_address)):
            await self.devices.remember_tv(phone.id, address=address)

    def watching(self, request: Request, on: bool) -> None:
        """A TV app started (`on`) or stopped waiting on `/v1/events` (Notices' `watching`): waiting is being open."""
        phone = request.phone
        if phone is None or phone.kind != "tv" or not says(request.headers, TV_ORDERS):
            return
        count = self._waiting.get(phone.id, 0) + (1 if on else -1)
        if count > 0:
            self._waiting[phone.id] = count
        else:
            self._waiting.pop(phone.id, None)
        if not on:
            self._asked[phone.id] = self._clock()

    def is_open(self, tv_id: str) -> bool:
        if self._waiting.get(tv_id, 0) > 0:
            return True
        asked = self._asked.get(tv_id)
        return asked is not None and self._clock() - asked <= OPEN_FOR_S

    def _tv(self, tv_id: str) -> PairedPhone | None:
        """The device `tv_id` if it is a TV of ours: kind `tv`, said `tv-orders` once, a person picked for it."""
        if self.devices is None:
            return None
        return next(
            (
                phone
                for phone in self.devices.phones()
                if phone.id == tv_id and phone.kind == "tv" and phone.tv_orders and not phone.this_pc and not phone.unpicked
            ),
            None,
        )

    def _linked(self, tv: PairedPhone) -> bool:
        return tv.tv_pin is not None and tv.tv_address is not None and tv.id not in self._lost and self._link.available

    # -- GET /v1/tvs -------------------------------------------------------------------------------

    async def _list(self, request: Request) -> Reply:
        if _away(request):
            return _home_only()
        may_link = request.allowed.settings and self._link.available
        notes = {note.device_id: note for note in self._playing.app_items()}
        tvs: list[dict[str, Any]] = []
        phones = self.devices.phones() if self.devices is not None else ()
        for tv in sorted(phones, key=lambda one: (one.name.casefold(), one.id)):
            if self._tv(tv.id) is None or (request.phone is not None and tv.id == request.phone.id):
                continue
            open_now = self.is_open(tv.id)
            note = notes.get(tv.id) if open_now else None
            tvs.append(
                {
                    "id": tv.id,
                    "name": tv.name,
                    "state": "open" if open_now else "closed",
                    "linked": self._linked(tv),
                    "can_link": bool(may_link and tv.tv_address is not None),
                    "playing": {"title": note.title} if note is not None else None,
                }
            )
        return Reply(200, {"tvs": tvs})

    # -- POST /v1/tvs/{id}/play --------------------------------------------------------------------

    async def _play(self, request: Request) -> Reply:
        sender = request.phone
        if sender is None:
            return not_allowed()
        if _away(request):
            return _home_only()
        tv = self._tv(request.query.get("id", ""))
        if tv is None or tv.id == sender.id:
            return _no_tv()
        if sender.unpicked:  # nobody picked the person this device follows: the TV couldn't play as them
            return not_allowed()
        body = request.body
        key, from_start, instead = body.get("key"), body.get("from_start", False), body.get("instead", False)
        if (
            not isinstance(key, str)
            or not key.strip()
            or len(key) > _MOST_KEY
            or not isinstance(from_start, bool)
            or not isinstance(instead, bool)
        ):
            return bad_request()
        checked = await self._check(
            Request("GET", "/v1/play/{key}", {"key": key.strip()}, {}, sender, request.headers,
                    request.local_address, request.peer_address, request.rights)
        )
        if isinstance(checked, Reply):
            return checked
        canonical, title, kind, tmdb_id = checked
        now = self._clock()
        self._prune(now)
        open_now = self.is_open(tv.id)
        if open_now and not instead:
            note = next((one for one in self._playing.app_items() if one.device_id == tv.id), None)
            if note is not None and canonical_key(note.key) != canonical:
                reply = error_reply(409, "tv_busy", t(BUSY_TEXT))
                return Reply(reply.status, {**reply.body, "title": note.title})
        linked = self._linked(tv)
        if not open_now and not linked:
            reply = error_reply(409, "tv_closed", t(CLOSED_TEXT))
            can_link = bool(request.allowed.settings and self._link.available and tv.tv_address is not None)
            return Reply(reply.status, {**reply.body, "can_link": can_link})
        person = self._profiles.get(sender.profile_id)
        order = _Order(
            id=secrets.token_urlsafe(12),
            tv_id=tv.id,
            sender_id=sender.id,
            person=sender.profile_id,
            person_name=(person.name if person is not None else None) or "",
            key=canonical,
            title=title,
            kind=kind,
            tmdb_id=tmdb_id,
            from_start=from_start,
            created=now,
            state="waiting" if open_now else "opening",
        )
        self._replace(tv.id, order)
        self._post(tv.id)
        if order.state == "opening":
            order.nudged = True  # opened for it right now: that is its one opening
            self._open(tv, order)
        elif linked:
            self._nudge_later(tv.id, order)
        log.info("TV order: sent (%s)", order.state)
        return Reply(202, {"order": order.id, "state": order.state})

    def _replace(self, tv_id: str, order: _Order) -> None:
        """`order` is the TV's now; the one before it, if it hadn't played yet, has ended."""
        nudge = self._nudges.pop(tv_id, None)
        if nudge is not None:
            nudge.cancel()
        before = self._orders.get(self._current.get(tv_id, ""))
        if before is not None and before.state in ("opening", "waiting", "taken"):
            self._fail(before, "no_answer")
        self._orders[order.id] = order
        self._current[tv_id] = order.id

    def _prune(self, now: float) -> None:
        for order_id in [
            one.id for one in self._orders.values()
            if one.state in ("failed", "playing") and now - one.created > KEEP_S
        ]:
            self._orders.pop(order_id, None)
        while len(self._orders) > MOST_ORDERS:
            oldest = min(self._orders.values(), key=lambda one: one.created)
            self._orders.pop(oldest.id, None)
            if self._current.get(oldest.tv_id) == oldest.id:
                del self._current[oldest.tv_id]

    def _fail(self, order: _Order, why: str) -> None:
        if order.state != "failed":
            log.info("TV order: failed (%s)", why)
        order.state = "failed"
        order.why = why

    # -- opening a closed app ----------------------------------------------------------------------

    def _open(self, tv: PairedPhone, order: _Order) -> None:
        if tv.id in self._opening and not self._opening[tv.id].done():
            return  # the app is on its way already: the newest order is taken when it arrives
        task = asyncio.get_running_loop().create_task(self._open_task(tv), name="tv-open")
        self._opening[tv.id] = task
        task.add_done_callback(partial(self._opened, tv.id))

    def _opened(self, tv_id: str, done: asyncio.Task[None]) -> None:
        if self._opening.get(tv_id) is done:
            del self._opening[tv_id]

    async def _try_open(self, tv: PairedPhone) -> str | None:
        """Open the TV app through the link: None when it was brought up, else why not (`link_lost` / `no_answer`)."""
        assert tv.tv_address is not None and tv.tv_pin is not None
        try:
            await self._link.open(tv.tv_address, tv.tv_pin)
        except LinkLost:
            self._lost.add(tv.id)
            return "link_lost"
        except Unavailable:
            return "link_lost"
        except Unreachable:
            return "no_answer"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - an order never hangs on it
            log.warning("TV order: opening failed (%s)", type(exc).__name__)
            return "no_answer"
        return None

    def _nudge_later(self, tv_id: str, order: _Order) -> None:
        """A linked TV's order that waits: if the TV app doesn't take it in NUDGE_S, it may be gone though it looked open (Home was
        pressed; a long-poll that died unheard): open it through the link as for a closed one."""
        task = asyncio.get_running_loop().create_task(self._nudge(tv_id, order.id), name="tv-nudge")
        self._nudges[tv_id] = task
        task.add_done_callback(partial(self._nudged, tv_id))

    def _nudged(self, tv_id: str, done: asyncio.Task[None]) -> None:
        if self._nudges.get(tv_id) is done:
            del self._nudges[tv_id]

    async def _nudge(self, tv_id: str, order_id: str) -> None:
        await asyncio.sleep(NUDGE_S)
        order = self._orders.get(order_id)
        tv = self._tv(tv_id)
        if order is None or tv is None or order.state != "waiting" or order.nudged or not self._linked(tv):
            return
        order.nudged = True
        order.state = "opening"  # what the phone sees while the app is being brought up
        why = await self._try_open(tv)
        if order.state != "opening":
            return  # the app took it meanwhile (or the order ended)
        order.state = "waiting"  # the app may still be there: the order keeps its minute whatever the link said
        if why is None:
            log.info("TV order: the app was opened again")
        else:
            log.info("TV order: opening again failed (%s)", why)

    async def _open_task(self, tv: PairedPhone) -> None:
        why = await self._try_open(tv)
        current = self._orders.get(self._current.get(tv.id, ""))
        if current is None or current.state != "opening":
            return
        if why is None:
            current.state = "waiting"
            log.info("TV order: the app was opened")
        else:
            self._fail(current, why)

    # -- GET /v1/tvs/orders/{order} ----------------------------------------------------------------

    def _fresh(self, order: _Order) -> _Order:
        now = self._clock()
        if order.state in ("opening", "waiting") and now - order.created > ORDER_WAIT_S:
            self._fail(order, "no_answer")
        elif order.state == "taken" and now - order.taken_at > PLAY_WAIT_S:
            self._fail(order, "no_answer")
        return order

    async def _order(self, request: Request) -> Reply:
        order = self._orders.get(request.query.get("order", ""))
        if order is None or request.phone is None or order.sender_id != request.phone.id:
            return _no_tv()
        order = self._fresh(order)
        body: dict[str, Any] = {"state": order.state}
        if order.why is not None:
            body["why"] = order.why
        return Reply(200, body)

    # -- for the TV app ----------------------------------------------------------------------------

    async def _take(self, request: Request) -> Reply:
        tv = request.phone
        if tv is None or tv.kind != "tv":
            return not_allowed()
        order = self._orders.get(self._current.get(tv.id, ""))
        if order is None:
            return Reply(204, {})
        order = self._fresh(order)
        if order.state not in ("opening", "waiting"):
            return Reply(204, {})
        order.state = "taken"
        order.taken_at = self._clock()
        log.info("TV order: taken")
        return Reply(
            200,
            {
                "order": order.id,
                "key": order.key,
                "title": order.title,
                "kind": order.kind,
                "tmdb_id": order.tmdb_id,
                "from_start": order.from_start,
                "person": order.person,
                "sent_by": order.person_name,
            },
        )

    async def _failed(self, request: Request) -> Reply:
        tv = request.phone
        if tv is None or tv.kind != "tv":
            return not_allowed()
        order = self._orders.get(request.query.get("order", ""))
        if order is None or order.tv_id != tv.id:
            return _no_tv()
        if order.state in ("opening", "waiting", "taken"):
            self._fail(order, "cannot_play")
        return Reply(204, {})

    def progress(self, phone: PairedPhone | None, key: str, state: str) -> None:
        """A progress report of a TV app (play.py): that the video of its taken order plays makes the order `playing`."""
        if phone is None or phone.kind != "tv" or state != "playing":
            return
        order = self._orders.get(self._current.get(phone.id, ""))
        if order is not None and order.state == "taken" and canonical_key(key) == order.key:
            order.state = "playing"
            log.info("TV order: playing")

    # -- linking -----------------------------------------------------------------------------------

    def _link_target(self, request: Request) -> PairedPhone | Reply:
        """The TV a link route is about, if the asker may link and is at home."""
        if request.phone is None or not request.allowed.settings:
            return not_manager()
        if _away(request):
            return _home_only()
        tv = self._tv(request.query.get("id", ""))
        return tv if tv is not None else _no_tv()

    async def _link_start(self, request: Request) -> Reply:
        tv = self._link_target(request)
        if isinstance(tv, Reply):
            return tv
        if not self._link.available:
            return error_reply(409, "failed", t(NO_LINK_TEXT))
        if tv.tv_address is None:
            return error_reply(409, "tv_unreachable", t(UNREACHABLE_TEXT))
        try:
            await self._link.start(tv.id, tv.tv_address)
        except Unreachable:
            return error_reply(409, "tv_unreachable", t(UNREACHABLE_TEXT))
        except Unavailable:
            return error_reply(409, "failed", t(NO_LINK_TEXT))
        return Reply(202, {"expires_in": LINK_START_S})

    async def _link_finish(self, request: Request) -> Reply:
        tv = self._link_target(request)
        if isinstance(tv, Reply):
            return tv
        code = request.body.get("code")
        if not isinstance(code, str) or len(code) > 32:
            return bad_request()
        try:
            pin = await self._link.finish(tv.id, code.strip())
        except WrongCode:
            return error_reply(409, "wrong_code", t(WRONG_CODE_TEXT))
        except Unreachable:
            return error_reply(409, "tv_unreachable", t(UNREACHABLE_TEXT))
        except Unavailable:
            return error_reply(409, "failed", t(NO_LINK_TEXT))
        assert self.devices is not None
        await self.devices.set_tv_pin(tv.id, pin)
        self._lost.discard(tv.id)
        log.info("TV order: a TV was linked")
        return Reply(200, {"linked": True})

    async def _link_delete(self, request: Request) -> Reply:
        tv = self._link_target(request)
        if isinstance(tv, Reply):
            return tv
        await self._link.cancel(tv.id)
        assert self.devices is not None
        await self.devices.set_tv_pin(tv.id, None)
        self._lost.discard(tv.id)
        return Reply(204, {})


def _away(request: Request) -> bool:
    """The asker came through the tailnet (away from home): a TV on the home network is out of its reach (as casting is)."""
    return is_tailnet_address(request.peer_address)


def _home_only() -> Reply:
    return error_reply(409, "failed", t(HOME_ONLY_TEXT))


def _no_tv() -> Reply:
    return error_reply(404, "not_found", t(NO_TV_TEXT))
