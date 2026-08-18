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
```

Following a source records its current posts as already seen, so a busy tag
doesn't dump its backlog on you. Pass `--backfill` if you do want them.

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

A post is marked delivered only after Telegram confirms the send, so a crash
mid-run redelivers nothing and drops nothing.

## Web UI

```bash
pip install -r requirements-web.txt
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

The page reads from SQLite and does no network I/O, so it loads instantly no
matter how many sources you follow; "Check feeds" is what goes out to the
network. The write endpoints are unauthenticated — keep it bound to
`127.0.0.1`.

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
| `POSDATER_SEND_INTERVAL` | `3` | seconds between Telegram messages |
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

## Tests

```bash
python3 -m unittest discover -s tests -v
```
