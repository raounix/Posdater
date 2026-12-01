#!/usr/bin/env python3
"""Posdater command line interface.

Run with no arguments for an interactive menu, or use the subcommands directly
so the tool can be scripted and put in a cron job / systemd timer.
"""

from __future__ import annotations

import argparse
import logging
import sys

from posdater import config, listener, migrate, plan, service, sync
from posdater.config import ConfigError
from posdater.feeds import FeedError
from posdater.lock import AlreadyRunning
from posdater.notify import ConsoleNotifier, TelegramNotifier
from posdater.progress import SendProgress, Spinner, TerminalProgress
from posdater.sources import (
    KIND_LABELS,
    MEDIUM_PUB,
    MEDIUM_TAG,
    MEDIUM_USER,
    RSS,
    YOUTUBE,
    InvalidSource,
    infer_kind,
)
from posdater.store import Store


def _setup_logging(verbose: bool) -> None:
    # WARNING by default: the INFO records go to stderr, which is where the
    # progress bar draws, and every log line would smear across the bar. The
    # bar plus the closing summary already say everything INFO was saying.
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s" if verbose else "%(message)s",
    )


# --------------------------------------------------------------------- commands


def cmd_list(store: Store, args) -> int:
    sources = store.sources(active_only=False)
    if not sources:
        print("Not following anything yet. Try:  main.py add medium_tag python")
        return 0
    width = max(len(s.kind) for s in sources)
    for source in sources:
        print(f"  {source.id:>3}  {source.kind:<{width}}  {source.value}")
    stats = store.stats()
    print(f"\n{stats['sources']} source(s), {stats['unread']} unread, {stats['pending']} pending delivery.")
    return 0


