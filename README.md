# Posdater

Follows the people, tags, channels and blogs you care about, and shows you only
the posts you haven't read yet — in the terminal, in a web app you can install
like a native one (with a built-in reader and offline support), or pushed to a
Telegram channel.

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
python3 main.py add https://www.youtube.com/@LiveOverflow   # inferred: YouTube
python3 main.py fetch                            # check feeds, record what's new
python3 main.py unread                           # what you haven't read
python3 main.py read --all
python3 main.py run --dry-run                    # what would go to Telegram
python3 main.py doctor                           # what is broken, what is queued
python3 main.py hide URL                         # remove a post for good
python3 main.py plan                             # today's reading plan (see below)
python3 main.py star URL                         # save for later; `star` alone lists them
python3 main.py rule mute crypto                 # filter out noise (see Filters)
python3 main.py opml export subs.opml            # move to/from other feed readers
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
`rss`. For YouTube, a channel URL in any form works — `youtube.com/@name`,
`/c/name`, `/user/name`, `/channel/UC…` or a bare `UC…` id. Handle URLs are
looked up once, at follow time, to find the channel id the feed needs.

### Daily reading plan

A long unread list turns every free ten minutes into deciding what to read.
The plan decides in advance: each day gets a few posts (three by default), and
finishing those — not emptying the unread list — is the day's goal.

* **Topics.** Give sources a topic (*security*, *javascript*…) and give each
  weekday one, in the web app under *Manage → Daily plan*. That day's plan
  comes from that topic, and fills up from everything else if it runs dry.
* **Picking.** Saved posts first, then posts that fit a break (up to 20
  minutes by default), then the newest — one per source while there is a
  choice. Posts an earlier plan this week offered and you skipped are not
  offered again straight away.
* **Done means read**, however it happens: the reader, the ✓ under the
  Telegram message, or `plan --done`. The **🔥 streak** counts days in a row
  you finished; a day without a plan does not break it.
* **Notes.** The reader asks *What did you take from it?* — one sentence. This
  week's notes are listed under the Today view, for a weekly look back.
* **Let old unread go.** Optionally, unread posts older than N days are dropped
  from the list (saved posts and today's plan never are), so the count stops
  being a debt.

```bash
python3 main.py plan                 # show today's plan
python3 main.py plan --done 2        # tick off the second one
python3 main.py plan --rebuild       # pick again (what you read today stays)
python3 main.py plan --send          # send it to Telegram
python3 main.py plan --remind        # send what is left, if anything
```

In the web app it is the **📚 Today** tab, the one it opens on: progress bar,
time left, ⇄ to swap a post for another, ↻ *Pick again*.

**Morning message and afternoon nudge.** Two timers send the plan to Telegram
at 09:00 and, only if something is still unread, a reminder at 15:30 —
Saturday to Thursday; edit `OnCalendar=` for your week. The ✓ buttons under
the message need `posdater-listen` running.

```bash
sudo cp linux_services/posdater-{plan,remind}.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now posdater-plan.timer posdater-remind.timer
```

### Saved for later

`star` (☆ in the web UI, **★ Save** under a Telegram message, `s` on the
keyboard) keeps a post in the **Saved** list. Saved posts are never pruned, and
saving a post does not mark it read.

```bash
python3 main.py star URL            # save
python3 main.py star --undo URL     # unsave
python3 main.py star                # list what is saved
```

### Filters: mute and require

A busy tag is mostly noise. Two kinds of rule cut it down as posts arrive:

```bash
python3 main.py rule mute crypto                             # everywhere
python3 main.py rule mute "sponsored" --source python        # one source only
python3 main.py rule require transformer --source machine-learning
python3 main.py rule list
python3 main.py rule remove 3
```

* **mute** drops a post that mentions the word or phrase.
* **require** keeps only the posts of that one source that mention at least
  one of its required phrases.

Matching is case-insensitive on whole words (muting `AI` does not mute
"maintain") over the title, author and excerpt. A filtered post is stored as
read and never sent, so it is not re-judged on every fetch, and is still in
**All** if you go looking. Adding a rule also clears matching posts from your
current unread list; saved posts are never touched. The web UI has the same
thing under *Manage → Filters*.

### Import and export (OPML)

```bash
python3 main.py opml export subs.opml      # or no file for stdout
python3 main.py opml import feedly.opml    # add --backfill to keep their posts unread
```

Imported feeds are not fetched on the spot — a few hundred feeds at once would
trip every rate limit going. They are picked up by the next `fetch`/`run`, and
that first fetch records what is already in each feed as seen, exactly as
following it by hand would. Medium and YouTube feed URLs come back as proper
Medium/YouTube sources, so they dedupe against what you already follow.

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

### Digest mode

One message per post is right for a trickle and wrong for a flood. Digest mode
rolls everything queued into a few list messages, grouped by source:

```bash
python3 main.py run --digest          # this run
export POSDATER_DELIVERY_MODE=digest  # every run (e.g. in the systemd unit)
```

The same no-duplicates guarantees hold, per message: a message's posts are
marked delivered only once Telegram accepts it. Digest messages carry no
buttons, since one button cannot say which post it means.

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
  mid-pass rejoins the running job rather than starting a second one. Posts
  fetched by the systemd timer while the page is open show up as a
  "N new posts" pill.
- **Reader.** Click a post to read it right there: the feed's own body, cleaned
  up, with the lead image and reading time. Opening a post marks it read; `j`/`k`
  move to the next/previous one. Medium *account* and *publication* feeds carry
  whole posts; Medium *tag* feeds carry only a teaser, so the reader shows that
  with a link to the original. Right-to-left text (Persian, Arabic) is laid out
  right-to-left automatically.
- **📚 Today** — the daily plan (see above). The app opens on it.
- **Cards** show the excerpt and a thumbnail, when the feed has them.
- **🎲 Surprise me** (`d`) opens a random unread post.
- **Saved**, **Filters** and **Import / export** — see above.
- **Reading chart**: posts you read per day, last two weeks.
- **Light / dark / auto** theme (◐).
- **Keyboard**: `j` `k` move, `o`/`Enter` read, `v` open original, `m` read/unread,
  `s` save, `x` remove, `d` surprise, `r` check feeds, `/` search, `1`–`5` switch
  tabs, `?` lists them all.

The page itself does no network I/O — it reads SQLite, so it loads instantly no
matter how many sources you follow. The write endpoints are unauthenticated;
keep it bound to `127.0.0.1`.

### Install it as an app (PWA)

Open `http://127.0.0.1:8000` in Chrome, Edge or Brave and use **Install** (the
icon at the right of the address bar, or the *Install Posdater as an app* bar
the page shows). It then runs in its own window with its own icon, and:

- **opens offline** — the app shell is cached, and so is the last list you
  saw and every post you opened in the reader. A banner says when you are
  looking at a cached copy; changes need the server;
- shows the **unread count on its icon** (where the OS supports app badges);
- can **notify** you when a check finds new posts while it is in the
  background (🔔 in the sidebar asks for permission);
- has jump-list **shortcuts**: Today, Unread, Saved, Surprise me;
- on Android, appears in the **share sheet**: share a blog, Medium profile or
  YouTube channel to Posdater and the Follow box opens pre-filled.

Service workers only run on `localhost` or over HTTPS. To use it from your
phone, put it behind HTTPS (Tailscale Serve, Caddy, or a reverse proxy with a
certificate) — and since the API has no authentication, only on a network you
trust. The icons are generated by `tools/make_icons.py` (standard library only).

Feed bodies are third-party HTML. They are sanitised against an allow-list on
the way in (and again on the way out), and the page sends a strict
Content-Security-Policy, so a hostile feed cannot run script in the app.

## Android app

`android/` is a standalone Android app: it fetches the feeds itself and keeps
everything in a database on the phone, so no server or computer needs to be
running. It is a Kotlin port of the same core — sources, feed parsing,
per-host throttling, filters, the daily plan — with phone notifications in
place of Telegram:

- **Today** (the daily plan, topics per weekday, 🔥 streak), **Unread**, **All**,
  **Saved**; search; 🎲 a random unread post;
- a reader for the feed's own body (cleaned with jsoup, shown with JavaScript
  off; right-to-left text lays out right-to-left), with the one-line note;
