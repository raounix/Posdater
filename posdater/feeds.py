"""Fetch and parse RSS 2.0 / Atom feeds using only the standard library."""

from __future__ import annotations

import html
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import requests

from . import config
from .htmlclean import excerpt, safe_url as _safe_media_url, sanitize, to_text
from .sources import Source

log = logging.getLogger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"
MEDIA = "{http://search.yahoo.com/mrss/}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"

# Feeds are a few hundred KB at most; refuse anything wildly larger rather than
# handing an unbounded document to the XML parser.
MAX_FEED_BYTES = 8 * 1024 * 1024

# Medium answers 429 quickly when a lot of feeds are pulled back to back.
MAX_ATTEMPTS = 3
BACKOFF_BASE = 3.0
MAX_BACKOFF = 60.0

# Once a host has rate-limited us this many times in a row, stop trying it for
# the rest of the run. Retrying every remaining feed individually turns a
# throttled pass into a half-hour of sleeping for no new data; the sources that
# get skipped keep their state and are simply picked up on the next run.
HOST_FAILURE_THRESHOLD = 3

# Medium rate-limits per host, not per connection, so firing four workers at it
# just earns four 429s. Requests to one host are serialised and spaced out;
# different hosts still run in parallel.
HOST_MIN_INTERVAL = float(os.environ.get("POSDATER_HOST_INTERVAL", "1.5"))

_host_locks: dict[str, threading.Lock] = {}
_host_last: dict[str, float] = {}
_host_strikes: dict[str, int] = {}
_registry_lock = threading.Lock()


def reset_host_state() -> None:
    """Clear throttle bookkeeping. Called at the start of each fetch pass."""
    with _registry_lock:
        _host_strikes.clear()


def _host_of(url: str) -> str:
    return urlparse(url).netloc.lower()


def _record_strike(url: str) -> None:
    with _registry_lock:
        _host_strikes[_host_of(url)] = _host_strikes.get(_host_of(url), 0) + 1


def _clear_strikes(url: str) -> None:
    with _registry_lock:
        _host_strikes.pop(_host_of(url), None)


def _circuit_open(url: str) -> bool:
    with _registry_lock:
        return _host_strikes.get(_host_of(url), 0) >= HOST_FAILURE_THRESHOLD


@contextmanager
def _host_slot(url: str):
    """Serialise and space out requests to a single host."""
    host = urlparse(url).netloc.lower()
    with _registry_lock:
        lock = _host_locks.setdefault(host, threading.Lock())
    with lock:
        gap = time.monotonic() - _host_last.get(host, 0.0)
        if gap < HOST_MIN_INTERVAL:
            time.sleep(HOST_MIN_INTERVAL - gap)
        try:
            yield
        finally:
            _host_last[host] = time.monotonic()


@dataclass(frozen=True)
class FetchProgress:
    """Reported once per source, as soon as that source finishes."""

    done: int
    total: int
    source: Source
    found: int
    error: str | None
    posts: list["Post"]

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class Post:
    guid: str
    title: str
    url: str
    author: str | None = None
    published: str | None = None  # ISO-8601 UTC
    source_id: int | None = None
    # SQLite rowid, set only when the post was read back out of the store.
    # Telegram callback_data is capped at 64 bytes and a fifth of the guids are
    # longer than that, so the row id is what travels in an inline button.
    row_id: int | None = None
    # Plain-text excerpt, sanitised HTML body, and a lead image -- whatever the
    # feed carried. All optional: plenty of feeds publish titles only.
    summary: str | None = None
    content: str | None = None
    image: str | None = None


class FeedError(RuntimeError):
    """A feed could not be retrieved or parsed."""


class HostRateLimited(FeedError):
    """The host is throttling us; remaining feeds on it are skipped this run."""


