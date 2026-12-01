"""Web UI for Posdater.

Two things shape this design:

* Rendering the page does **no** network I/O. Feeds land in SQLite via an
  explicit refresh; the page reads rows. The first version re-fetched every
  feed on every page load.
* A refresh runs in a background job. With 30+ Medium sources and per-host
  throttling a full pass takes a minute, so the request returns immediately and
  the page polls ``/api/refresh/status`` to show live progress.

Run it from the repository root::

    uvicorn api.main:app --host 127.0.0.1 --port 8000

Binding to 127.0.0.1 matters: the write endpoints are unauthenticated, on the
assumption this is a personal tool on your own machine.

It is also an installable PWA: ``/manifest.webmanifest`` and a service worker at
``/sw.js`` (served from the root so its scope covers the whole app) let Chrome,
Edge and Android install it as a standalone app that opens offline with the
last list it saw.
"""

from __future__ import annotations

import hashlib
import logging
import sys
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from posdater import config, plan, service, sync  # noqa: E402
from posdater.feeds import FeedError  # noqa: E402
from posdater.htmlclean import reading_minutes, safe_url, sanitize  # noqa: E402
from posdater.jobs import RefreshJob  # noqa: E402
from posdater.sources import KIND_LABELS, InvalidSource  # noqa: E402
from posdater.store import Store  # noqa: E402

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Posdater", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
store = Store()
refresh_job = RefreshJob(store)


def asset_version() -> str:
    """Changes whenever app.css or app.js does, so a deploy is never masked by a
    cached copy (the service worker serves /static stale-while-revalidate)."""
    digest = hashlib.sha1()
    for name in ("app.css", "app.js"):
        digest.update((STATIC_DIR / name).read_bytes())
    return digest.hexdigest()[:10]

# Feed bodies are third-party HTML shown in our origin. They are sanitised on
# the way in, and this policy is the second wall: no inline or foreign script,
# no plugins, no framing. Images may come from anywhere -- that is what posts
# are made of.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' https: http: data:; connect-src 'self'; worker-src 'self'; "
       "manifest-src 'self'; object-src 'none'; frame-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@app.middleware("http")
async def lan_guard(request: Request, call_next):
    """Only the signed sync endpoint is reachable from other machines.

    Run with ``--host 0.0.0.0`` so the phone can sync, and the rest of the
    API -- which has no authentication -- still answers only this machine.
    """
    host = request.client.host if request.client else None
    if host not in LOOPBACK and not request.url.path.startswith("/api/sync/"):
        return JSONResponse({"detail": "Only /api/sync/ is reachable from other devices."}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/api/docs") and request.url.path != "/openapi.json":
        response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


class SourceIn(BaseModel):
    kind: str = Field(..., description="one of " + ", ".join(KIND_LABELS))
    value: str = Field(..., min_length=1, max_length=2048)
    backfill: bool | None = None


class GuidsIn(BaseModel):
    guids: list[str] = Field(default_factory=list, max_length=500)


class RuleIn(BaseModel):
    action: str = Field(..., pattern="^(mute|require)$")
    pattern: str = Field(..., min_length=1, max_length=200)
    source_id: int | None = None


class PlanSettingsIn(BaseModel):
    size: int | None = Field(None, ge=1, le=10)
    max_minutes: int | None = Field(None, ge=3, le=120)
    expire_days: int | None = Field(None, ge=0, le=365)
    schedule: dict[str, str | None] | None = None


class TopicIn(BaseModel):
    topic: str | None = Field(None, max_length=40)


class NoteIn(BaseModel):
    note: str = Field("", max_length=2000)


class GuidIn(BaseModel):
    guid: str = Field(..., min_length=1, max_length=2048)


class OpmlIn(BaseModel):
    opml: str = Field(..., min_length=1, max_length=2 * 1024 * 1024)
    backfill: bool | None = None


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    # The page is a shell: everything in it is loaded from the API, so the
    # service worker can cache it once and open the app offline.
    response = templates.TemplateResponse(
        request, "posts.html", {"kinds": KIND_LABELS, "v": asset_version()})
    response.headers["Cache-Control"] = "no-cache"
    return response


# ------------------------------------------------------------------------ PWA


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest",
                        media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # Served from the root, not /static, so its scope is the whole app.
    return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC_DIR / "icons" / "icon-192.png", media_type="image/png")


