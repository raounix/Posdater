"""Feed sources.

Medium, YouTube and a plain blog are all just RSS/Atom behind different URL
shapes, so they are modelled as one thing: a ``kind`` plus a ``value`` that
together resolve to a feed URL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, urlparse

MEDIUM_USER = "medium_user"
MEDIUM_TAG = "medium_tag"
MEDIUM_PUB = "medium_publication"
YOUTUBE = "youtube"
RSS = "rss"

KIND_LABELS = {
    MEDIUM_USER: "Medium account",
    MEDIUM_TAG: "Medium tag",
    MEDIUM_PUB: "Medium publication",
    YOUTUBE: "YouTube channel",
    RSS: "RSS/Atom feed",
}

# Medium handles and tags: conservative allow-lists. Anything outside these
# cannot reshape the URL (no slashes, dots, query strings or encoded traversal).
_HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{1,64}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,64}$")
_PUB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,64}$")
_YT_CHANNEL_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


class InvalidSource(ValueError):
    """The user supplied a value that cannot be turned into a safe feed URL."""


@dataclass(frozen=True)
class Source:
    kind: str
    value: str
    id: int | None = None
    label: str | None = None
    active: bool = True

    @property
    def feed_url(self) -> str:
        return feed_url(self.kind, self.value)

    @property
    def display(self) -> str:
        return self.label or f"{KIND_LABELS.get(self.kind, self.kind)}: {self.value}"


def normalize(kind: str, value: str) -> tuple[str, str]:
    """Validate and canonicalise a ``(kind, value)`` pair.

    Raises :class:`InvalidSource` if the value could not be used to build a
    well-formed feed URL. This is the single choke point that keeps user input
    out of URL structure.
    """
    kind = (kind or "").strip().lower()
    value = (value or "").strip()
    if not value:
        raise InvalidSource("Value cannot be empty.")

    if kind == MEDIUM_USER:
        if not value.startswith("@"):
            value = "@" + value
        if not _HANDLE_RE.match(value):
            raise InvalidSource(
                f"{value!r} is not a Medium handle. Expected @name using letters, "
                "digits, dot, dash or underscore."
            )
        return kind, value.lower()

    if kind == MEDIUM_TAG:
        value = value.lower().replace(" ", "-")
        if not _TAG_RE.match(value):
            raise InvalidSource(f"{value!r} is not a valid Medium tag.")
        return kind, value

    if kind == MEDIUM_PUB:
        value = value.lower().strip("/")
        if not _PUB_RE.match(value):
            raise InvalidSource(f"{value!r} is not a valid Medium publication slug.")
        return kind, value

    if kind == YOUTUBE:
        value = _extract_youtube_channel_id(value)
        return kind, value

    if kind == RSS:
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise InvalidSource(f"{value!r} is not an http(s) URL.")
        return kind, value

    raise InvalidSource(f"Unknown source kind {kind!r}. Known kinds: {', '.join(KIND_LABELS)}")


def _extract_youtube_channel_id(value: str) -> str:
    """Accept a bare channel id or a /channel/UC... URL."""
    if _YT_CHANNEL_RE.match(value):
        return value
    match = re.search(r"/channel/(UC[A-Za-z0-9_-]{22})", value)
    if match:
        return match.group(1)
    raise InvalidSource(
        "Expected a YouTube channel id like UCxxxxxxxxxxxxxxxxxxxxxx (24 chars, "
        "starts with UC), a https://youtube.com/channel/UC... URL, or a channel "
        "page such as https://youtube.com/@name."
    )


_YT_PAGE_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.)?youtube\.com/(@[A-Za-z0-9._-]{1,100}|c/[A-Za-z0-9._-]{1,100}"
    r"|user/[A-Za-z0-9._-]{1,100})/?(?:[?#].*)?$"
)


def youtube_page_url(value: str) -> str | None:
    """The channel page to look the id up on, for a value that is not an id.

    ``@name``, ``youtube.com/@name``, ``/c/name`` and ``/user/name`` all name a
    channel without containing its ``UC…`` id. Returns None for anything else,
    including values that already carry the id.
    """
    value = (value or "").strip()
    if _YT_CHANNEL_RE.match(value) or "/channel/" in value:
        return None
    if re.match(r"^@[A-Za-z0-9._-]{1,100}$", value):
        return f"https://www.youtube.com/{value}"
    match = _YT_PAGE_RE.match(value)
    if match:
        return f"https://www.youtube.com/{match.group(1)}"
    return None


def feed_url(kind: str, value: str) -> str:
    """Build the feed URL for an already-normalised ``(kind, value)``."""
    if kind == MEDIUM_USER:
        return f"https://medium.com/feed/{quote(value, safe='@')}"
    if kind == MEDIUM_TAG:
        return f"https://medium.com/feed/tag/{quote(value, safe='')}"
    if kind == MEDIUM_PUB:
        return f"https://medium.com/feed/{quote(value, safe='')}"
    if kind == YOUTUBE:
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={quote(value, safe='')}"
    if kind == RSS:
        return value
    raise InvalidSource(f"Unknown source kind {kind!r}")


def infer_kind(value: str) -> str | None:
    """Guess the kind from the value alone, or ``None`` if it is ambiguous.

    Lets ``main.py add @securitylit`` work without naming the kind, which is
    how the old CLI's "Add Medium Account" prompt behaved.
    """
    value = (value or "").strip()
    if not value:
        return None
    if value.startswith("@"):
        return MEDIUM_USER
    if _YT_CHANNEL_RE.match(value) or "youtube.com/channel/" in value:
        return YOUTUBE
    if _YT_PAGE_RE.match(value):
        return YOUTUBE
    if value.startswith(("http://", "https://")):
        return MEDIUM_USER if re.match(r"^https?://medium\.com/@", value) else RSS
    return None


def from_feed_url(url: str) -> tuple[str, str]:
    """Map a feed URL (e.g. from an OPML file) back to the most specific kind.

    A Medium or YouTube feed becomes the matching first-class source, so it
    dedupes against what you already follow; anything else is plain RSS.
    """
    url = (url or "").strip()
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    if host in ("medium.com", "www.medium.com") and path.startswith("/feed/"):
        rest = path[len("/feed/"):]
        if rest.startswith("tag/"):
            return normalize(MEDIUM_TAG, rest[4:])
        if rest.startswith("@"):
            return normalize(MEDIUM_USER, rest)
        if rest and "/" not in rest:
            return normalize(MEDIUM_PUB, rest)
    if host.endswith("youtube.com") and path == "/feeds/videos.xml":
        match = re.search(r"channel_id=(UC[A-Za-z0-9_-]{22})", parsed.query)
        if match:
            return YOUTUBE, match.group(1)
    return normalize(RSS, url)
