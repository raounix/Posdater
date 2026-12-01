"""The daily reading plan: decide what to read before the free moment comes.

Free time at work comes in unpredictable gaps, and a list of eighty unread
posts turns every gap into choosing instead of reading. So each day gets a
short list picked in advance -- three posts by default -- and that list, not
the unread count, is the day's goal.

* **Topics.** Each source can carry a topic ("security", "javascript"), and
  each weekday can be given one. Monday is security, Tuesday is JavaScript:
  one subject a day instead of jumping between five.
* **Picking.** Saved posts first, then posts with a real body that fit in a
  coffee break, then the newest; at most one per source while there is a
  choice. If the day's topic runs dry the rest is filled from anywhere.
* **Done** means read. However it happened -- the web reader, Telegram, the
  CLI -- reading a planned post ticks it off.
* **Streak.** Consecutive days whose plan was finished. A day with no plan
  (nothing was unread, or the timer did not run) is skipped, not a break.

Dates are the machine's local calendar day: "today" is when you are at work,
not UTC.
"""

from __future__ import annotations

import html
import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

from .store import Store

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

SETTINGS_KEY = "plan_settings"

# Characters of stored HTML per minute of reading: ~230 words a minute, ~6
# characters a word, and markup is roughly a third of a Medium body.
CHARS_PER_MINUTE = 230 * 6 / 0.65
# A body shorter than this is a teaser (Medium tag feeds), not the post.
TEASER_CHARS = 1500


@dataclass
class PlanSettings:
    size: int = 3
    max_minutes: int = 20           # posts longer than this are picked last
    expire_days: int = 0            # 0 = never let old unread posts go
    schedule: dict[str, str | None] = field(default_factory=dict)  # "0".."6" -> topic

    def topic_for(self, day: date) -> str | None:
        return self.schedule.get(str(day.weekday())) or None


def load_settings(store: Store) -> PlanSettings:
    raw = store.get_meta(SETTINGS_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    settings = PlanSettings()
    for key in ("size", "max_minutes", "expire_days"):
        if isinstance(data.get(key), int):
            setattr(settings, key, data[key])
    if isinstance(data.get("schedule"), dict):
        settings.schedule = {str(k): (v or None) for k, v in data["schedule"].items()
                             if str(k) in {str(i) for i in range(7)}}
    return settings


def save_settings(store: Store, size: int | None = None, max_minutes: int | None = None,
                  expire_days: int | None = None,
                  schedule: dict | None = None) -> PlanSettings:
    settings = load_settings(store)
    if size is not None:
        if not 1 <= size <= 10:
            raise ValueError("Posts per day must be between 1 and 10.")
        settings.size = size
    if max_minutes is not None:
        if not 3 <= max_minutes <= 120:
            raise ValueError("Longest post must be between 3 and 120 minutes.")
        settings.max_minutes = max_minutes
    if expire_days is not None:
        if not 0 <= expire_days <= 365:
            raise ValueError("Expiry must be between 0 (never) and 365 days.")
        settings.expire_days = expire_days
    if schedule is not None:
        clean = {}
        for key, topic in schedule.items():
            if str(key) not in {str(i) for i in range(7)}:
                raise ValueError(f"Unknown weekday {key!r}; use 0 (Monday) to 6 (Sunday).")
            topic = " ".join((topic or "").split()).lower()[:40]
            clean[str(key)] = topic or None
        settings.schedule = clean
    store.set_meta(SETTINGS_KEY, json.dumps(asdict(settings)))
    # For sync: the newer settings win between this machine and the phone.
    store.set_meta("plan_settings_changed", str(int(datetime.now(timezone.utc).timestamp() * 1000)))
    return settings


def today() -> date:
    return datetime.now().date()


def minutes(body_chars: int | None) -> int | None:
    """Estimated reading time, or None when only a teaser is stored."""
    if not body_chars or body_chars < TEASER_CHARS:
        return None
    return max(1, round(body_chars / CHARS_PER_MINUTE))


def _age_days(post: dict, now: datetime) -> float:
    stamp = post.get("published") or post.get("first_seen")
    try:
        then = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return 30.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (now - then).total_seconds() / 86400)


