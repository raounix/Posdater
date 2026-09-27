# Posdater

Follows the people, tags, channels and blogs you care about, and shows you only
the posts you haven't read yet — in the terminal, in a small web UI, or pushed
to a Telegram channel.

Medium, YouTube and ordinary blogs are all just RSS/Atom underneath, so they are
all handled by the same code path.

## Install

```bash
git clone <this repo> && cd Posdater
pip install -r requirements.txt          # just `requests`
pip install -r requirements-web.txt      # only if you want the web UI
```

Python 3.10+. Storage is SQLite at `db/posdater.sqlite3`, created on first run.

## Use it

```bash
python3 main.py                                  # interactive menu
python3 main.py add @securitylit                 # kind inferred: Medium account
python3 main.py add https://infosecwriteups.com/ # inferred: a feed (auto-discovered)
python3 main.py add medium_tag "machine learning"        # tags need the kind
python3 main.py add youtube https://www.youtube.com/channel/UCxxxxxxxxxxxxxxxxxxxxxx
python3 main.py fetch                            # check feeds, record what's new
python3 main.py unread                           # what you haven't read
python3 main.py read --all
python3 main.py run --dry-run                    # what would go to Telegram
python3 main.py doctor                           # what is broken, what is queued
python3 main.py hide URL                         # remove a post for good
```

### Removing a post

`hide` (or ✕ on a post in the web UI) takes a post out of every list and the
Telegram queue **and keeps it out**. The row isn't deleted: a real delete would
let the next fetch see the guid as unknown and add the post straight back. It is
kept as a tombstone, which also means *Re-read* on its source and `prune` leave
it alone.

```bash
python3 main.py hide https://medium.com/@someone/some-post-abc123
python3 main.py hide --list            # what you have removed
python3 main.py hide --undo URL        # bring one back
```

In the web UI the ✕ shows an *Undo*, and the **Removed** tab lists everything
you removed with a *Restore* button. A restored post comes back unread but is
not re-sent to Telegram.

Marking a post read also cancels its delivery — "read" means "don't push this
at me". Pass `--keep-queued` if you want it read *and* still sent.

By default, following a source records the posts already in its feed as read,
so a busy tag doesn't dump its backlog on you. If you'd rather read that
backlog:

```bash
python3 main.py add medium_tag software-architecture --backfill   # at add time
python3 main.py backfill medium_tag software-architecture          # after the fact
```

Set `POSDATER_SEED_NEW_SOURCES=0` to make `--backfill` the default for every
new source. The interactive menu asks either way.

Source kinds: `medium_user`, `medium_tag`, `medium_publication`, `youtube`,
`rss`. YouTube needs the `UC…` channel id — a `@handle` URL doesn't expose it;
open the channel page and read `channelId` from the source.

## Telegram

```bash
cp env_files/telegram.json.example env_files/telegram.json   # then fill it in
python3 main.py check                                        # verify the token
python3 main.py run                                          # deliver
```

`TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` environment variables override the file.

Deliver on a schedule with the provided systemd timer:

```bash
sudo cp linux_services/posdater.{service,timer} /etc/systemd/system/
# edit User= and the paths in posdater.service first
sudo systemctl daemon-reload && sudo systemctl enable --now posdater.timer
```

### Nothing is sent twice

A post is marked delivered only after Telegram confirms the send, so a crash
mid-run redelivers nothing and drops nothing. Two further cases are handled:

* **Overlapping runs.** The delivered flag is written *after* the send, so a
  timer firing while you are in the interactive menu would otherwise have both
  processes read the same queue and send everything twice. Delivery is held
  under an exclusive file lock; the second run steps aside and the next tick
  picks up what is left.
* **A lost reply.** If Telegram accepts the message but the response never
  arrives, the post may already be in the channel — and `sendMessage` has no
  idempotency key, so retrying is exactly how you get a duplicate. That case is
  marked delivered and reported as *uncertain* rather than retried. A refused
  connection is different: nothing was sent, so it stays queued and is retried.

### Closing the loop: Mark read from Telegram

Every delivered post carries a **✓ Mark read** button. Tapping it marks the
post read in the database, so what you read in Telegram stops showing as unread
in the web UI. That needs a process listening for the taps:

```bash
python3 main.py listen
```

Long-polls Telegram, survives restarts (the update offset is stored in the
database, so no tap is replayed or lost), and runs as its own unit —
`linux_services/posdater-listen.service` — alongside the delivery timer.
Without it, delivery still works; the buttons just do nothing.

### Don't let a backlog become an hour of notifications

A fresh migration, or a bot that was down for a week, can leave hundreds of
posts queued — at one message every few seconds that is a long stream of
Telegram spam. `run` warns when the queue passes `POSDATER_BACKLOG_WARN_AT`,
and there are two ways out:

```bash
python3 main.py run --max-age-days 7          # send recent posts, skip the rest
python3 main.py skip-backlog --older-than 7   # drop the old ones outright
python3 main.py skip-backlog                  # empty the queue entirely
```

