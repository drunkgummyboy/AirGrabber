"""The phone's downloads: `POST /v1/download` (a tap: AirGrabber chooses, as the PC's button does),
`POST /v1/releases` and `POST /v1/grab` (holding it: choose by hand).

A phone asks only for what is on its own person's lists, was suggested to it (`Suggestions`, whose
series are a `kind` of their own: season 1 as a pack) or was found by its search (`PhoneFind`: a
film by its TMDB id as `movie` with `"found": true`; a series' `season` as a pack, or one
`found_episode`, both by the series' TMDB id, never a TVMaze id as `episode`'s), and what's out; a grabbed film stays on the
lists (a tap then says it was downloaded already, and `again` works), and one taken off a list
after its grab can still be asked about while Coming up shows it. The releases stay here,
under short random `ref`s for RELEASE_TTL_S: their links (`download_url`, `magnet_uri`) may hold a
key or a passkey and never leave the PC. They come best first (`rank_releases`, what `pick_best`
chooses from); what a tap wouldn't take follows, so "Choose one yourself" also leads somewhere when
nothing was good enough. Likely fakes are never offered.

Added 2026-12-07 (hello's `releases_hidden`): `hidden` is what the window's "Show hidden" lists (the
search update's `hidden`: another title or episode by its name, or filtered out by Settings), best
seeded first, at most HIDDEN_LIMIT, the same items with refs of their own and never ★. And each of
`sites` has `web_url`, the site's own search page as the window's chip opens it, or null (`_web_url`:
never one that could hold a secret, and this PC's own address only to a program on this PC).

A `movie` without `"found": true` is what it was before the search came (the person's list, a
grabbed film, a suggestion; never put on a list), whatever a search found: an older Companion sends
no `found`. A download never puts a film on the watchlist (owner's bug, 2026-12-18: "downloading a
movie also follows it"): the grab is remembered by the download history, which is what its state
("downloading", "downloaded already") and the Downloads page read. The one exception is a found film
that isn't out yet: nothing can be downloaded, so the tap puts it on the phone's person's list with
auto download off (the window's way: it is fetched once it is out, when they switch it on), so the
tap isn't a no-op; a film already on the list is left as it is.

`{"kind": "given_up", "key": "episode:<id>" | "movie:<tmdb>"}` (added 2026-11-30, hello's `downloads_more`):
a title of the Downloads page's "Couldn't find automatically" (`GivenUp`, its key as `/v1/downloads`' `given_up`
gives it), whoever's list it is on: the window's Choose… (its search window for that title).

`/v1/grab` (also approved after "Ask first") may carry `"replaces": "grab:<id>"` (2026-12-18, hello's
`replace_download`; the journey card's `row`): "Choose another…" on a download still in the torrent
program. Once the chosen release was sent, the old task is taken out the way the automatic swap does
(app/services/replace_download.py) and the answer says `replaced` (true, also when the old one was
gone already), or false with `replace_problem` (its plain line) while the old one stays. Another
title's grab, no grab row or a finished download is refused before anything is sent; a send that fails
leaves the old one alone. Without `replaces` nothing changes.

A `ref` is used up by its grab, so a double tap grabs once; a grab that failed can be tried again.
A person since removed gets a plain answer (`person_gone`).

Added 2026-12-21 (hello's `releases_early`): `/v1/releases` may carry `"early": true`. One slow source
(LimeTorrents answers ~20 s after the others) then no longer holds the list back: once something is in, the
slower sources get EARLY_GRACE_S more and the answer comes with `"searching": true` and a `"search_id"`; the
`sites` still say which ones are searching. The rest is asked for by the same body plus `"search_id"`: the same
search (never a second one) answered when it is done, or after MORE_WAIT_S with `searching` true again (ask
once more). An answer without `searching` is whole. The refs of an early answer still grab. A `search_id` is
good for its own device and title; any other (also an old one) just starts a search. Without `early` and
`search_id` the answer is what it was: it waits for the sources.

Added 2026-12-29 (hello's `release_facts`; `release_facts.py`): every release, listed or hidden, early or
late, also carries `site` (the name people know: "LimeTorrents", "The Pirate Bay"), `version` ("4K" / "1080p" /
"720p" / "480p" / null), `speed`, `tags` (`dolby_vision`, `hdr`, `atmos`, `x265`) and `warnings`
(`other_audio` with its `language`, `several_languages` for a plain DUAL / MULTi, `burned_subtitles`,
`cinema_copy`); each entry of `sites` carries `site`
too. All read from the name; `source`, `quality`, `recommended` and `reason` stay what they were.

Added 2026-12-29 (hello's `release_had`; `had_release.py`, contract
docs/companion/2026-12-29-already-had-release-contract.md): `/v1/releases` may carry `"replaces":
"grab:<id>"` too. It only says what is being replaced: nothing is refused for it (a row that is gone,
another title's or not a string counts as not sent), and it is no part of what the releases were asked
about. Every release, listed or hidden, early or late, carries `had`: "now" (the release of that grab, or
without `replaces` of a grab of the title the Downloads page lists now), "before" (any other release in the
download history of the title) or null; the history is read once per answer and when it can't be, the
list comes unmarked. With a valid `replaces` the ★ goes to the best release without a `had`, or to none.
`/v1/grab` (also approved after "Ask first") refuses the very release being replaced: 409 `failed`.

The log gets what a title is and the outcome only, never a release or a link.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, TypeGuard
from urllib.parse import parse_qsl, urlsplit

from app.i18n import t
from app.models import (
    DownloadEntry,
    GivenUp,
    IndexerStatus,
    GrabTarget,
    MediaType,
    Movie,
    MovieDetails,
    QuickDownloadResult,
    Resolution,
    SearchRequest,
    SearchUpdate,
    TorrentRelease,
)
from app.services.approvals import Ask, Subject
from app.services.downloads import DownloadService, GrabError
from app.services.had_release import Had, same_release
from app.services.library import LibraryService
from app.services.phone.asking import AskRule
from app.services.phone.coming_up import GrabbedFilms, person_gone
from app.services.phone.find import PhoneFind, search_again
from app.services.phone.release_facts import facts as release_facts, site_name
from app.services.phone.server import (
    Handler,
    Reply,
    Request,
    bad_request,
    download_only,
    error_reply,
    is_loopback,
    not_allowed,
)
from app.services.phone.suggestions import Suggestions
from app.services.picking import is_likely_fake, rank_releases, recommend
from app.services.profiles import ProfileService
from app.services.quick_download import (
    ON_THE_PAGE_TEXT,
    SEARCH_TIMEOUT,
    QuickDownloadService,
    request_label,
)
from app.services.release_words import recommendation_reason
from app.services.remote import RemoteError
from app.services.phone.upgrade import UpgradableFilm
from app.services.replace_download import DownloadReplacer, Refusal, same_title
from app.services.search import (
    UPGRADE_KEY,
    TorrentSearchService,
    episode_request,
    matches_quality,
    movie_request,
)
from app.services.settings import SettingsService
from app.services.watchlist import WatchlistService, is_out

log = logging.getLogger(__name__)

RELEASE_TTL_S = 10 * 60.0
EARLY_GRACE_S = 2.5  # an early answer: once releases are in, the sources still searching get this long
MORE_WAIT_S = 20.0  # asking for the rest waits at most this long for the search to finish
_REF_BYTES = 6  # 8 characters
HIDDEN_LIMIT = 200  # hidden releases listed at most, the best seeded first
# A query field named like one of these may hold a secret (`_web_url`).
_SECRET_FIELDS = ("key", "token", "pass", "auth", "secret", "sid")


@dataclass(frozen=True, slots=True)
class _Title:
    """What a phone asked about, once found on its person's lists."""

    request: SearchRequest
    target: GrabTarget
    out: bool
    found_film: Movie | None = None  # a film found by the phone's search: for the list, while not out
    upgrade: bool = False  # Library's Upgrade (upgrade.py): 1080p and 4K only, chosen by hand

    @property
    def label(self) -> str:
        return request_label(self.request)