- background checks every 1–12 hours, a morning plan notification and an
  afternoon reminder (times and days are configurable);
- sources with topics, mute/require filters, OPML import and export — export
  from the desktop with `python3 main.py opml export subs.opml` and import it
  on the phone;
- the Android share sheet: share a blog, Medium profile or YouTube channel to
  Posdater to follow it.

It also has topic chips and a filter sheet (source type, date, length, with
picture, sort), swipe right to mark read and left to save, and a **Stats** tab
(12-week reading heatmap, streak, reading per topic).

### Sync between the phone and the desktop

The phone and Posdater on your computer keep the same sources and topics,
read and saved posts, notes, filters, daily plan and plan settings, in both
directions, whenever they are on the same network. No cloud, no account.

1. Run the web app so the network can reach it:
   `uvicorn api.main:app --host 0.0.0.0 --port 8000`
2. Get the address and pairing code: `python3 main.py sync-info`, or the web
   app's *Manage → Phone sync* tab.
3. On the phone: *⋮ → Settings & desktop sync*, enter both, *Connect and sync*.

From then on the phone syncs when you open it and after each background
check; *⋮ → Sync with desktop now* does it on demand.

- **Security.** With `--host 0.0.0.0`, only `/api/sync/` answers other
  devices; the rest of the API (which has no login) still answers only this
  computer. Sync requests are signed with HMAC-SHA256 using the pairing code,
  so the code never crosses the network and a captured request expires after
  ten minutes. The content itself is plain HTTP on your LAN.
  `sync-info --regenerate` makes a new code.
- **Merging.** A post read on either side is read on both. For saved, removed,
  notes, topics, plan settings and the day's plan, the newer change wins; two
  automatic plans of the same day keep the desktop's. Unfollowing a source or
  removing a filter carries over instead of syncing back.
- How it works: SQLite triggers stamp every change (`changed_at`, epoch ms) on
  both sides, deletions leave tombstones, and one signed request exchanges
  everything changed since the last sync -- see `posdater/sync.py`.

Build and install (needs JDK 17+ and the Android SDK; `android/local.properties`
points Gradle at it):

```bash
cd android
./gradlew :app:testDebugUnitTest      # JVM tests for parser, filters, planner
./gradlew :app:assembleDebug          # app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Google's own hosts (`dl.google.com`, Google Maven) refuse some networks.
`settings.gradle.kts` therefore pulls Google's Android artifacts from the
Myket mirror (`maven.myket.ir`); the SDK packages can be taken from the
Tencent mirror (`mirrors.cloud.tencent.com/AndroidSDK`), checking each zip
against the SHA-1 in its `repository2-3.xml`.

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
| `POSDATER_DELIVERY_MODE` | `each` | `digest` sends the queue as a few list messages |
| `POSDATER_POLL_INTERVAL` | `3600` | daemon-mode poll interval |

## Layout

```
posdater/       core: sources -> feeds -> store -> notify, tied together by service
main.py         CLI
services/       telegram_bot.py: --once for a timer, or a polling daemon
api/            FastAPI web UI + PWA (templates/, static/: app.js, app.css, sw.js, manifest)
tools/          make_icons.py: regenerates the app icons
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

## License

[MIT](LICENSE)