@app.get("/share", include_in_schema=False)
def share_target(url: str = "", text: str = "", title: str = ""):
    """Android's share sheet lands here (manifest share_target).

    Apps put the shared link in ``url`` or, often, inside ``text``. Whatever is
    found is handed to the page, which pre-fills the Follow box with it.
    """
    candidate = safe_url(url)
    if not candidate:
        for word in f"{text} {title}".split():
            candidate = safe_url(word.strip("<>()[]\"'"))
            if candidate:
                break
    target = "/"
    if candidate:
        target = f"/?follow={quote(candidate, safe='')}"
    return RedirectResponse(target, status_code=303)


# --------------------------------------------------------------------- reading


@app.get("/api/posts")
def posts(
    q: str = Query("", max_length=200),
    unread_only: bool = True,
    source_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
    hidden: bool = False,
    scope: str | None = Query(None, pattern="^(unread|all|starred|hidden)$"),
    topic: str | None = Query(None, max_length=40),
):
    starred = False
    if scope:
        unread_only, hidden, starred = scope == "unread", scope == "hidden", scope == "starred"
    return {"posts": store.search(q, unread_only=unread_only, source_id=source_id,
                                  limit=limit, hidden=hidden, starred=starred, topic=topic)}


@app.get("/api/posts/{post_id}")
def post_detail(post_id: int):
    """One post with its body, for the reader view."""
    post = store.get_post(post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="No such post.")
    # Re-sanitised on the way out too: stored bodies predate any later
    # tightening of the allow-list.
    content, _ = sanitize(post.get("content"), post["url"])
    post["content"] = content or None
    post["minutes"] = reading_minutes(content) if content else None
    return post


@app.get("/api/random")
def random_post(source_id: int | None = None):
    """A random unread post -- for when you do not know what to read."""
    post_id = store.random_unread(source_id)
    if post_id is None:
        raise HTTPException(status_code=404, detail="Nothing unread.")
    return {"id": post_id}


@app.get("/api/activity")
def activity(days: int = Query(14, ge=1, le=90)):
    return {"days": store.activity(days)}


@app.get("/api/sources")
def sources():
    return {"sources": store.source_counts()}


@app.get("/api/stats")
def stats():
    return store.stats()


# -------------------------------------------------------------------- refresh


@app.post("/api/refresh")
def start_refresh(batch: int | None = Query(None, ge=1)):
    """Kick off a background fetch. Returns at once; poll the status endpoint."""
    started, state = refresh_job.start(batch=batch)
    return {"started": started, **state}


@app.get("/api/refresh/status")
def refresh_status():
    return refresh_job.state


# ------------------------------------------------------------------- mutating


@app.post("/api/sources", status_code=201)
def add_source(payload: SourceIn):
    try:
        source, seen, pending = service.add_source(
            store, payload.kind, payload.value, payload.backfill)
    except InvalidSource as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FeedError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"id": source.id, "display": source.display, "seeded": seen, "pending": pending}


@app.delete("/api/sources/{source_id}")
def remove_source(source_id: int):
    if not store.remove_source_by_id(source_id):
        raise HTTPException(status_code=404, detail="No such source.")
    return {"message": "Unfollowed."}


@app.post("/api/sources/{source_id}/refresh")
def refresh_one_source(source_id: int):
    """Check a single feed. Fast enough to answer inline, unlike a full pass."""
    source, report = service.refresh_source(store, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="No such source.")
    return {
        "id": source.id,
        "display": source.display,
        "fetched": report.fetched,
        "new": report.new,
        "error": report.failed_feeds[0][1] if report.failed_feeds else None,
    }


@app.post("/api/sources/{source_id}/backfill")
def backfill_source(source_id: int):
    """Treat a source's posts as new again."""
    count = store.unseed_source(source_id)
    return {"restored": count}


@app.post("/api/read")
def mark_read(payload: GuidsIn):
    return {"marked": store.mark_read(payload.guids)}


@app.post("/api/unread")
def mark_unread(payload: GuidsIn):
    return {"marked": store.mark_unread(payload.guids)}


@app.post("/api/star")
def star(payload: GuidsIn):
    return {"starred": store.set_starred(payload.guids, True)}


@app.post("/api/unstar")
def unstar(payload: GuidsIn):
    return {"unstarred": store.set_starred(payload.guids, False)}


@app.post("/api/hide")
def hide_posts(payload: GuidsIn):
    """Remove posts for good. They are kept as tombstones so a refresh cannot
    re-add them; see Store.hide."""
    return {"hidden": store.hide(payload.guids)}


@app.post("/api/unhide")
def unhide_posts(payload: GuidsIn):
    return {"restored": store.unhide(payload.guids)}


