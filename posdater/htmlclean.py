"""Turn feed HTML into something safe to show inside the web UI's reader.

Feed bodies are written by strangers and rendered in our own origin, so this is
an allow-list, not a block-list: only the tags and attributes below survive,
every URL must be http(s), and the contents of script-like elements are dropped
whole rather than unwrapped. The page also ships a Content-Security-Policy that
forbids inline script, so a miss here still cannot execute anything.

Standard library only, like the rest of the core.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

ALLOWED_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "cite", "code", "dd", "del",
    "details", "dl", "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4",
    "h5", "h6", "hr", "i", "img", "ins", "kbd", "li", "mark", "ol", "p", "pre",
    "q", "s", "small", "strong", "sub", "summary", "sup", "table", "tbody", "td",
    "tfoot", "th", "thead", "tr", "u", "ul",
}
VOID_TAGS = {"br", "hr", "img"}
# Everything inside these is discarded, not just the tags themselves.
DROP_WITH_CONTENT = {
    "script", "style", "iframe", "object", "embed", "noscript", "template",
    "svg", "math", "form", "button", "select", "textarea", "head", "title",
}
ALLOWED_ATTRS = {
    "a": {"href", "title"},
    "img": {"src", "alt", "title", "width", "height"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
    "abbr": {"title"},
}
URL_ATTRS = {"href", "src"}

MAX_CONTENT_CHARS = 300_000


def safe_url(raw: str | None, base: str | None = None) -> str | None:
    if not raw:
        return None
    raw = raw.strip()
    if base:
        raw = urljoin(base, raw)
    scheme = urlparse(raw).scheme.lower()
    return raw if scheme in ("http", "https") else None


class _Sanitizer(HTMLParser):
    def __init__(self, base: str | None) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.out: list[str] = []
        self.open: list[str] = []
        self.dropping = 0
        self.first_image: str | None = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT:
            if tag not in VOID_TAGS:
                self.dropping += 1
            return
        if self.dropping or tag not in ALLOWED_TAGS:
            return
        kept = []
        allowed = ALLOWED_ATTRS.get(tag, set())
        for name, value in attrs:
            name = (name or "").lower()
            if name not in allowed or value is None:
                continue
            if name in URL_ATTRS:
                value = safe_url(value, self.base)
                if value is None:
                    continue
            elif name in ("width", "height", "colspan", "rowspan") and not value.isdigit():
                continue
            kept.append(f' {name}="{html.escape(value, quote=True)}"')
        if tag == "img":
            if not any(k.startswith(" src=") for k in kept):
                return
            # Medium's tracking pixel: a 1x1 image at the end of every post.
            if ' width="1"' in kept or "/_/stat?" in "".join(kept):
                return
            if self.first_image is None:
                self.first_image = next(
                    html.unescape(k[6:-1]) for k in kept if k.startswith(" src="))
            kept.append(' loading="lazy" referrerpolicy="no-referrer"')
        if tag == "a":
            kept.append(' target="_blank" rel="noopener noreferrer nofollow"')
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag not in VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        tag = tag.lower()
        if tag not in VOID_TAGS and self.open and self.open[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT:
            self.dropping = max(0, self.dropping - 1)
            return
        if self.dropping or tag not in self.open:
            return
        # Close anything left open inside it, so the output is always balanced.
        while self.open:
            top = self.open.pop()
            self.out.append(f"</{top}>")
            if top == tag:
                break

    def handle_data(self, data):
        if not self.dropping:
            self.out.append(html.escape(data, quote=False))

    def result(self) -> str:
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out).strip()


def sanitize(raw: str | None, base: str | None = None) -> tuple[str, str | None]:
    """Return ``(clean_html, first_image_url)``."""
    if not raw:
        return "", None
    parser = _Sanitizer(base)
    try:
        parser.feed(raw[:MAX_CONTENT_CHARS])
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML degrades to its text
        return html.escape(to_text(raw)), None
    return parser.result(), parser.first_image


class _TextOnly(HTMLParser):
    BLOCK = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.dropping = 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_WITH_CONTENT:
            self.dropping += 1
        elif tag in self.BLOCK:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in DROP_WITH_CONTENT:
            self.dropping = max(0, self.dropping - 1)

    def handle_data(self, data):
        if not self.dropping:
            self.parts.append(data)


def to_text(raw: str | None) -> str:
    """Plain text of an HTML fragment, whitespace collapsed."""
    if not raw:
        return ""
    if "<" not in raw and "&" not in raw:
        return re.sub(r"\s+", " ", raw).strip()
    parser = _TextOnly()
    try:
        parser.feed(raw[:MAX_CONTENT_CHARS])
        parser.close()
    except Exception:  # noqa: BLE001
        return re.sub(r"<[^>]*>", " ", raw)
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()


def excerpt(raw: str | None, limit: int = 280) -> str:
    text = to_text(raw)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:-– ") + "…"


def reading_minutes(clean_html: str) -> int:
    words = len(to_text(clean_html).split())
    return max(1, round(words / 230)) if words else 0