def _score(post: dict, settings: PlanSettings, now: datetime) -> float:
    score = 0.0
    if post["starred"]:
        score += 100                      # you already said you want this one
    mins = minutes(post.get("body_chars"))
    if mins is not None:
        score += 10 if mins <= settings.max_minutes else -15
    score -= min(_age_days(post, now), 30) * 0.5
    return score


def pick(candidates: list[dict], settings: PlanSettings, topic_ids: set[int] | None,
         exclude: set[str] = frozenset()) -> list[str]:
    """Choose the day's guids. Pure: the store is not touched."""
    now = datetime.now(timezone.utc)
    pool = [c for c in candidates if c["guid"] not in exclude]
    pool.sort(key=lambda c: _score(c, settings, now), reverse=True)

    def take(group: list[dict], chosen: list[str]) -> None:
        # First pass: one per source, so a day is not three posts by one author.
        used = {c["source_id"] for c in pool if c["guid"] in chosen}
        for c in group:
            if len(chosen) >= settings.size:
                return
            if c["guid"] not in chosen and c["source_id"] not in used:
                chosen.append(c["guid"])
                used.add(c["source_id"])
        for c in group:
            if len(chosen) >= settings.size:
                return
            if c["guid"] not in chosen:
                chosen.append(c["guid"])

    chosen: list[str] = []
    if topic_ids is not None:
        take([c for c in pool if c["source_id"] in topic_ids], chosen)
    take(pool, chosen)  # no topic, or the topic ran dry: fill from anywhere
    return chosen


def build(store: Store, day: date | None = None, rebuild: bool = False) -> dict:
    """Make sure ``day`` has a plan, then return its status.

    Idempotent: an existing plan is kept unless ``rebuild``. Rebuilding keeps
    what you already read that day and re-picks only the rest.
    """
    day = day or today()
    key = day.isoformat()
    settings = load_settings(store)
    if settings.expire_days:
        store.expire_unread(settings.expire_days)

    if rebuild or not store.has_plan(key):
        topic = settings.topic_for(day)
        topic_ids = store.source_ids_for_topic(topic) if topic else None
        kept = [p["guid"] for p in store.plan_items(key) if p["read"]] if rebuild else []
        # Do not hand back what an earlier plan this week already offered and
        # you skipped -- unless there is nothing else.
        week_ago = (day - timedelta(days=7)).isoformat()
        offered = store.planned_guids(week_ago) - set(kept)
        if rebuild:
            offered |= {p["guid"] for p in store.plan_items(key)}
        candidates = store.plan_candidates()
        need = PlanSettings(**{**asdict(settings), "size": max(0, settings.size - len(kept))})
        fresh = pick(candidates, need, topic_ids, exclude=offered | set(kept)) if need.size else []
        if len(fresh) < need.size:
            fresh += pick(candidates, PlanSettings(**{**asdict(need), "size": need.size - len(fresh)}),
                          topic_ids, exclude=set(kept) | set(fresh))
        if kept or fresh:
            # An automatic plan is stamped with the start of its day, a
            # deliberate rebuild with now. Synced with the phone, a rebuild
            # wins over an automatic plan, and two automatic plans of the
            # same day tie (the desktop's is kept) instead of the later one
            # silently replacing the list you already started reading.
            day_start = int(datetime.combine(day, datetime.min.time()).timestamp() * 1000)
            store.save_plan(key, kept + fresh, topic, changed_at=None if rebuild else day_start)
    return status(store, day)