@app.post("/api/read-all")
def mark_all_read():
    return {"marked": store.mark_all_read()}


# ---------------------------------------------------------------------- rules


@app.get("/api/rules")
def list_rules():
    return {"rules": store.rules()}


@app.post("/api/rules", status_code=201)
def add_rule(payload: RuleIn):
    try:
        rule_id = store.add_rule(payload.action, payload.pattern, payload.source_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"id": rule_id, "filtered": service.apply_rules_to_unread(store)}


@app.delete("/api/rules/{rule_id}")
def remove_rule(rule_id: int):
    if not store.remove_rule(rule_id):
        raise HTTPException(status_code=404, detail="No such rule.")
    return {"message": "Removed."}


# ----------------------------------------------------------------------- OPML


@app.get("/api/opml")
def opml_export():
    return Response(
        service.export_opml(store), media_type="text/x-opml; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="posdater.opml"'})


@app.post("/api/opml")
def opml_import(payload: OpmlIn):
    try:
        report = service.import_opml(store, payload.opml, backfill=payload.backfill)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"added": report.added, "existing": len(report.existing),
            "invalid": [f"{u}: {e}" for u, e in report.invalid]}


# ----------------------------------------------------------------- daily plan


@app.get("/api/plan")
def get_plan():
    """Today's plan, picked on first request of the day."""
    return plan.build(store)


@app.post("/api/plan/rebuild")
def rebuild_plan():
    return plan.build(store, rebuild=True)


@app.post("/api/plan/replace")
def replace_in_plan(payload: GuidIn):
    try:
        return plan.replace(store, payload.guid)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/plan/settings")
def get_plan_settings():
    settings = plan.load_settings(store)
    return {**settings.__dict__, "topics": store.topics(), "weekdays": plan.WEEKDAYS}


@app.put("/api/plan/settings")
def put_plan_settings(payload: PlanSettingsIn):
    try:
        settings = plan.save_settings(store, payload.size, payload.max_minutes,
                                      payload.expire_days, payload.schedule)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    expired = store.expire_unread(settings.expire_days) if settings.expire_days else 0
    return {**settings.__dict__, "topics": store.topics(), "weekdays": plan.WEEKDAYS,
            "expired": expired}


@app.put("/api/sources/{source_id}/topic")
def set_topic(source_id: int, payload: TopicIn):
    if not store.set_source_topic(source_id, payload.topic):
        raise HTTPException(status_code=404, detail="No such source.")
    return {"topics": store.topics()}


@app.put("/api/posts/{post_id}/note")
def set_note(post_id: int, payload: NoteIn):
    if not store.set_note(post_id, payload.note):
        raise HTTPException(status_code=404, detail="No such post.")
    return {"saved": True}


@app.get("/api/notes")
def notes(days: int = Query(7, ge=1, le=365)):
    return {"notes": store.notes(days)}


# ----------------------------------------------------------------- phone sync

MAX_SYNC_BYTES = 64 * 1024 * 1024


async def _signed_body(request: Request) -> bytes:
    body = await request.body()
    if len(body) > MAX_SYNC_BYTES:
        raise HTTPException(status_code=413, detail="Sync payload too large.")
    problem = sync.verify(store, request.headers.get("X-Posdater-Time"),
                          request.headers.get("X-Posdater-Signature"), body)
    if problem:
        raise HTTPException(status_code=401, detail=problem)
    return body


@app.get("/api/sync/ping", include_in_schema=False)
async def sync_ping(request: Request):
    await _signed_body(request)
    return {"ok": True, "name": "Posdater", "sources": store.stats()["sources"]}


@app.post("/api/sync/v1", include_in_schema=False)
async def sync_v1(request: Request):
    """One full two-way sync with the Android app; see posdater/sync.py."""
    import json as _json
    body = await _signed_body(request)
    try:
        payload = _json.loads(body or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Body is not JSON.") from exc
    result = await run_in_threadpool(sync.handle, store, payload)
    return Response(sync.encode(result), media_type="application/json")


@app.get("/api/pairing")
def pairing(request: Request):
    """Shown in the web UI's Phone sync tab (this machine only)."""
    port = request.url.port or 8000
    return {"code": sync.pairing_code(store),
            "addresses": [f"{ip}:{port}" for ip in sync.lan_addresses()],
            "last_sync": store.get_meta(sync.LAST_SYNC_KEY)}


@app.post("/api/pairing/regenerate")
def regenerate_pairing(request: Request):
    sync.regenerate(store)
    return pairing(request)


@app.get("/api/topics")
def topics():
    return {"topics": store.topics()}