@dataclass(frozen=True, slots=True)
class _Kept:
    release: TorrentRelease
    target: GrabTarget
    label: str
    until: float
    asked: Mapping[str, Any]  # what the releases were asked about, for "Ask first"


class _Running:
    """A search an early answer left going, for the follow-up that asks for the rest."""

    def __init__(self, request: SearchRequest, device: str, born: float) -> None:
        self.request = request
        self.device = device
        self.born = born
        self.update: SearchUpdate | None = None
        self.finished = False
        self.changed = asyncio.Event()  # replaced at every change: wait on the one you saw
        self.task: asyncio.Task[None] | None = None

    def wake(self) -> None:
        old, self.changed = self.changed, asyncio.Event()
        old.set()


@dataclass(frozen=True, slots=True)
class _Replacing:
    """The download a chosen release replaces; None: it is gone already."""

    entry: DownloadEntry | None


def _already_have() -> Reply:
    return error_reply(409, "failed", t("You already have this one, so choose another."))


def _is_the_replaced_one(release: TorrentRelease, replacing: _Replacing | Reply | None) -> bool:
    """Whether `release` is the very one the download being replaced fetched (had_release.py)."""
    return (
        isinstance(replacing, _Replacing)
        and replacing.entry is not None
        and same_release(release, replacing.entry.record)
    )


