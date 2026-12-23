"""The five entertainment sites' public feeds (RSS or Atom) the news band reads.

Only these five, only over https, only the feed's own address: a redirect is followed only to another
https address on the same five sites (never anywhere else), at most MAX_REDIRECTS times. A feed is read
whole under a size cap and short timeouts; whatever is wrong with one (no answer, not XML, too big) leaves
that feed out and the others go on. Nothing of what anybody follows is sent: the request is a plain GET.

`parse_feed` is the safe reader: a document that declares a DOCTYPE or an entity is refused (no external
entity, no entity bomb), text is cut to a size and its markup removed, and a link counts only when it is https
on one of the sites (its query and fragment dropped). Logs give counts only, never a feed address, headline or
link.
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

log = logging.getLogger(__name__)

MAX_BYTES = 2_000_000  # a feed is ~25 KB to ~300 KB; more than this is not one
MAX_REDIRECTS = 3
MAX_ITEMS = 100  # per feed
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
SUMMARY_CHARS = 600
HEADLINE_CHARS = 300


@dataclass(frozen=True)
class Feed:
    name: str
    url: str


FEEDS = (
    Feed("Deadline", "https://deadline.com/feed/"),
    Feed("Variety", "https://variety.com/feed/"),
    Feed("TVLine", "https://www.tvline.com/feed/"),
    Feed("The Hollywood Reporter", "https://www.hollywoodreporter.com/feed/"),
    Feed("Collider", "https://collider.com/feed/"),
)

# The only hosts a feed or an article may be on (with and without "www.").
HOSTS = frozenset(
    host
    for feed in FEEDS
    for host in {
        urlsplit(feed.url).hostname or "",
        (urlsplit(feed.url).hostname or "").removeprefix("www."),
        "www." + (urlsplit(feed.url).hostname or "").removeprefix("www."),
    }
)


@dataclass(frozen=True)
class FeedItem:
    source: str
    headline: str
    summary: str
    url: str
    published: datetime  # aware, UTC; the time it was read when the feed names none

    @property
    def id(self) -> str:
        return hashlib.sha256(self.url.encode()).hexdigest()[:16]


def safe_link(link: str | None) -> str | None:
    """An https address on one of the five sites, without a query or fragment; None otherwise."""
    if not link:
        return None
    try:
        parts = urlsplit(link.strip())
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme != "https" or host is None or host not in HOSTS or parts.username or parts.port:
        return None
    return urlunsplit(("https", host, parts.path or "/", "", ""))


_TAG = re.compile(r"<[^<>]*>")  # stops at the next "<": linear on any text
_DECLARED = re.compile(r"""^<\?xml[^>]*\bencoding\s*=\s*["']([^"']*)["']""")
CUT_FACTOR = 20  # the raw text is cut to this many times the limit before any markup is taken out
_SPACE = re.compile(r"\s+")


def plain(text: str | None, limit: int) -> str:
    """Text without markup or entities, one line, at most `limit` characters."""
    if not text:
        return ""
    text = text[: limit * CUT_FACTOR]
    # Markup out, entities decoded, again until nothing changes (an entity can spell a tag); what is left is
    # text: any stray angle bracket goes too, so nothing that reads as markup can come out.
    for _ in range(4):
        text, before = html.unescape(_TAG.sub(" ", text)), text
        if text == before:
            break
    text = text.replace("<", " ").replace(">", " ")
    return _SPACE.sub(" ", text).strip()[:limit]


def _name(tag: str) -> str:
    """The element's name without its namespace."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _moment(text: str | None, fallback: datetime) -> datetime:
    if not text:
        return fallback
    text = text.strip()
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return fallback
    return moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def parse_feed(data: bytes, source: str, now: datetime) -> list[FeedItem]:
    """The items of an RSS 2.0 or Atom feed (newest as listed), at most MAX_ITEMS; [] for anything that
    is not a plain feed."""
    # Only UTF-8 (the five sites' own), checked on the very text the parser then reads: another encoding
    # (UTF-16, a declared Latin-1) could hide a DOCTYPE from the check below.
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return []
    if "\x00" in text:
        return []
    declared = _DECLARED.match(text)
    if declared is not None and declared.group(1).strip().lower() not in {"utf-8", "utf8"}:
        return []
    lowered = text.lower()  # no DOCTYPE and no entity anywhere: nothing external or recursive can be expanded
    if "<!doctype" in lowered or "<!entity" in lowered:
        return []
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError:
        return []
    items: list[FeedItem] = []
    for element in root.iter():
        if _name(element.tag) not in {"item", "entry"}:
            continue
        fields: dict[str, str] = {}
        link: str | None = None
        for child in element:
            name = _name(child.tag).lower()
            if name == "link":
                href = child.get("href")
                if href is not None:  # Atom: the alternate (or unlabelled) link
                    if child.get("rel") in (None, "alternate"):
                        link = link or href
                elif child.text:
                    link = link or child.text
            elif name in {"title", "description", "summary", "pubdate", "published", "updated"}:
                fields.setdefault(name, child.text or "")
        url = safe_link(link)
        headline = plain(fields.get("title"), HEADLINE_CHARS)
        if url is None or not headline:
            continue
        stamp = fields.get("pubdate") or fields.get("published") or fields.get("updated")
        items.append(
            FeedItem(
                source=source,
                headline=headline,
                summary=plain(fields.get("description") or fields.get("summary"), SUMMARY_CHARS),
                url=url,
                published=_moment(stamp, now),
            )
        )
        if len(items) == MAX_ITEMS:
            break
    return items


async def fetch(http: httpx.AsyncClient, feed: Feed) -> bytes | None:
    """One feed's bytes, or None (no answer, a status other than 200, too big, a redirect off the
    five sites). The shared client follows redirects by itself: not here."""
    url = feed.url
    for _ in range(MAX_REDIRECTS + 1):
        if safe_link(url) is None:
            return None
        try:
            async with http.stream("GET", url, follow_redirects=False, timeout=TIMEOUT) as response:
                if response.is_redirect:
                    where = response.headers.get("location")
                    url = urljoin(url, where) if where else ""
                    continue
                if response.status_code != 200:
                    return None
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPError:
            return None
    return None


async def read_all(http: httpx.AsyncClient, now: datetime) -> list[FeedItem]:
    """Every feed's items; a feed that fails is skipped (counts only in the log)."""
    items: list[FeedItem] = []
    failed = 0
    for feed in FEEDS:
        data = await fetch(http, feed)
        read = parse_feed(data, feed.name, now) if data is not None else []
        if not read:
            failed += 1
        items.extend(read)
    log.info("News: %d headlines read, %d of %d feeds gave none", len(items), failed, len(FEEDS))
    return items