Skipping only clears the *delivery* queue. The posts stay unread and readable
in the web UI. Set `POSDATER_MAX_POST_AGE_DAYS` to apply the cutoff on every
run, which is the sane setting for a timer.

## Web UI

```bash
pip install -r requirements-web.txt
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

- **Search** across titles, authors and source names, with matches highlighted.
  Press `/` to jump to the box, `Escape` to clear.
- **Filter** by source from the sidebar, each showing its unread count, and
  switch between Unread and All.
- **Check one source** without a full pass: hover a source in the sidebar and
  hit ↻ (always visible on touch). Handy when you know one account just posted
  and don't want to wait out all 30-odd feeds. The same action is in the
  Manage dialog as *↻ Check*.
- **Manage** what you follow: the sidebar's *Manage* link opens a dialog
  grouping every source by kind, with its unread/total counts and when it was
  last checked. Each row can **Unfollow** (two clicks — the first arms it, and
  it disarms itself after a few seconds) or **Re-read**, which puts that
  source's posts back to unread. Unfollowing keeps the posts you already have.
- **Live refresh.** "Check feeds" (or `r`) starts a background pass and returns
  at once. A progress bar shows which feed is being read and how far along it
  is, and **posts appear as each feed lands** — the first ones show up in about
  a second even though a full 36-source pass takes a minute. Reloading the page
  mid-pass rejoins the running job rather than starting a second one.

The page itself does no network I/O — it reads SQLite, so it loads instantly no
matter how many sources you follow. The write endpoints are unauthenticated;
keep it bound to `127.0.0.1`.

## Upgrading from the JSON version

```bash
python3 main.py migrate
```

This reads the old `db/medium.json`, `api/medium.json` and `db/blogs.json` and
recreates your subscriptions **including what you had already read**.

The old format stored an md5 of each post's *title*. Those markers are carried
into the new database and checked against every post the feed returns: a title
you had already read stays read, and anything published since your last run is
delivered as new. Read-tracking from then on uses the feed's `guid`, which
survives a title edit.

Markers are kept until the source has been fetched successfully at least once,
so if Medium answers 429 partway through the migration nothing is lost — run
`python3 main.py fetch` again later and the remaining sources are reconciled
without re-delivering old posts.

Your original `db/medium.json` is left untouched.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `POSDATER_DB` | `db/posdater.sqlite3` | database location |
| `POSDATER_TELEGRAM_CONFIG` | `env_files/telegram.json` | credentials file |
| `POSDATER_HTTP_TIMEOUT` | `15` | per-request timeout, seconds |
| `POSDATER_HTTP_WORKERS` | `4` | concurrent feed fetches (across hosts) |
| `POSDATER_HOST_INTERVAL` | `1.5` | seconds between requests to the *same* host |
| `POSDATER_BATCH_SIZE` | `0` (all) | sources checked per pass; below your source count enables rotation |
| `POSDATER_SEED_NEW_SOURCES` | `1` | mark a new source's existing posts as read; `0` keeps them unread |
| `POSDATER_SEND_INTERVAL` | `3` | seconds between Telegram messages |
| `POSDATER_MAX_POST_AGE_DAYS` | `0` (off) | never deliver posts older than this |
| `POSDATER_BACKLOG_WARN_AT` | `100` | warn when this many posts are queued |
| `POSDATER_POLL_INTERVAL` | `3600` | daemon-mode poll interval |

## Layout

```
posdater/       core: sources -> feeds -> store -> notify, tied together by service
main.py         CLI
services/       telegram_bot.py: --once for a timer, or a polling daemon
api/            FastAPI + Jinja2 web UI
tests/          python3 -m unittest discover -s tests
```

## Rate limits

Medium throttles per host and answers 429 readily. Three things keep that under
control:

**Spacing.** Requests to one host are serialised and spaced by
`POSDATER_HOST_INTERVAL`; different hosts still run in parallel.

**Backoff.** A 429 or 5xx is retried with exponential backoff, honouring
`Retry-After` when the server sends one.

**A circuit breaker.** Once a host has rate-limited three feeds in a row, the
rest of that host's feeds are skipped for the run rather than each burning its
own retry budget — that alone is the difference between a 40-second pass and a
30-minute one. Skipped sources keep their state and come round again next run.

**Rotation is the real fix if you follow a lot of one site.** Set a batch size
below your source count and run more often:

```bash
python3 main.py fetch --batch 6        # check only the 6 stalest sources
```

With 34 sources, `--batch 6` on a 10-minute timer visits every source about
once an hour while Medium only ever sees six requests at a time instead of
thirty-four. The bundled `posdater.timer`/`posdater.service` are set up this
way. Sources are ordered least-recently-checked first, and a source counts as
checked even when its fetch fails, so a broken feed cannot starve the queue.

## Progress output

`fetch`, `run` and `migrate` render a progress bar on a TTY — which feed is
being read, how many are done, and a running count of new posts:

```
  ⠹ [━━━━━━━━━┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈]  12/36  ✓ @securitylit  +20 new
```

Piped to a file or a systemd journal it falls back to one line per failure, so
logs stay readable.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
