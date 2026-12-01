"""Mute and require rules: keep a busy tag from drowning you.

* ``mute`` -- a post matching the phrase is dropped (globally, or for one source).
* ``require`` -- for that source, a post must match at least one of its
  require phrases to get through. Turns "every machine-learning post on
  Medium" into "the ones that mention transformers".

Matching is case-insensitive on whole words, so muting ``AI`` does not also
mute "maintain". It looks at the title, the author and the excerpt.

A filtered post is still stored -- as read and never delivered -- so it is
not re-evaluated as "new" on every fetch, and it is still findable in *All*.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from .feeds import Post


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern:
    return re.compile(rf"(?<!\w){re.escape(pattern)}(?!\w)", re.IGNORECASE)


def matches(pattern: str, text: str) -> bool:
    return bool(_compile(pattern).search(text))


def _haystack(post: Post) -> str:
    return " \n ".join(x for x in (post.title, post.author, post.summary) if x)


def split(posts: Iterable[Post], rules: list[dict]) -> tuple[list[Post], list[Post]]:
    """Return ``(kept, filtered)``."""
    posts = list(posts)
    if not rules:
        return posts, []
    global_mutes = [r["pattern"] for r in rules if r["action"] == "mute" and r["source_id"] is None]
    source_mutes: dict[int, list[str]] = {}
    requires: dict[int, list[str]] = {}
    for rule in rules:
        if rule["source_id"] is None:
            continue
        bucket = source_mutes if rule["action"] == "mute" else requires
        bucket.setdefault(rule["source_id"], []).append(rule["pattern"])

    kept, filtered = [], []
    for post in posts:
        text = _haystack(post)
        mutes = global_mutes + source_mutes.get(post.source_id, [])
        needed = requires.get(post.source_id)
        if any(matches(p, text) for p in mutes) or (
                needed and not any(matches(p, text) for p in needed)):
            filtered.append(post)
        else:
            kept.append(post)
    return kept, filtered
