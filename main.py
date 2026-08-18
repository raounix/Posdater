#!/usr/bin/env python3
"""Posdater command line interface.

Run with no arguments for an interactive menu, or use the subcommands directly
so the tool can be scripted and put in a cron job / systemd timer.
"""

from __future__ import annotations

import argparse
import logging
import sys

from posdater import config, migrate, service
from posdater.config import ConfigError
from posdater.feeds import FeedError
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
    count = store.mark_all_read() if args.all else store.mark_read(args.guid)
    print(f"Marked {count} post(s) read.")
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
    bar = TerminalProgress()
    sending = SendProgress()
    report = service.run_once(store, notifier, limit=args.limit,
                              batch=getattr(args, "batch", None),
                              on_progress=bar, on_new=bar.on_new, on_send=sending)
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


def cmd_prune(store: Store, args) -> int:
    print(f"Removed {store.prune(keep_days=args.days)} old post(s).")
    return 0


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
    ("Show unread posts", lambda s: cmd_unread(s, argparse.Namespace(limit=50))),
    ("Fetch new posts now", lambda s: cmd_fetch(s, argparse.Namespace())),
    ("Send pending posts to Telegram", lambda s: cmd_run(s, argparse.Namespace(dry_run=False, limit=50))),
    ("List followed sources", lambda s: cmd_list(s, argparse.Namespace())),
    ("Follow a Medium account", lambda s: _quick_add(s, MEDIUM_USER, "@handle")),
    ("Follow a Medium tag", lambda s: _quick_add(s, MEDIUM_TAG, "tag name")),
    ("Follow something else (YouTube, blog)", lambda s: _interactive_add(s)),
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
        YOUTUBE: "UC... channel id or channel URL", RSS: "site or feed URL",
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
    read.set_defaults(func=cmd_read)

    run = sub.add_parser("run", help="fetch, then send anything pending to Telegram")
    run.add_argument("--dry-run", action="store_true", help="print instead of sending")
    run.add_argument("--limit", type=int, default=50)
    run.add_argument("--batch", type=int, metavar="N",
                     help="check only the N least-recently-checked sources")
    run.set_defaults(func=cmd_run)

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

    prune = sub.add_parser("prune", help="delete old delivered+read posts")
    prune.add_argument("--days", type=int, default=180)
    prune.set_defaults(func=cmd_prune)

    sub.add_parser("check", help="verify database and Telegram credentials").set_defaults(func=cmd_check)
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