def _whole_number(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _download_gone() -> Reply:
    return error_reply(
        410,
        "no_longer_there",
        t("That download isn't available any more, so look for downloads again."),
    )


def _gone() -> Reply:
    return error_reply(
        410,
        "no_longer_there",
        t("That isn't on your list any more, so refresh the list."),
    )


def _cant_replace(refusal: Refusal) -> Reply:
    if refusal is Refusal.FINISHED:
        return error_reply(
            409, "failed", t("That download has finished, so it can't be replaced.")
        )
    return bad_request()


def _not_out(label: str) -> str:
    return t("{label} isn't out yet, so try again once it is.", label=label)


def _grab_failed(exc: GrabError | RemoteError) -> Reply:
    """Both carry a plain sentence for the user (and never a link)."""
    return error_reply(502, "failed", str(exc))


class PhoneDownloads:
    def __init__(
        self,
        library: LibraryService,
        watchlist: WatchlistService,
        search: TorrentSearchService,
        downloads: DownloadService,
        quick: QuickDownloadService,
        settings: SettingsService,
        profiles: ProfileService,
        films: GrabbedFilms,
        suggestions: Suggestions,
        *,
        find: PhoneFind,
        upgrades: Callable[[int], Awaitable[UpgradableFilm | None]] | None = None,
        given_up: Callable[[], Awaitable[Sequence[GivenUp]]] | None = None,
        replacer: DownloadReplacer | None = None,
        page: Callable[[], Sequence[DownloadEntry]] | None = None,
        timeout: float = SEARCH_TIMEOUT,
        early_grace: float = EARLY_GRACE_S,
        more_wait: float = MORE_WAIT_S,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`upgrades`: a film the library has only below 1080p, by its TMDB id (upgrade.py; None: no
        Upgrade). `replacer`: "Choose another…" replacing a download (None: `replaces` isn't taken). `page`: what the Downloads page lists now (None: nothing), for
        a release's `had`. `timeout`: seconds `/v1/releases` waits for the sources. `now`, `clock`: for tests."""
        self._library = library
        self._watchlist = watchlist
        self._search = search
        self._downloads = downloads
        self._quick = quick
        self._settings = settings
        self._profiles = profiles
        self._grabbed_films = films
        self._suggestions = suggestions
        self._find = find
        self._upgrades = upgrades
        self._given_up = given_up
        self._replacer = replacer
        self._page = page or (lambda: ())
        self._timeout = timeout
        self._early_grace = early_grace
        self._more_wait = more_wait
        self._running: dict[str, _Running] = {}
        self._now = now
        self._clock = clock
        self._kept: dict[str, _Kept] = {}

    def routes(self) -> dict[tuple[str, str], Handler]:
        return {
            ("POST", "/v1/download"): download_only(self._download),
            ("POST", "/v1/releases"): self._releases,
            ("POST", "/v1/grab"): download_only(self._grab),
        }

    # -- ask first (asking.py) ------------------------------------------------------------------

    def asks(self) -> dict[tuple[str, str], AskRule]:
        return {
            ("POST", "/v1/download"): AskRule("download", self._ask_download, self._do_download),
            ("POST", "/v1/grab"): AskRule("download", self._ask_grab, self._do_grab),
        }

    async def _ask_download(self, request: Request) -> Ask | Reply:
        title = await self._title(request)
        if isinstance(title, Reply):
            return title
        again = request.body.get("again", False)
        if not isinstance(again, bool) or title.upgrade:
            return bad_request()
        if not title.out:  # nothing to download yet, so nothing to approve
            if title.found_film is not None:
                assert request.phone is not None
                await self._watchlist.add(
                    title.found_film, profile_id=request.phone.profile_id, auto_download=False
                )
            return _outcome("nothing_found", _not_out(title.label))
        return self._asked(request.body, title.target, title.label, {})

    async def _ask_grab(self, request: Request) -> Ask | Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        ref = request.body.get("ref")
        if not isinstance(ref, str):
            return bad_request()
        self._let_go_of_old_ones()
        kept = self._kept.get(ref)
        if kept is None:
            return _download_gone()
        replacing = self._replacing(request, kept.target)
        if isinstance(replacing, Reply):
            return replacing
        if _is_the_replaced_one(kept.release, replacing):
            return _already_have()  # nothing to approve: it is refused whoever approves
        # Its title and size, never its link: looked for again when it is approved.
        chosen = {"title": kept.release.title, "size": kept.release.size_bytes}
        ask = self._asked(kept.asked, kept.target, kept.label, chosen)
        if replacing is None:
            return ask
        # A request is named after exactly what it will do: this one also removes a download.
        return replace(
            ask,
            label=t("{label} · replaces a stuck download", label=ask.label),
            thing=f"{ask.thing}:replaces",
        )

    def _asked(
        self,
        asked: Mapping[str, Any],
        target: GrabTarget,
        label: str,
        chosen: Mapping[str, Any],
    ) -> Ask:
        tv = target.media_type is MediaType.TV
        number = asked.get("id")
        number = number if _whole_number(number) else None
        by_tmdb = asked.get("kind") in ("series", "season", "found_episode")
        subject = Subject(
            media="tv" if tv else "movie",
            tmdb_id=(number if by_tmdb else None) if tv else target.media_id,
            show_id=target.media_id if tv else None,
            season=target.season,
            episode=target.episode,
        )
        thing = f"download:{subject.media}:{target.media_id}:{target.season}:{target.episode}"
        memory = {} if number is None else self._find.remembered(number)
        keep = {"asked": dict(asked), "id": number, "memory": memory, **chosen}
        return Ask(thing, "download", label, subject, keep)

    def _recall(self, keep: Mapping[str, Any]) -> None:
        if keep.get("id") is not None:
            self._find.recall(keep["id"], keep.get("memory") or {})

    async def _do_download(self, request: Request, keep: Mapping[str, Any]) -> Reply:
        self._recall(keep)
        return await self._download(request)

    async def _do_grab(self, request: Request, keep: Mapping[str, Any]) -> Reply:
        """The release that was chosen if it is still found, else the best one."""
        self._recall(keep)
        title = await self._title(replace(request, body=keep["asked"]))
        if isinstance(title, Reply):
            return title
        replacing = self._replacing(request, title.target)
        if isinstance(replacing, Reply):
            return replacing
        releases, hidden, _ = await self._collect(title.request)
        wanted = (keep.get("title"), keep.get("size"))
        release = next(
            (one for one in (*releases, *hidden) if (one.title, one.size_bytes) == wanted), None
        )
        if release is None and title.upgrade:  # an upgrade is never taken below 1080p
            better = self._in_order(releases, title.request)
            release = next((one for one in better if matches_quality(one, UPGRADE_KEY)), None)
            if release is None:
                message = t(
                    "No downloads found for {label}, so try again later.", label=title.label
                )
                return _outcome("nothing_found", message)
        if release is not None and _is_the_replaced_one(release, replacing):
            return _already_have()
        assert request.phone is not None
        try:
            if release is None:
                result = await self._quick.download(
                    title.request, title.target, again=False, by_hand=True
                )
                reply = _tap_reply(title.label, result)
            else:
                grab = await self._downloads.grab(release, title.target)
                self._downloads.picked(title.target)
                reply = _outcome("grabbed", f"{title.label} · {grab.message}")
        except (GrabError, RemoteError) as exc:
            return _grab_failed(exc)
        if reply.body.get("outcome") == "grabbed":
            reply = await self._replaced(replacing, reply)
        return reply

    # -- a tap -----------------------------------------------------------------------------------

    async def _download(self, request: Request) -> Reply:
        title = await self._title(request)
        if isinstance(title, Reply):
            return title
        again = request.body.get("again", False)
        if not isinstance(again, bool) or title.upgrade:  # an upgrade is chosen by hand
            return bad_request()
        assert request.phone is not None
        if not title.out:  # nothing to download yet: the tap puts it on the list instead
            if title.found_film is not None:
                await self._watchlist.add(
                    title.found_film, profile_id=request.phone.profile_id, auto_download=False
                )
            return _outcome("nothing_found", _not_out(title.label))
        try:
            result = await self._quick.download(
                title.request, title.target, again=again, by_hand=True
            )
        except (GrabError, RemoteError) as exc:
            return _grab_failed(exc)
        return _tap_reply(title.label, result)

    # -- choosing by hand ------------------------------------------------------------------------

    async def _releases(self, request: Request) -> Reply:
        title = await self._title(request)
        if isinstance(title, Reply):
            return title
        if not title.out:
            return Reply(200, {"releases": [], "hidden": [], "message": _not_out(title.label)})
        early, search_id = request.body.get("early"), request.body.get("search_id")
        if (early is not None and not isinstance(early, bool)) or (
            search_id is not None and not isinstance(search_id, str)
        ):
            return bad_request()
        searching, new_id = False, ""
        if early or search_id is not None:
            assert request.phone is not None
            collected, left_out, statuses, searching, new_id = await self._collect_early(
                title.request, request.phone.id, search_id
            )
        else:
            collected, left_out, statuses = await self._collect(title.request)
        asked = {
            k: v for k, v in request.body.items() if k not in ("early", "search_id", "replaces")
        }
        found = self._in_order(collected, title.request)
        hidden = [one for one in left_out if not is_likely_fake(one, title.request)]
        if title.upgrade:
            found = [release for release in found if matches_quality(release, UPGRADE_KEY)]
            hidden = [release for release in hidden if matches_quality(release, UPGRADE_KEY)]
        # The window's ★ Recommended: what a tap takes (`recommend`: `pick_best` and why, the
        # person's size range among it), and its reason in the window's words.
        # With `replaces` it is the best one the person doesn't have (or did try before): none when
        # every acceptable one is marked.
        had, replacing = await self._had(title, request.body.get("replaces"))
        pool = [release for release in found if had.of(release) is None] if replacing else found
        chosen = recommend(pool, title.request, self._settings.current)
        best = chosen.release if chosen is not None else None
        self._let_go_of_old_ones()
        until = self._clock() + RELEASE_TTL_S
        items = []
        for release in found:
            item = self._item(release, title, until, asked, had)
            if chosen is not None and release is best:
                item["recommended"] = True
                item["reason"] = recommendation_reason(chosen)  # "4K, lots of seeders, right size"
            items.append(item)
        also = [
            self._item(release, title, until, asked, had) for release in hidden[:HIDDEN_LIMIT]
        ]
        log.info(
            "Phone: %d downloads to choose from for %s (%d hidden)",
            len(items), title.label, len(also),
        )
        here = is_loopback(request.peer_address)
        held = (self._settings.current.prowlarr_api_key.get_secret_value(),)
        sites = [_site(status, _web_url(status.web_url, held, here)) for status in statuses]
        body: dict[str, Any] = {"releases": items, "hidden": also, "sites": sites}
        if early or search_id is not None:
            body["searching"] = searching
            if searching:
                body["search_id"] = new_id
        if not items and not searching:
            body["message"] = t(
                "No downloads found for {label}, so try again later.", label=title.label
            )
        return Reply(200, body)

    async def _had(self, title: _Title, replaces: object) -> tuple[Had, bool]:
        """What the person has of the title (the Downloads page's grabs of it, or just the one
        `replaces` names; the history's grabs of it), and whether `replaces` names one of the page's
        grabs of the title (else it counts as not sent). The history is read once; unreadable: nothing
        is marked."""
        entries = [one for one in self._page() if same_title(one, title.target)]
        named = next((one for one in entries if _is_row(replaces, one)), None)
        try:
            history = await self._downloads.grabs_of(title.target)
        except Exception as exc:
            log.warning("Phone: the download history couldn't be read (%s)", type(exc).__name__)
            history = None
        if history is None:
            return Had(), named is not None
        now = [named] if named is not None else entries
        return Had(tuple(one.record for one in now), tuple(history)), named is not None

    def _item(
        self,
        release: TorrentRelease,
        title: _Title,
        until: float,
        asked: Mapping[str, Any],
        had: Had,
    ) -> dict[str, Any]:
        """A release as the phone lists it, kept under a new `ref` until `until`."""
        ref = secrets.token_urlsafe(_REF_BYTES)
        self._kept[ref] = _Kept(release, title.target, title.label, until, dict(asked))
        item: dict[str, Any] = {
            "ref": ref,
            "title": release.title,
            "source": release.source,
            "size_bytes": release.size_bytes,
            "seeders": release.seeders,
            # Added 2026-11-30 (hello's `title_more`): the window's columns and its ★.
            "leechers": release.leechers,
            "published_at": (
                release.published_at.isoformat(timespec="seconds")
                if release.published_at is not None
                else None
            ),
            "recommended": False,
            **release_facts(release, title.request),
            "had": had.of(release),  # added 2026-12-29 (hello's `release_had`)
        }
        if title.upgrade:
            item["quality"] = "4K" if release.resolution is Resolution.UHD else "1080p"
        return item

    async def _grab(self, request: Request) -> Reply:
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        ref = request.body.get("ref")
        if not isinstance(ref, str):
            return bad_request()
        self._let_go_of_old_ones()
        chosen = self._kept.get(ref)
        replacing = None if chosen is None else self._replacing(request, chosen.target)
        if isinstance(replacing, Reply):  # refused before anything is used up or sent
            return replacing
        if chosen is not None and _is_the_replaced_one(chosen.release, replacing):
            return _already_have()  # the ref stays: it still grabs where nothing is replaced
        kept = self._kept.pop(ref, None)  # before the first wait: a double tap grabs once
        if kept is None:
            return _download_gone()
        try:
            grab = await self._downloads.grab(kept.release, kept.target)
        except (GrabError, RemoteError) as exc:
            self._kept[ref] = kept
            return _grab_failed(exc)
        self._downloads.picked(kept.target)  # a chosen release: the person's own pick
        log.info("Phone: chosen download for %s: %s", kept.label, grab.outcome.value)
        return await self._replaced(
            replacing, _outcome("grabbed", f"{kept.label} · {grab.message}")
        )

    def _replacing(self, request: Request, target: GrabTarget) -> _Replacing | Reply | None:
        """What `replaces` asks (None: nothing), or the refusal; before anything is sent.
        Taking a download out is the Downloads page's right (`downloads`), as DELETE
        /v1/downloads/{row} asks; checked again when an approved request is replayed."""
        body = request.body
        if body.get("replaces") is None:
            return None
        if not request.allowed.downloads:
            return not_allowed()
        if self._replacer is None:
            return bad_request()
        found = self._replacer.lookup(body["replaces"], target)
        if isinstance(found, Refusal):
            return _cant_replace(found)
        return _Replacing(found)

    async def _replaced(self, replacing: _Replacing | None, reply: Reply) -> Reply:
        """The new release is sent: take the old download out and say how that went."""
        if replacing is None:
            return reply
        problem = None
        if replacing.entry is not None:
            assert self._replacer is not None
            problem = await self._replacer.replace(replacing.entry)
        body = {**reply.body, "replaced": problem is None}
        if problem is not None:
            body["replace_problem"] = problem
        return Reply(reply.status, body)

    def _in_order(
        self, releases: tuple[TorrentRelease, ...], request: SearchRequest
    ) -> list[TorrentRelease]:
        ranked = rank_releases(releases, request, self._settings.current)
        taken = {id(release) for release in ranked}
        return ranked + [
            release
            for release in releases
            if id(release) not in taken and not is_likely_fake(release, request)
        ]

    async def _collect(
        self, request: SearchRequest
    ) -> tuple[
        tuple[TorrentRelease, ...], tuple[TorrentRelease, ...], tuple[IndexerStatus, ...]
    ]:
        """What has arrived when the sources are done, or at the time limit (shown, hidden), and
        where each source stood then (the window's site chips)."""
        releases: tuple[TorrentRelease, ...] = ()
        hidden: tuple[TorrentRelease, ...] = ()
        statuses: tuple[IndexerStatus, ...] = ()
        deadline = asyncio.timeout(self._timeout)
        try:
            async with deadline:
                async with contextlib.aclosing(self._search.search(request)) as updates:
                    async for update in updates:
                        releases, hidden = update.releases, update.hidden
                        statuses = update.statuses
        except TimeoutError:
            if not deadline.expired():
                raise
        return releases, hidden, statuses

    async def _collect_early(
        self, request: SearchRequest, device: str, search_id: str | None
    ) -> tuple[
        tuple[TorrentRelease, ...],
        tuple[TorrentRelease, ...],
        tuple[IndexerStatus, ...],
        bool,
        str,
    ]:
        """`_collect`, but not waiting for the slow sources: (shown, hidden, where each source stood,
        whether the search is still going, its id). A new search is answered once something is in and
        EARLY_GRACE_S has passed (or it is done); with the id of a search of this device and title, that
        same search is waited for up to MORE_WAIT_S. Nothing found yet waits on, as `_collect` does."""
        loop = asyncio.get_running_loop()
        running = self._running.get(search_id) if search_id is not None else None
        follow_up = running is not None and running.device == device and running.request == request
        if running is None or not follow_up:
            running = self._start_search(request, device)
        started = loop.time()
        first_found: float | None = None
        while not running.finished:
            changed = running.changed
            left: float | None = None
            if follow_up:
                left = started + self._more_wait - loop.time()
            elif running.update is not None and running.update.releases:
                first_found = loop.time() if first_found is None else first_found
                left = first_found + self._early_grace - loop.time()
            if left is not None and left <= 0:
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), left)
        update = running.update
        searching = not running.finished
        if not searching:
            self._running = {k: v for k, v in self._running.items() if v is not running}
        releases = update.releases if update is not None else ()
        hidden = update.hidden if update is not None else ()
        statuses = update.statuses if update is not None else ()
        return releases, hidden, statuses, searching, self._id_of(running) if searching else ""

    def _start_search(self, request: SearchRequest, device: str) -> _Running:
        loop = asyncio.get_running_loop()
        running = _Running(request, device, loop.time())
        self._running[secrets.token_urlsafe(_REF_BYTES)] = running

        async def feed() -> None:
            deadline = asyncio.timeout(self._timeout)
            try:
                async with deadline:
                    async with contextlib.aclosing(self._search.search(request)) as updates:
                        async for update in updates:
                            running.update = update
                            running.wake()
            except TimeoutError:
                if not deadline.expired():
                    raise
            finally:
                running.finished = True
                running.wake()

        running.task = asyncio.create_task(feed(), name="phone releases search")
        return running

    def _id_of(self, running: _Running) -> str:
        return next(key for key, value in self._running.items() if value is running)

    async def aclose(self) -> None:
        """Stop the searches early answers left going."""
        tasks = [r.task for r in self._running.values() if r.task is not None]
        self._running.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _let_go_of_old_ones(self) -> None:
        now = self._clock()
        for key, running in list(self._running.items()):
            if running.finished and asyncio.get_running_loop().time() - running.born > RELEASE_TTL_S:
                del self._running[key]
        for ref, kept in list(self._kept.items()):
            if kept.until <= now:
                del self._kept[ref]

    # -- what was asked about --------------------------------------------------------------------

    async def _title(self, request: Request) -> _Title | Reply:
        """The title `kind`, `id`, `season` and `episode` mean, on the phone's person's lists."""
        problem = person_gone(request.phone, self._profiles)
        if problem is not None:
            return problem
        assert request.phone is not None
        body = request.body
        kind, id = body.get("kind"), body.get("id")
        season, number = body.get("season"), body.get("episode")
        found = body.get("found", False)
        if not isinstance(found, bool):
            return bad_request()
        if kind == "movie" and _whole_number(id):
            if found:
                return await self._found_film(id)
            return await self._film(id, request.phone.profile_id)
        if (
            kind == "episode"
            and _whole_number(id)
            and _whole_number(season)
            and _whole_number(number)
        ):
            return await self._episode(id, season, number, request.phone.profile_id)
        if kind == "series" and _whole_number(id):
            return await self._series(id, request.phone.profile_id)
        key = body.get("key")
        if kind == "given_up" and isinstance(key, str) and self._given_up is not None:
            return await self._given_up_title(key)
        if kind == "upgrade" and _whole_number(id) and self._upgrades is not None:
            return await self._upgrade(id)
        if kind == "season" and _whole_number(id) and _whole_number(season):
            return await self._found_season(id, season, request.phone.profile_id)
        if (
            kind == "found_episode"
            and _whole_number(id)
            and _whole_number(season)
            and _whole_number(number)
        ):
            return await self._found_episode(id, season, number, request.phone.profile_id)
        return bad_request()

    async def _given_up_title(self, key: str) -> _Title | Reply:
        """A title the automatic downloads gave up on (the Downloads page's Choose…)."""
        assert self._given_up is not None
        item = next((one for one in await self._given_up() if given_key(one) == key), None)
        if item is None:
            return _gone()
        if item.episode is not None:
            show, episode = item.episode.show, item.episode.episode
            if episode.number is None:
                return _gone()
            return _Title(
                episode_request(show, episode.season, episode.number),
                GrabTarget(
                    media_type=MediaType.TV,
                    media_id=show.id,
                    season=episode.season,
                    episode=episode.number,
                ),
                True,  # aired: the automatic downloads only give up on what is out
            )
        assert item.movie is not None
        movie = item.movie
        return _Title(
            movie_request(movie, MovieDetails(id=movie.id, imdb_id=movie.imdb_id)),
            GrabTarget(media_type=MediaType.MOVIE, media_id=movie.id),
            True,
        )

    async def _upgrade(self, tmdb_id: int) -> _Title | Reply:
        """A film the library has only below 1080p (Library's Upgrade), from Plex's last check."""
        assert self._upgrades is not None
        film = await self._upgrades(tmdb_id)
        if film is None:
            return error_reply(
                410,
                "no_longer_there",
                t("That film isn't below 1080p in your library any more, so refresh the Library."),
            )
        return _Title(
            movie_request(film.movie, MovieDetails(id=tmdb_id, imdb_id=film.imdb_id)),
            GrabTarget(media_type=MediaType.MOVIE, media_id=tmdb_id),
            True,
            upgrade=True,
        )

    async def _found_season(self, tmdb_id: int, season: int, person: int) -> _Title | Reply:
        """A season of a found (or suggested) series, as a pack; it must have numbered episodes."""
        details = await self._find.series(tmdb_id, person)
        if isinstance(details, Reply):
            return details
        numbered = [
            one for one in details.episodes if one.season == season and one.number is not None
        ]
        if not numbered:
            return search_again()
        aired = sum(one.has_aired(self._now()) for one in numbered)
        show = details.show
        return _Title(
            self._search.season_request(show, season, episodes=aired or None),
            GrabTarget(media_type=MediaType.TV, media_id=show.id, season=season),
            aired > 0,
        )

    async def _found_episode(
        self, tmdb_id: int, season: int, number: int, person: int
    ) -> _Title | Reply:
        """One episode of a found (or suggested) series: its id is TMDB's, never TVMaze's."""
        details = await self._find.series(tmdb_id, person)
        if isinstance(details, Reply):
            return details
        episode = next(
            (one for one in details.episodes if one.season == season and one.number == number),
            None,
        )
        if episode is None:
            return search_again()
        show = details.show
        return _Title(
            episode_request(show, season, number),
            GrabTarget(media_type=MediaType.TV, media_id=show.id, season=season, episode=number),
            episode.has_aired(self._now()),
        )

    async def _episode(self, show_id: int, season: int, number: int, person: int) -> _Title | Reply:
        followed = await self._library.tracked(profile_id=person)
        show = next((entry.show for entry in followed if entry.show.id == show_id), None)
        if show is None:
            return _gone()
        episodes = await self._library.episodes(show_id)
        episode = next(
            (one for one in episodes if one.season == season and one.number == number), None
        )
        if episode is None:
            return _gone()
        return _Title(
            episode_request(show, season, number),
            GrabTarget(media_type=MediaType.TV, media_id=show_id, season=season, episode=number),
            episode.has_aired(self._now()),
        )

    async def _series(self, tmdb_id: int, person: int) -> _Title | Reply:
        """Season 1 of a suggested series, as a pack; how many episodes it has may be unknown."""
        found = await self._suggestions.season_one(tmdb_id, person)
        if found is None:
            return _gone()
        if isinstance(found, Reply):
            return found
        return _Title(
            self._search.season_request(found.show, 1, episodes=found.aired),
            GrabTarget(media_type=MediaType.TV, media_id=found.show.id, season=1),
            found.out,
        )

    async def _film(self, movie_id: int, person: int) -> _Title | Reply:
        entries = await self._watchlist.by_release_of(person)
        entry = next((one for one in entries if one.movie_id == movie_id), None)
        target = GrabTarget(media_type=MediaType.MOVIE, media_id=movie_id)
        if entry is None:
            grabbed = await self._grabbed_film(target, person)
            if isinstance(grabbed, _Title):
                return grabbed
            suggested = await self._suggestions.film(movie_id)
            if suggested is None:
                return grabbed
            if isinstance(suggested, Reply):
                return suggested
            entry = suggested
        else:
            self._grabbed_films.note(entry, person)
        movie = entry.movie
        return _Title(
            movie_request(movie, MovieDetails(id=movie.id, imdb_id=entry.imdb_id)),
            target,
            is_out(entry, self._now().date()),
        )

    async def _found_film(self, movie_id: int) -> _Title | Reply:
        """A film the phone's search found (`"found": true`): put on the list only while it isn't out."""
        found = await self._find.film(movie_id)
        if found is None:
            return search_again()
        if isinstance(found, Reply):
            return found
        return _Title(
            movie_request(found.movie, MovieDetails(id=movie_id, imdb_id=found.imdb_id)),
            GrabTarget(media_type=MediaType.MOVIE, media_id=movie_id),
            found.out,
            found_film=found.movie,
        )

    async def _grabbed_film(self, target: GrabTarget, person: int) -> _Title | Reply:
        """A film off the lists: taken off by someone after its grab, or just taken off."""
        movie_id = target.media_id
        if not self._grabbed_films.concerns(movie_id, person):
            return _gone()
        on_the_page = movie_id in self._grabbed_films.rows()
        if not on_the_page and not await self._downloads.has_grabbed(target):
            return _gone()
        movie = self._grabbed_films.movie(movie_id)
        if movie is None:  # grabbed long ago: it has left Coming up as well
            return _gone()
        seen = self._grabbed_films.seen(movie_id)
        imdb_id = seen.imdb_id if seen is not None else None
        return _Title(
            movie_request(movie, MovieDetails(id=movie_id, imdb_id=imdb_id)), target, True
        )


def _is_row(replaces: object, entry: DownloadEntry) -> bool:
    """Whether `replaces` ("grab:<id>") names `entry`'s grab."""
    if not isinstance(replaces, str) or not replaces.startswith("grab:"):
        return False
    number = replaces[len("grab:"):]  # as the replacer reads a row (replace_download.py)
    return number.isascii() and number.isdigit() and len(number) < 12 and int(number) == entry.record.id


def given_key(item: GivenUp) -> str:
    """A "Couldn't find automatically" row's key: "episode:<episode id>" or "movie:<TMDB id>"."""
    kind, item_id = item.key
    return f"{'movie' if kind is MediaType.MOVIE else 'episode'}:{item_id}"


def _web_url(url: str | None, held: Sequence[str], here: bool) -> str | None:
    """A source's search page when it is safe to hand out: http(s) with a host, no user:password,
    no fragment, no query field named like a secret and none of the secrets `held` anywhere in it.
    `here`: asked by a program on this PC, the only one for which localhost means this PC."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        fields = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc or parts.fragment:
        return None
    if any(word in name.casefold() for name, _ in fields for word in _SECRET_FIELDS):
        return None
    if any(secret and secret.casefold() in url.casefold() for secret in held):
        return None
    if not here and (host == "localhost" or is_loopback(host)):
        return None
    return url


def _site(status: IndexerStatus, web_url: str | None) -> dict[str, Any]:
    """A source as the window's chips show it: its name, how its search went (waiting, searching,
    found, empty, failed, skipped), its hits, why it failed or was skipped, and its search page
    (`_web_url`)."""
    return {
        "name": status.name,
        "site": site_name(status.name),  # as the releases' `site` says it (hello's `release_facts`)
        "label": status.label,
        "state": status.state.value,
        "count": status.count,
        "message": status.message,
        "resting": status.resting,
        "web_url": web_url,
    }


def _outcome(outcome: str, message: str) -> Reply:
    return Reply(200, {"outcome": outcome, "message": message})


def _tap_reply(label: str, result: QuickDownloadResult) -> Reply:
    if result.already_downloaded:
        if result.on_the_page:
            return _outcome("already", t(ON_THE_PAGE_TEXT, label=label))
        return _outcome("already", t("{label} was already downloaded", label=label))
    if result.grab is None:
        return _outcome(
            "nothing_found",
            t("No good download found for {label}. Choose one yourself.", label=label),
        )
    return _outcome("grabbed", f"{label} · {result.grab.message}")