def cmd_add(store: Store, args) -> int:
    kind, value = args.kind, args.value
    if value is None:
        # Single argument given: it landed in `kind`, so infer the real kind.
        kind, value = None, args.kind
    if kind is None:
        kind = infer_kind(value)
        if kind is None:
            print(f"Cannot tell what {value!r} is. Name the kind explicitly, e.g.\n"
                  f"  main.py add medium_tag {value}", file=sys.stderr)
            return 2
    args = argparse.Namespace(kind=kind, value=value, backfill=args.backfill)
    try:
        with Spinner(f"Reading the feed for {value}"):
            source, seen, pending = service.add_source(
                store, args.kind, args.value, backfill=args.backfill)
    except (InvalidSource, FeedError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Following {source.display}")
    if pending:
        print(f"  {pending} post(s) kept unread and queued for delivery.")
    elif seen:
        print(f"  {seen} existing post(s) marked as already seen.")
    else:
        print("  Its feed returned nothing yet -- it may be empty, or unreachable "
              "right now. It will be picked up on the next fetch.")
    return 0


def cmd_remove(store: Store, args) -> int:
    try:
        removed = store.remove_source(args.kind, args.value)
    except InvalidSource as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print("Unfollowed." if removed else "That source was not being followed.")
    return 0 if removed else 1


def cmd_fetch(store: Store, args) -> int:
    bar = TerminalProgress()
    report = service.refresh(store, batch=getattr(args, "batch", None),
                             on_progress=bar, on_new=bar.on_new)
    bar.finish()
    print(report.summary())
    for name, error in report.failed_feeds:
        print(f"  ! {name}: {error}", file=sys.stderr)
    return 0


def cmd_unread(store: Store, args) -> int:
    posts = store.unread(limit=args.limit)
    if not posts:
        print("Nothing unread.")
        return 0
    for post in posts:
        origin = f"{post['source_kind']}/{post['source_value']}" if post["source_kind"] else "-"
        date = (post["published"] or "")[:10]
        print(f"\n  {post['title']}")
        print(f"    {post['url']}")
        print(f"    {date}  {post['author'] or ''}  [{origin}]")
    print(f"\n{len(posts)} unread.")
    return 0


def cmd_read(store: Store, args) -> int:
    keep = getattr(args, "keep_queued", False)
    count = (store.mark_all_read(keep_queued=keep) if args.all
             else store.mark_read(args.guid, keep_queued=keep))
    tail = "" if keep else " They will not be sent to Telegram."
    print(f"Marked {count} post(s) read.{tail}")
    return 0


def cmd_run(store: Store, args) -> int:
    if args.dry_run:
        notifier = ConsoleNotifier()
    else:
        try:
            notifier = TelegramNotifier()
        except ConfigError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
    pending = store.pending_count()
    cutoff = getattr(args, "max_age_days", None)
    if pending > config.BACKLOG_WARN_AT and not cutoff and not config.MAX_POST_AGE_DAYS:
        minutes = pending * config.SEND_INTERVAL / 60
        print(f"Note: {pending} post(s) are queued -- about {minutes:.0f} minutes of "
              f"messages at {config.SEND_INTERVAL:g}s apart.\n"
              f"  Send only recent ones:  main.py run --max-age-days 7\n"
              f"  Or drop the backlog:    main.py skip-backlog --older-than 7\n",
              file=sys.stderr)

    bar = TerminalProgress()
    sending = SendProgress()
    try:
        report = service.run_once(store, notifier, limit=args.limit,
                                  batch=getattr(args, "batch", None),
                                  on_progress=bar, on_new=bar.on_new, on_send=sending,
                                  max_age_days=cutoff, digest=getattr(args, "digest", None))
    except AlreadyRunning as exc:
        bar.finish()
        print(f"{exc}", file=sys.stderr)
        return 1
    bar.finish()
    sending.finish()
    print(report.summary())
    for name, error in report.failed_feeds + report.failed_sends:
        print(f"  ! {name}: {error}", file=sys.stderr)
    return 0


def cmd_migrate(store: Store, args) -> int:
    bar = TerminalProgress()
    result = migrate.run(store, backfill=args.backfill,
                         on_progress=bar, on_new=bar.on_new)
    bar.finish()
    for line in result["added"]:
        print(f"  + {line}")
    for line in result["skipped"]:
        print(f"  = {line}")
    for line in result["failed"]:
        print(f"  ! {line}", file=sys.stderr)
    for line in result.get("fetched", []):
        print(f"\n{line}")
    if not any(result.values()):
        print("No legacy JSON files found -- nothing to migrate.")
        return 0
    if result["failed"]:
        print("\nSome feeds did not respond. Their read markers are kept, so "
              "re-running `python3 main.py fetch` later picks up where this left "
              "off without re-delivering old posts.")
    return 0


def cmd_backfill(store: Store, args) -> int:
    kind, value = args.kind, args.value
    if value is None:
        kind, value = None, args.kind
    if kind is None:
        kind = infer_kind(value)
        if kind is None:
            print(f"Cannot tell what {value!r} is. Name the kind explicitly.", file=sys.stderr)
            return 2
    try:
        source = store.find_source(kind, value)
    except InvalidSource as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if source is None:
        print(f"Not following {kind} {value!r}.", file=sys.stderr)
        return 1
    count = store.unseed_source(source.id)
    print(f"{count} post(s) from {source.display} are unread and queued again.")
    return 0


def cmd_hide(store: Store, args) -> int:
    """Remove posts for good, restore them, or list what was removed."""
    if args.list:
        posts = store.search("", hidden=True, limit=args.limit)
        if not posts:
            print("Nothing has been removed.")
            return 0
        for post in posts:
            print(f"\n  {post['title']}")
            print(f"    {post['url']}")
        print(f"\n{len(posts)} removed. Restore one with:  main.py hide --undo URL")
        return 0

    if not args.refs:
        print("Give one or more post URLs (as printed by `main.py unread`).", file=sys.stderr)
        return 2

    if args.undo:
        count = store.unhide(args.refs)
        print(f"Restored {count} post(s) to your unread list.")
    else:
        count = store.hide(args.refs)
        print(f"Removed {count} post(s). They will not come back when feeds are refreshed.")
    missed = len(set(args.refs)) - count
    if missed > 0:
        print(f"  {missed} did not match a post"
              f"{' that was removed' if args.undo else ' still in your list'}.",
              file=sys.stderr)
    return 0 if count else 1


def cmd_skip_backlog(store: Store, args) -> int:
    """Clear the delivery queue without sending anything."""
    before = store.pending_count()
    if args.older_than:
        count = store.skip_stale(args.older_than)
        print(f"Skipped {count} post(s) older than {args.older_than} day(s); "
              f"{before - count} still queued.")
    else:
        count = store.mark_delivered_all()
        print(f"Skipped all {count} queued post(s). Nothing was sent.")
    return 0


def cmd_star(store: Store, args) -> int:
    """Save posts for later, unsave them, or list what is saved."""
    if args.list or not args.refs:
        posts = store.search("", starred=True, limit=args.limit)
        if not posts:
            print("Nothing saved. Save one with:  main.py star URL")
            return 0
        for post in posts:
            print(f"\n  ★ {post['title']}")
            print(f"    {post['url']}")
        print(f"\n{len(posts)} saved.")
        return 0
    count = store.set_starred(args.refs, starred=not args.undo)
    print(f"{'Unsaved' if args.undo else 'Saved'} {count} post(s).")
    return 0 if count else 1


def cmd_rule(store: Store, args) -> int:
    """Mute words everywhere, or require them for one busy source."""
    if args.rule_cmd == "list" or args.rule_cmd is None:
        rules = store.rules()
        if not rules:
            print("No rules. Examples:\n"
                  "  main.py rule mute crypto\n"
                  "  main.py rule require 'machine learning' --source 12 transformer")
            return 0
        for r in rules:
            scope = f"{r['source_kind']}/{r['source_value']}" if r["source_id"] else "everywhere"
            print(f"  {r['id']:>3}  {r['action']:<8} {r['pattern']!r:<30} {scope}")
        return 0
    if args.rule_cmd == "remove":
        ok = store.remove_rule(args.id)
        print("Removed." if ok else "No such rule.")
        return 0 if ok else 1

    source_id = None
    if args.source:
        source_id = _resolve_source_id(store, args.source)
        if source_id is None:
            print(f"Not following {args.source!r}. `main.py list` shows ids.", file=sys.stderr)
            return 1
    try:
        rule_id = store.add_rule(args.rule_cmd, args.pattern, source_id)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    swept = service.apply_rules_to_unread(store)
    verb = "Muting" if args.rule_cmd == "mute" else "Requiring"
    print(f"{verb} {args.pattern!r} (rule {rule_id}). {swept} unread post(s) filtered out.")
    return 0


def _resolve_source_id(store: Store, ref: str) -> int | None:
    if ref.isdigit():
        return int(ref) if store.source_by_id(int(ref)) else None
    for source in store.sources(active_only=False):
        if ref.lower() in (source.value.lower(), f"{source.kind}:{source.value}".lower()):
            return source.id
    return None


def cmd_opml(store: Store, args) -> int:
    if args.opml_cmd == "export":
        text = service.export_opml(store)
        if args.file in (None, "-"):
            sys.stdout.write(text)
        else:
            with open(args.file, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"Wrote {len(store.sources())} source(s) to {args.file}")
        return 0
    try:
        with open(args.file, "rb") as fh:
            report = service.import_opml(store, fh.read(), backfill=args.backfill)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    for name in report.added:
        print(f"  + {name}")
    for url, err in report.invalid:
        print(f"  ! {url}: {err}", file=sys.stderr)
    print(f"\n{len(report.added)} added, {len(report.existing)} already followed, "
          f"{len(report.invalid)} skipped. They are fetched on the next `fetch`/`run`.")
    return 0


def cmd_plan(store: Store, args) -> int:
    """Today's reading plan: show it, rebuild it, or send it to Telegram."""
    from datetime import date

    try:
        day = date.fromisoformat(args.date) if args.date else None
    except ValueError:
        print("Dates look like 2026-12-01.", file=sys.stderr)
        return 2
    status = plan.build(store, day, rebuild=args.rebuild)

    if args.done:
        picked = [status["items"][n - 1] for n in args.done if 1 <= n <= len(status["items"])]
        if len(picked) != len(args.done):
            print(f"The plan has {len(status['items'])} post(s); number them from 1.", file=sys.stderr)
            return 2
        store.mark_read([i["guid"] for i in picked])
        status = plan.status(store, day)

    if args.send or args.remind:
        text = (plan.morning_message(status) if args.send else plan.reminder_message(status))
        if not status["items"]:
            print("Nothing unread to plan.")
            return 0
        if text is None:
            print(f"All {status['total']} done today -- no reminder needed.")
            return 0
        try:
            notifier = ConsoleNotifier() if args.dry_run else TelegramNotifier()
            notifier.send(text, reply_markup=plan.keyboard(status), preview=False)
        except ConfigError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:  # noqa: BLE001 - DeliveryError and friends: report, exit non-zero
            print(f"Could not send: {exc}", file=sys.stderr)
            return 1
        if not args.dry_run:
            print("Sent.")
        return 0

    if not status["items"]:
        print("Nothing unread to plan. Run `main.py fetch` first.")
        return 0
    topic = f" -- {status['topic']}" if status["topic"] else ""
    print(f"\n{status['weekday']} {status['day']}{topic}: "
          f"{status['done']}/{status['total']} read, about {status['minutes_left']} min left"
          + (f", {status['streak']}-day streak" if status["streak"] else ""))
    for n, item in enumerate(status["items"], 1):
        tick = "x" if item["read"] else " "
        mins = f"{item['minutes']} min" if item["minutes"] else "short"
        print(f"\n  [{tick}] {n}. {item['title']}")
        print(f"        {item['url']}")
        print(f"        {mins} · {item['source_value'] or ''}")
    if status["complete"]:
        print("\nAll done for today. Anything more is a bonus.")
    else:
        print("\nTick one off with:  main.py plan --done 1   (or just read it in the app)")
    return 0


def cmd_sync_info(store: Store, args) -> int:
    """How to pair the Android app with this machine."""
    code = sync.regenerate(store) if args.regenerate else sync.pairing_code(store)
    addresses = sync.lan_addresses()
    print("Pair the Android app: Posdater > Settings > Sync with desktop\n")
    print(f"  Pairing code : {code}")
    for ip in addresses or ["(no network address found)"]:
        print(f"  Address      : {ip}:{args.port}")
    last = store.get_meta(sync.LAST_SYNC_KEY)
    print(f"  Last sync    : {last[:19].replace('T', ' ') + ' UTC' if last else 'never'}")
    print("\nThe web app must be running and reachable on the network:")
    print(f"  uvicorn api.main:app --host 0.0.0.0 --port {args.port}")
    print("Only /api/sync/ answers other devices; requests must be signed with the code.")
    if args.regenerate:
        print("\nNew code: phones paired with the old one must enter this one.")
    return 0


def cmd_prune(store: Store, args) -> int:
    print(f"Removed {store.prune(keep_days=args.days)} old post(s).")
    return 0


def cmd_listen(store: Store, args) -> int:
    """Long-poll Telegram for taps on the Mark-read buttons."""
    import signal

    try:
        notifier = TelegramNotifier()
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    stopping = {"now": False}

    def stop(signum, _frame):
        stopping["now"] = True
        print("\nStopping…", file=sys.stderr)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    logging.getLogger("posdater.listener").setLevel(logging.INFO)
    print(f"Listening as @{notifier.check()}. Ctrl-C to stop.")
    handled = listener.poll_forever(store, notifier, should_stop=lambda: stopping["now"],
                                    timeout=args.timeout)
    print(f"Handled {handled} tap(s).")
    return 0


def cmd_doctor(store: Store, args) -> int:
    """Report sources that keep failing, and anything else obviously wrong."""
    ailing = store.ailing_sources(threshold=args.threshold)
    stats = store.stats()

    print(f"Database : {store.path}")
    print(f"Sources  : {stats['sources']} active")
    print(f"Posts    : {stats['posts']} stored, {stats['unread']} unread, "
          f"{stats['pending']} queued for delivery")
    if stats["pending"] > config.BACKLOG_WARN_AT:
        minutes = stats["pending"] * config.SEND_INTERVAL / 60
        print(f"           ^ about {minutes:.0f} min of messages. "
              f"`main.py skip-backlog --older-than 7` trims it.")

    never = [s for s in store.source_counts() if not s["last_checked"]]
    if never:
        print(f"\nNever fetched ({len(never)}):")
        for s in never[:10]:
            print(f"  {s['kind']:12} {s['value']}")

    if not ailing:
        print(f"\nNo source has failed {args.threshold}+ times in a row.")
        return 0

    print(f"\nFailing {args.threshold}+ times in a row ({len(ailing)}):")
    for s in ailing:
        print(f"  {s['value']}  ({s['kind']}, {s['failures']} failures)")
        print(f"    {(s['last_error'] or '')[:96]}")
    print("\nA 404 usually means the account was renamed or deleted. Drop one with:")
    print(f"  main.py remove {ailing[0]['kind']} {ailing[0]['value']}")
    return 1


def cmd_check(store: Store, args) -> int:
    print(f"Database : {store.path}")
    print(f"Stats    : {store.stats()}")
    try:
        print(f"Telegram : connected as @{TelegramNotifier().check()}")
    except (ConfigError, Exception) as exc:  # noqa: BLE001 - report, never crash
        print(f"Telegram : NOT WORKING -- {exc}")
        return 1
    return 0


# ------------------------------------------------------------------ interactive

MENU = [
    ("Today's reading plan", lambda s: cmd_plan(s, argparse.Namespace(
        date=None, rebuild=False, send=False, remind=False, dry_run=False))),
    ("Show unread posts", lambda s: cmd_unread(s, argparse.Namespace(limit=50))),
    ("Fetch new posts now", lambda s: cmd_fetch(s, argparse.Namespace())),
    ("Send pending posts to Telegram", lambda s: cmd_run(s, argparse.Namespace(dry_run=False, limit=50))),
    ("List followed sources", lambda s: cmd_list(s, argparse.Namespace())),
    ("Follow a Medium account", lambda s: _quick_add(s, MEDIUM_USER, "@handle")),
    ("Follow a Medium tag", lambda s: _quick_add(s, MEDIUM_TAG, "tag name")),
    ("Follow something else (YouTube, blog)", lambda s: _interactive_add(s)),
    ("Show saved posts", lambda s: cmd_star(s, argparse.Namespace(list=True, refs=[], limit=50, undo=False))),
    ("Mark everything read", lambda s: cmd_read(s, argparse.Namespace(all=True, guid=[]))),
    ("Import old JSON files", lambda s: cmd_migrate(s, argparse.Namespace(backfill=False))),
    ("Check configuration", lambda s: cmd_check(s, argparse.Namespace())),
]


def _ask_backfill() -> bool:
    """True = keep the feed's existing posts unread."""
    default_seen = config.SEED_NEW_SOURCES
    prompt = ("Mark the posts already in the feed as read? [Y/n]: "
              if default_seen else "Mark the posts already in the feed as read? [y/N]: ")
    answer = input(prompt).strip().lower()
    if not answer:
        return not default_seen
    return answer.startswith("n")


def _quick_add(store: Store, kind: str, hint: str) -> int:
    value = input(f"{KIND_LABELS[kind]} ({hint}): ").strip()
    if not value:
        print("Nothing entered.")
        return 1
    backfill = _ask_backfill()
    return cmd_add(store, argparse.Namespace(kind=kind, value=value, backfill=backfill))


def _interactive_add(store: Store) -> int:
    kinds = list(KIND_LABELS)
    print()
    for index, kind in enumerate(kinds, 1):
        print(f"  {index}. {KIND_LABELS[kind]}  ({kind})")
    try:
        choice = int(input("\nKind: ").strip())
        kind = kinds[choice - 1]
    except (ValueError, IndexError):
        print("Not a valid choice.")
        return 1
    hint = {
        MEDIUM_USER: "@handle", MEDIUM_TAG: "tag name", MEDIUM_PUB: "publication slug",
        YOUTUBE: "channel URL, @handle or UC... id", RSS: "site or feed URL",
    }[kind]
    value = input(f"Value ({hint}): ").strip()
    backfill = _ask_backfill()
    return cmd_add(store, argparse.Namespace(kind=kind, value=value, backfill=backfill))


def interactive(store: Store) -> int:
    while True:
        print("\nPosdater")
        for index, (label, _) in enumerate(MENU, 1):
            print(f"  {index}. {label}")
        print("  0. Exit")
        try:
            raw = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if raw in ("0", "q", "quit", "exit", ""):
            return 0
        try:
            choice = int(raw)
            if not 1 <= choice <= len(MENU):
                raise IndexError(choice)
            MENU[choice - 1][1](store)
        except (ValueError, IndexError):
            print("Not a valid choice.")
        except KeyboardInterrupt:
            print("\nCancelled.")


# ------------------------------------------------------------------------ entry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="posdater", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("list", help="show followed sources").set_defaults(func=cmd_list)

    add = sub.add_parser(
        "add",
        help="follow a new source",
        description="The kind may be omitted when the value implies it: "
                    "@handle is a Medium account, a UC... id or channel URL is "
                    "YouTube, any other URL is a feed.",
    )
    add.add_argument("kind", nargs="?", choices=list(KIND_LABELS), metavar="KIND")
    add.add_argument("value", nargs="?")
    seeding = add.add_mutually_exclusive_group()
    seeding.add_argument("--backfill", dest="backfill", action="store_true", default=None,
                         help="keep the posts already in the feed unread, and deliver them")
    seeding.add_argument("--seen", dest="backfill", action="store_false",
                         help="mark the posts already in the feed as read (the default)")
    add.set_defaults(func=cmd_add)

    remove = sub.add_parser("remove", help="unfollow a source")
    remove.add_argument("kind", choices=list(KIND_LABELS))
    remove.add_argument("value")
    remove.set_defaults(func=cmd_remove)

    fetch = sub.add_parser("fetch", help="check feeds, record new posts")
    fetch.add_argument("--batch", type=int, metavar="N",
                       help="check only the N least-recently-checked sources")
    fetch.set_defaults(func=cmd_fetch)

    unread = sub.add_parser("unread", help="list posts you have not read")
    unread.add_argument("--limit", type=int, default=50)
    unread.set_defaults(func=cmd_unread)

    read = sub.add_parser("read", help="mark posts read")
    read.add_argument("guid", nargs="*")
    read.add_argument("--all", action="store_true")
    read.add_argument("--keep-queued", action="store_true",
                      help="still deliver these to Telegram even though they are read")
    read.set_defaults(func=cmd_read)

    run = sub.add_parser("run", help="fetch, then send anything pending to Telegram")
    run.add_argument("--dry-run", action="store_true", help="print instead of sending")
    run.add_argument("--limit", type=int, default=50)
    run.add_argument("--batch", type=int, metavar="N",
                     help="check only the N least-recently-checked sources")
    run.add_argument("--max-age-days", type=int, metavar="N", default=None,
                     help="never send posts older than N days; skip them instead")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--digest", dest="digest", action="store_true", default=None,
                      help="send the queue as a few list messages, not one per post")
    mode.add_argument("--each", dest="digest", action="store_false",
                      help="one message per post (overrides POSDATER_DELIVERY_MODE)")
    run.set_defaults(func=cmd_run)

    hide = sub.add_parser(
        "hide",
        help="remove posts for good (they stay removed after a refresh)",
        description="Takes post URLs, as printed by `unread`, or guids. The post "
                    "leaves every list and the Telegram queue, and is kept as a "
                    "tombstone so the next fetch cannot add it back.",
    )
    hide.add_argument("refs", nargs="*", metavar="URL")
    hide.add_argument("--undo", action="store_true", help="restore instead of remove")
    hide.add_argument("--list", action="store_true", help="show what has been removed")
    hide.add_argument("--limit", type=int, default=100)
    hide.set_defaults(func=cmd_hide)

    skip = sub.add_parser(
        "skip-backlog",
        help="clear the delivery queue without sending",
        description="Marks queued posts as delivered so they are never sent. "
                    "They stay readable in the web UI and in `unread`.",
    )
    skip.add_argument("--older-than", type=int, metavar="N", default=None,
                      help="only skip posts older than N days (default: skip everything queued)")
    skip.set_defaults(func=cmd_skip_backlog)

    mig = sub.add_parser("migrate", help="import the old JSON files")
    mig.add_argument("--backfill", action="store_true")
    mig.set_defaults(func=cmd_migrate)

    back = sub.add_parser(
        "backfill",
        help="treat an already-followed source's posts as new again",
        description="Undoes the 'marked as already seen' that following a source "
                    "applies by default, so you can read its backlog yourself.",
    )
    back.add_argument("kind", nargs="?", choices=list(KIND_LABELS), metavar="KIND")
    back.add_argument("value", nargs="?")
    back.set_defaults(func=cmd_backfill)

    star = sub.add_parser("star", help="save posts for later (no args: list saved)")
    star.add_argument("refs", nargs="*", metavar="URL")
    star.add_argument("--undo", action="store_true", help="unsave instead")
    star.add_argument("--list", action="store_true")
    star.add_argument("--limit", type=int, default=100)
    star.set_defaults(func=cmd_star)

    rule = sub.add_parser(
        "rule", help="mute or require keywords",
        description="mute: drop posts mentioning a word or phrase (everywhere, or "
                    "for one --source). require: for one source, keep only posts "
                    "that mention at least one required phrase. Matching is "
                    "case-insensitive on whole words, over title, author and excerpt.")
    rule_sub = rule.add_subparsers(dest="rule_cmd")
    for action in ("mute", "require"):
        r = rule_sub.add_parser(action)
        r.add_argument("pattern")
        r.add_argument("--source", metavar="ID|VALUE",
                       help="source id from `list`, or its value (e.g. python, @name)"
                            + (" -- required" if action == "require" else ""))
    rule_sub.add_parser("list")
    rm = rule_sub.add_parser("remove")
    rm.add_argument("id", type=int)
    rule.set_defaults(func=cmd_rule)

    opml = sub.add_parser("opml", help="import or export subscriptions as OPML")
    opml_sub = opml.add_subparsers(dest="opml_cmd", required=True)
    exp = opml_sub.add_parser("export")
    exp.add_argument("file", nargs="?", help="output path (default: stdout)")
    imp = opml_sub.add_parser("import")
    imp.add_argument("file")
    imp.add_argument("--backfill", action="store_true", default=None,
                     help="treat the imported feeds' current posts as unread")
    opml.set_defaults(func=cmd_opml)

    pl = sub.add_parser(
        "plan", help="today's reading plan (a few posts picked for you)",
        description="Picks a few unread posts for the day -- saved ones first, "
                    "then ones that fit a short break -- from that weekday's topic. "
                    "Topics, schedule and size are set in the web app under "
                    "Manage > Daily plan. --send and --remind are meant for timers.")
    pl.add_argument("--date", metavar="YYYY-MM-DD", help="another day (default: today)")
    pl.add_argument("--rebuild", action="store_true",
                    help="pick again; posts already read today are kept")
    when = pl.add_mutually_exclusive_group()
    when.add_argument("--send", action="store_true", help="send the plan to Telegram")
    when.add_argument("--remind", action="store_true",
                      help="send a reminder to Telegram if anything is left")
    pl.add_argument("--dry-run", action="store_true", help="print instead of sending")
    pl.add_argument("--done", type=int, nargs="+", metavar="N",
                    help="mark plan item(s) N read, numbered as listed")
    pl.set_defaults(func=cmd_plan)

    si = sub.add_parser("sync-info", help="pairing code and address for the Android app")
    si.add_argument("--port", type=int, default=8000, help="port the web app listens on")
    si.add_argument("--regenerate", action="store_true", help="make a new pairing code")
    si.set_defaults(func=cmd_sync_info)

    prune = sub.add_parser("prune", help="delete old delivered+read posts")
    prune.add_argument("--days", type=int, default=180)
    prune.set_defaults(func=cmd_prune)

    sub.add_parser("check", help="verify database and Telegram credentials").set_defaults(func=cmd_check)

    listen = sub.add_parser(
        "listen",
        help="handle taps on the Telegram Mark-read buttons",
        description="Long-polls Telegram so that tapping 'Mark read' under a "
                    "delivered post marks it read in the database too. Run it "
                    "alongside the delivery timer.",
    )
    listen.add_argument("--timeout", type=int, default=25, metavar="S",
                        help="long-poll timeout in seconds")
    listen.set_defaults(func=cmd_listen)

    doctor = sub.add_parser("doctor", help="report failing sources and queue health")
    doctor.add_argument("--threshold", type=int, default=3, metavar="N",
                        help="how many consecutive failures counts as broken")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    store = Store()
    if not args.command:
        return interactive(store)
    return args.func(store, args)


if __name__ == "__main__":
    sys.exit(main())