def replace(store: Store, guid: str, day: date | None = None) -> dict:
    """Swap one planned post for another candidate from the same topic."""
    day = day or today()
    key = day.isoformat()
    settings = load_settings(store)
    topic = settings.topic_for(day)
    topic_ids = store.source_ids_for_topic(topic) if topic else None
    current = {p["guid"] for p in store.plan_items(key)}
    if guid not in current:
        raise ValueError("That post is not in the plan.")
    week_ago = (day - timedelta(days=7)).isoformat()
    exclude = current | store.planned_guids(week_ago)
    one = PlanSettings(**{**asdict(settings), "size": 1})
    choice = pick(store.plan_candidates(), one, topic_ids, exclude) or \
        pick(store.plan_candidates(), one, topic_ids, current)
    if not choice:
        raise ValueError("Nothing else unread to swap in.")
    store.replace_in_plan(key, guid, choice[0])
    return status(store, day)


def streak(store: Store, day: date | None = None) -> int:
    """Finished days in a row, ending today (if finished) or yesterday."""
    day = day or today()
    count = 0
    for row in store.plan_days(day.isoformat()):
        finished = row["total"] and row["done"] >= row["total"]
        if row["day"] == day.isoformat() and not finished:
            continue          # today is still in progress; it does not break anything
        if not finished:
            break
        count += 1
    return count


def status(store: Store, day: date | None = None) -> dict:
    day = day or today()
    settings = load_settings(store)
    items = store.plan_items(day.isoformat())
    for item in items:
        item["minutes"] = minutes(item.pop("body_chars", None))
    done = sum(1 for i in items if i["read"])
    left = [i for i in items if not i["read"]]
    topic = items[0]["plan_topic"] if items else settings.topic_for(day)
    return {
        "day": day.isoformat(),
        "weekday": WEEKDAYS[day.weekday()],
        "topic": topic,
        "items": items,
        "total": len(items),
        "done": done,
        "complete": bool(items) and done == len(items),
        "minutes_left": sum(i["minutes"] or 5 for i in left),
        "streak": streak(store, day),
    }


# ------------------------------------------------------------------ Telegram


def _line(n: int, item: dict) -> str:
    mins = f"{item['minutes']} min" if item["minutes"] else "short"
    mark = "✅ <s>" if item["read"] else ""
    end = "</s>" if item["read"] else ""
    source = f" · {html.escape(item['source_value'])}" if item.get("source_value") else ""
    return (f"{n}. {mark}<a href=\"{html.escape(item['url'], quote=True)}\">"
            f"{html.escape(item['title'])}</a>{end}\n    <i>{mins}{source}</i>")


def keyboard(plan: dict) -> dict | None:
    """One ✓ per post; tapping marks it read and the row updates in place."""
    if not plan["items"]:
        return None
    if plan["complete"]:
        label = f"🎉 Done for today · 🔥 {plan['streak']}" if plan["streak"] else "🎉 Done for today"
        return {"inline_keyboard": [[{"text": label, "callback_data": "noop"}]]}
    row = [{"text": f"✅ {n}" if i["read"] else f"✓ {n}",
            "callback_data": "noop" if i["read"] else f"p:{i['id']}"}
           for n, i in enumerate(plan["items"], 1)]
    return {"inline_keyboard": [row]}


def morning_message(plan: dict) -> str:
    topic = f" — {html.escape(plan['topic'].title())}" if plan["topic"] else ""
    head = f"📚 <b>Today's reading{topic}</b>"
    bits = [f"{plan['total']} post{'s' if plan['total'] != 1 else ''}",
            f"about {plan['minutes_left']} min"]
    if plan["streak"]:
        bits.append(f"🔥 {plan['streak']}-day streak")
    lines = [head, " · ".join(bits), ""]
    lines += [_line(n, i) for n, i in enumerate(plan["items"], 1)]
    lines += ["", "<i>Got 10 minutes? Read one. Got 5? Save or skip a few in the app.</i>"]
    return "\n".join(lines)


def reminder_message(plan: dict) -> str | None:
    left = [(n, i) for n, i in enumerate(plan["items"], 1) if not i["read"]]
    if not left:
        return None
    head = (f"⏰ <b>{len(left)} of {plan['total']} left today</b> · about "
            f"{plan['minutes_left']} min")
    if plan["streak"]:
        head += f" · keep the 🔥 {plan['streak']}-day streak"
    return "\n".join([head, ""] + [_line(n, i) for n, i in left])
