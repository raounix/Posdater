"""Web UI for Posdater.

The important change from the first version: rendering the page does **no**
network I/O. Feeds are fetched into SQLite by an explicit refresh (button, CLI,
or the bot), and the page just reads unread rows out of the database. The old
version re-fetched every feed on every page load, so the page got slower with
each source added and hammered Medium on refresh.

Run it with::

    uvicorn api.main:app --host 127.0.0.1 --port 8000

from the repository root. Binding to 127.0.0.1 matters: the mutation endpoints
are unauthenticated by design, on the assumption this is a personal tool on
your own machine.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from posdater import service  # noqa: E402
from posdater.feeds import FeedError  # noqa: E402
from posdater.sources import KIND_LABELS, InvalidSource  # noqa: E402
from posdater.store import Store  # noqa: E402

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

app = FastAPI(title="Posdater", docs_url="/api/docs")
store = Store()


class SourceIn(BaseModel):
    kind: str = Field(..., description="one of " + ", ".join(KIND_LABELS))
    value: str = Field(..., min_length=1, max_length=2048)
    backfill: bool = False


class GuidsIn(BaseModel):
    guids: list[str] = Field(default_factory=list, max_length=500)


@app.get("/", response_class=HTMLResponse)
def index(request: Request, limit: int = 200):
    return templates.TemplateResponse(
        request,
        "posts.html",
        {
            "posts": store.unread(limit=limit),
            "sources": store.sources(active_only=False),
            "stats": store.stats(),
            "kinds": KIND_LABELS,
        },
    )


@app.post("/api/refresh")
def refresh():
    """Check every feed. Blocking, so FastAPI runs it in its threadpool."""
    report = service.refresh(store)
    return {
        "fetched": report.fetched,
        "new": report.new,
        "errors": [f"{name}: {err}" for name, err in report.failed_feeds],
    }


@app.get("/api/unread")
def unread(limit: int = 200):
    return {"posts": store.unread(limit=limit)}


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


@app.post("/api/read")
def mark_read(payload: GuidsIn):
    return {"marked": store.mark_read(payload.guids)}


@app.post("/api/read-all")
def mark_all_read():
    return {"marked": store.mark_all_read()}


@app.get("/api/stats")
def stats():
    return store.stats()