def _text(element: ET.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value or None


def _to_iso(raw: str | None) -> str | None:
    """Normalise an RSS (RFC 2822) or Atom (ISO 8601) date to ISO-8601 UTC."""
    if not raw:
        return None
    raw = raw.strip()
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            parsed = parse(raw)
        except (TypeError, ValueError):
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    log.debug("Unparseable date %r", raw)
    return None


def _safe_url(raw: str | None) -> str | None:
    """Only http(s) links survive.

    Post URLs come from remote feeds and end up in an href, so a feed that
    publishes ``javascript:`` or ``data:`` must not be able to hand the browser
    a live scheme.
    """
    if not raw:
        return None
    scheme = urlparse(raw.strip()).scheme.lower()
    return raw.strip() if scheme in ("http", "https") else None


def parse(xml_bytes: bytes) -> list[Post]:
    """Parse feed bytes into posts. Accepts both RSS 2.0 and Atom."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise FeedError(f"malformed XML: {exc}") from exc

    if root.tag == f"{ATOM}feed":
        return [p for p in (_atom_entry(e) for e in root.findall(f"{ATOM}entry")) if p]
    return [p for p in (_rss_item(i) for i in root.iter("item")) if p]


def _rss_item(item: ET.Element) -> Post | None:
    title = _text(item.find("title"))
    url = _safe_url(_text(item.find("link")))
    if not title or not url:
        return None
    # <guid> is the publisher's stable identity for the post; the link is the
    # fallback. The title is deliberately never used -- editing a title must not
    # resurrect a post you have already seen.
    guid = _text(item.find("guid")) or url
    description = _text(item.find("description"))
    body = _text(item.find(f"{CONTENT}encoded")) or description
    summary, content, image = _body_fields(description or body, body, url)
    return Post(
        guid=guid,
        title=title,
        url=url,
        author=_text(item.find(f"{DC}creator")) or _text(item.find("author")),
        published=_to_iso(_text(item.find("pubDate"))),
        summary=summary,
        content=content,
        image=_media_image(item) or image,
    )


# Medium closes every excerpt with "Continue reading on Medium »".
_CONTINUE_READING = re.compile(r"\s*Continue reading on .{1,120}?»\s*$")


def _body_fields(summary_src: str | None, body_src: str | None,
                 base: str) -> tuple[str | None, str | None, str | None]:
    """Excerpt, sanitised body, and the body's first image."""
    content, image = sanitize(body_src, base) if body_src else ("", None)
    summary = excerpt(_CONTINUE_READING.sub("", to_text(summary_src))) if summary_src else ""
    return summary or None, content or None, image


def _media_image(element: ET.Element) -> str | None:
    """A thumbnail from Media RSS or an image enclosure, if the feed has one."""
    for el in element.iter():
        if el.tag == f"{MEDIA}thumbnail" and _safe_media_url(el.get("url")):
            return _safe_media_url(el.get("url"))
    for el in element.iter():
        if el.tag == f"{MEDIA}content" and (el.get("medium") == "image"
                                            or (el.get("type") or "").startswith("image/")):
            if _safe_media_url(el.get("url")):
                return _safe_media_url(el.get("url"))
    for el in element.findall("enclosure"):
        if (el.get("type") or "").startswith("image/") and _safe_media_url(el.get("url")):
            return _safe_media_url(el.get("url"))
    return None


def _atom_entry(entry: ET.Element) -> Post | None:
    title = _text(entry.find(f"{ATOM}title"))
    url = None
    for link in entry.findall(f"{ATOM}link"):
        rel = link.get("rel", "alternate")
        if rel == "alternate" and _safe_url(link.get("href")):
            url = _safe_url(link.get("href"))
            break
    if not title or not url:
        return None
    guid = _text(entry.find(f"{ATOM}id")) or url
    author_el = entry.find(f"{ATOM}author")
    author = _text(author_el.find(f"{ATOM}name")) if author_el is not None else None
    published = _to_iso(
        _text(entry.find(f"{ATOM}published")) or _text(entry.find(f"{ATOM}updated"))
    )
    summary_src = _text(entry.find(f"{ATOM}summary"))
    body_src = _text(entry.find(f"{ATOM}content"))
    group = entry.find(f"{MEDIA}group")
    if group is not None and not (summary_src or body_src):
        # YouTube: the description lives in media:group, as plain text.
        desc = _text(group.find(f"{MEDIA}description"))
        if desc:
            summary_src = desc
            body_src = "".join(f"<p>{html.escape(line)}</p>"
                               for line in desc.splitlines() if line.strip())
    summary, content, image = _body_fields(summary_src or body_src, body_src or summary_src, url)
    return Post(guid=guid, title=title, url=url, author=author, published=published,
                summary=summary, content=content, image=_media_image(entry) or image)


def _get(url: str, getter) -> bytes:
    """GET a feed, retrying on rate limits and transient server errors.

    ``Retry-After`` is honoured when the server sends one; otherwise the wait
    grows exponentially. A 4xx that is not 429 is permanent and fails at once.
    """
    if _circuit_open(url):
        raise HostRateLimited(f"{_host_of(url)} is rate-limiting; skipped this run")

    last: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = None
        try:
            with _host_slot(url):
                response = getter.get(
                    url,
                    timeout=config.HTTP_TIMEOUT,
                    headers={
                        "User-Agent": config.USER_AGENT,
                        "Accept": "application/rss+xml, application/atom+xml, "
                                  "application/xml;q=0.9, */*;q=0.8",
                    },
                    stream=True,
                )
            status = response.status_code
            if status == 429 or status >= 500:
                retry_after = response.headers.get("Retry-After")
                wait = min(MAX_BACKOFF, float(retry_after) if (retry_after or "").isdigit()
                           else BACKOFF_BASE * 2 ** (attempt - 1))
                last = FeedError(f"HTTP {status}")
                if attempt < MAX_ATTEMPTS and not _circuit_open(url):
                    log.info("%s -> HTTP %s, waiting %.0fs (attempt %s/%s)",
                             url, status, wait, attempt, MAX_ATTEMPTS)
                    time.sleep(wait)
                    continue
                if status == 429:
                    _record_strike(url)
                raise FeedError(f"HTTP {status} after {attempt} attempt(s)")
            response.raise_for_status()
            _clear_strikes(url)

            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > MAX_FEED_BYTES:
                raise FeedError(f"feed is {declared} bytes, over the {MAX_FEED_BYTES} cap")
            body = response.raw.read(MAX_FEED_BYTES + 1, decode_content=True)
            if len(body) > MAX_FEED_BYTES:
                raise FeedError(f"feed exceeds the {MAX_FEED_BYTES} byte cap")
            return body
        except requests.RequestException as exc:
            last = exc
            if attempt == MAX_ATTEMPTS:
                break
            wait = min(MAX_BACKOFF, BACKOFF_BASE * 2 ** (attempt - 1))
            log.info("%s -> %s, retrying in %.0fs", url, type(exc).__name__, wait)
            time.sleep(wait)
        finally:
            if response is not None:
                response.close()
    raise FeedError(f"request failed: {last}")


def fetch(source: Source, session: requests.Session | None = None) -> list[Post]:
    """Fetch and parse one source. Raises :class:`FeedError` on any failure."""
    body = _get(source.feed_url, session or requests)
    return [replace(p, source_id=source.id) for p in parse(body)]


def fetch_all(
    sources: list[Source],
    on_progress: Callable[[FetchProgress], None] | None = None,
) -> tuple[list[Post], list[tuple[Source, str]]]:
    """Fetch every source concurrently.

    Returns ``(posts, failures)``. One broken feed never prevents the others
    from being delivered -- it is reported and the run continues.

    ``on_progress`` is called once per source as it finishes, in completion
    order, so callers can render a live progress display instead of blocking
    silently for a minute.
    """
    posts: list[Post] = []
    failures: list[tuple[Source, str]] = []
    if not sources:
        return posts, failures
    reset_host_state()

    total = len(sources)
    done = 0
    workers = max(1, min(config.HTTP_WORKERS, total))
    with requests.Session() as session, ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(fetch, s, session): s for s in sources}
        for future in as_completed(futures):
            source = futures[future]
            found, error = [], None
            try:
                found = future.result()
                posts.extend(found)
            except FeedError as exc:
                error = str(exc)
                failures.append((source, error))
                log.warning("%s: %s", source.display, exc)
            except Exception as exc:  # noqa: BLE001 - one bad feed must not kill the run
                error = repr(exc)
                failures.append((source, error))
                log.exception("%s: unexpected failure", source.display)
            done += 1
            if on_progress:
                on_progress(FetchProgress(
                    done=done, total=total, source=source,
                    found=len(found), error=error, posts=found,
                ))
    return posts, failures


