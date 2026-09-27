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
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from posdater import config, service  # noqa: E402
from posdater.feeds import FeedError  # noqa: E402
from posdater.jobs import RefreshJob  # noqa: E402
from posdater.sources import KIND_LABELS, InvalidSource  # noqa: E402
from posdater.store import Store  # noqa: E402

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

app = FastAPI(title="Posdater", docs_url="/api/docs")
store = Store()
refresh_job = RefreshJob(store)


class SourceIn(BaseModel):
    kind: str = Field(..., description="one of " + ", ".join(KIND_LABELS))
    value: str = Field(..., min_length=1, max_length=2048)
    backfill: bool | None = None


class GuidsIn(BaseModel):
    guids: list[str] = Field(default_factory=list, max_length=500)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(
        request,
        "posts.html",
        {
            "posts": store.search("", unread_only=True, limit=200),
            "sources": store.source_counts(),
            "stats": store.stats(),
            "kinds": KIND_LABELS,
            "batch_default": config.BATCH_SIZE or 0,
        },
    )


# --------------------------------------------------------------------- reading


@app.get("/api/posts")
def posts(
    q: str = Query("", max_length=200),
    unread_only: bool = True,
    source_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
    hidden: bool = False,
):
    return {"posts": store.search(q, unread_only=unread_only, source_id=source_id,
                                  limit=limit, hidden=hidden)}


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