class _FeedLinkParser(HTMLParser):
    """Collects <link rel="alternate" type="application/rss+xml"> hrefs."""

    FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/feed+json")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "link":
            return
        attr = {k.lower(): (v or "") for k, v in attrs}
        if "alternate" not in attr.get("rel", "").lower():
            return
        if attr.get("type", "").lower() in self.FEED_TYPES and attr.get("href"):
            self.hrefs.append(attr["href"])


# Paths tried when a page advertises no feed of its own.
COMMON_FEED_PATHS = ("/feed", "/feed/", "/rss", "/rss.xml", "/atom.xml", "/index.xml", "/feed.xml")


def _looks_like_feed(body: bytes) -> bool:
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return False
    return root.tag in ("rss", f"{ATOM}feed") or root.find("channel") is not None


def _feed_entry_count(body: bytes) -> int:
    """Entries in a feed body, or -1 if it is not a feed at all.

    Used to break ties between candidate URLs: GitHub answers releases.atom
    with a valid but *empty* feed for a repo that has no releases, and picking
    that over its populated commits.atom would silence the source entirely.
    """
    if not _looks_like_feed(body):
        return -1
    try:
        return len(parse(body))
    except FeedError:
        return 0


def discover_feed_url(url: str, session: requests.Session | None = None) -> str:
    """Resolve a site URL to its feed URL.

    Accepts a URL that is already a feed, a page that advertises one via
    ``<link rel="alternate">``, or a site that merely serves one at a
    conventional path. Raises :class:`FeedError` if none of those pan out.
    """
    getter = session or requests
    headers = {"User-Agent": config.USER_AGENT}

    def get(candidate: str) -> bytes | None:
        try:
            return _get(candidate, getter)
        except FeedError:
            return None

    body = get(url)
    if body and _looks_like_feed(body):
        return url

    if body:
        parser = _FeedLinkParser()
        try:
            parser.feed(body.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - malformed HTML must not abort discovery
            parser.hrefs = []
        for href in parser.hrefs:
            candidate = urljoin(url, href)
            found = get(candidate)
            if found and _looks_like_feed(found):
                return candidate

    # A feed with entries always beats a valid-but-empty one.
    empty_fallback = None
    for candidate in _candidate_paths(url):
        found = get(candidate)
        if not found:
            continue
        count = _feed_entry_count(found)
        if count > 0:
            return candidate
        if count == 0 and empty_fallback is None:
            empty_fallback = candidate
    if empty_fallback:
        log.info("%s only has empty feeds; using %s", url, empty_fallback)
        return empty_fallback

    raise FeedError(f"no RSS or Atom feed found at {url}")


def _candidate_paths(url: str) -> list[str]:
    """Conventional feed locations, relative to both the page and the site root.

    A blog at ``https://site.com/blog/`` may serve its feed at
    ``/blog/feed`` or at ``/feed``, so both are worth a try. GitHub project
    pages get their ``.atom`` endpoints too.
    """
    parsed = urlparse(url)
    base = url if url.endswith("/") else url + "/"
    root = f"{parsed.scheme}://{parsed.netloc}"

    candidates = []
    for path in COMMON_FEED_PATHS:
        candidates.append(urljoin(base, path.lstrip("/")))
        candidates.append(root + path)
    if parsed.netloc.endswith("github.com"):
        # Releases and tags are announcements; commits.atom is one entry per
        # commit ("Update writeups.csv"), which is noise in a reading list.
        candidates += [base + "releases.atom", base + "tags.atom", base + "commits.atom"]

    seen, unique = {url}, []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


_YT_ID_PATTERNS = (
    re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"externalId":"(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"channelId":"(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'<meta itemprop="(?:channelId|identifier)" content="(UC[A-Za-z0-9_-]{22})"'),
)
MAX_PAGE_BYTES = 3 * 1024 * 1024


def resolve_youtube_channel(page_url: str, session: requests.Session | None = None) -> str:
    """Read the ``UC…`` channel id out of a channel page (``/@handle``, ``/c/…``).

    YouTube only publishes feeds by channel id, and a handle URL does not
    contain one -- but the page itself does, in its canonical link. The
    consent cookie keeps EU visitors from getting an interstitial instead.
    """
    if _host_of(page_url) not in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        raise FeedError(f"{page_url} is not a youtube.com URL")
    getter = session or requests
    try:
        response = getter.get(
            page_url, timeout=config.HTTP_TIMEOUT, stream=True,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Posdater",
                     "Accept-Language": "en"},
            cookies={"CONSENT": "YES+1", "SOCS": "CAI"},
        )
        try:
            response.raise_for_status()
            body = response.raw.read(MAX_PAGE_BYTES, decode_content=True)
        finally:
            response.close()
    except requests.RequestException as exc:
        raise FeedError(f"could not open {page_url}: {exc}") from exc
    text = body.decode("utf-8", errors="replace")
    for pattern in _YT_ID_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1)
    raise FeedError(f"no channel id found on {page_url}")
