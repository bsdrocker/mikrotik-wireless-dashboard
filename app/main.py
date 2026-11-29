"""FastAPI app: REST endpoints, SSE stream, static UI."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .collector import Collector
from .config import Settings
from .store import Store

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("app")

STATIC = os.path.join(os.path.dirname(__file__), "static")


def make_source(settings: Settings):
    if settings.mock:
        from .mock import MockSource
        log.info("MT_MOCK=1: simulating a CAPsMAN environment")
        return MockSource(settings)
    from .routeros import RouterOSSource
    log.info("polling %s every %ss", settings.url, settings.poll_interval)
    return RouterOSSource(settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    store = Store(settings.db_path)
    source = make_source(settings)
    collector = Collector(settings, store, source)
    app.state.settings, app.state.store, app.state.collector = settings, store, collector
    task = asyncio.create_task(collector.run())
    try:
        yield
    finally:
        task.cancel()
        await source.close()


app = FastAPI(title="MikroTik Wireless Dashboard", lifespan=lifespan)


def _json(data) -> JSONResponse:
    return JSONResponse(content=data)


@app.get("/api/health")
async def health():
    c: Collector = app.state.collector
    return {"ok": c.error is None, "error": c.error, "last_ok": c.last_ok}


@app.get("/api/snapshot")
async def snapshot():
    return _json(app.state.collector.snapshot)


@app.get("/api/stream")
async def stream():
    """Server-Sent Events: one `snapshot` event per poll."""
    collector: Collector = app.state.collector
    queue: asyncio.Queue = asyncio.Queue(maxsize=4)
    loop = asyncio.get_running_loop()

    def push(snap):
        try:
            queue.put_nowait(snap)
        except asyncio.QueueFull:
            pass

    unsubscribe = collector.subscribe(push)

    async def gen():
        try:
            yield f"event: snapshot\ndata: {json.dumps(collector.snapshot)}\n\n"
            while True:
                try:
                    snap = await asyncio.wait_for(queue.get(), timeout=20)
                    yield f"event: snapshot\ndata: {json.dumps(snap)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            unsubscribe()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/events")
async def events(limit: int = Query(200, le=2000), mac: str | None = None, kind: str | None = None,
                 ap: str | None = None, hours: float | None = None, before_id: int | None = None):
    store: Store = app.state.store
    since = time.time() - hours * 3600 if hours else None
    return _json(store.events(limit=limit, mac=mac.upper() if mac else None, kind=kind, since=since, ap=ap,
                              before_id=before_id))


@app.get("/api/clients")
async def clients():
    """All clients ever seen (online first), for the journey picker."""
    return _json(app.state.store.known_clients())


@app.get("/api/clients/{mac}")
async def client_detail(mac: str, hours: float = Query(6, le=24 * 30)):
    mac = mac.upper()
    store: Store = app.state.store
    known = next((k for k in store.known_clients() if k["mac"] == mac), None)
    live = next((c for c in app.state.collector.snapshot["clients"] if c["mac"] == mac), None)
    if not known and not live:
        raise HTTPException(404, "unknown client")
    since = time.time() - hours * 3600
    return _json({
        "client": live or known,
        "known": known,
        "samples": store.samples(mac, since),
        "events": store.events(limit=500, mac=mac, since=since),
    })


@app.get("/api/aps")
async def aps():
    return _json(app.state.store.known_aps())


DASH_USER = os.environ.get("DASH_USER", "")
DASH_PASS = os.environ.get("DASH_PASS", "")


@app.middleware("http")
async def basic_auth(request, call_next):
    """Optional HTTP basic auth (DASH_USER / DASH_PASS). /api/health stays open for container healthchecks."""
    if not DASH_USER or request.url.path == "/api/health":
        return await call_next(request)
    header = request.headers.get("authorization", "")
    ok = False
    if header.startswith("Basic "):
        try:
            user, _, pwd = base64.b64decode(header[6:]).decode().partition(":")
            ok = secrets.compare_digest(user, DASH_USER) and secrets.compare_digest(pwd, DASH_PASS)
        except Exception:
            ok = False
    if not ok:
        return Response("authentication required", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="wireless dashboard", charset="UTF-8"'})
    return await call_next(request)


@app.middleware("http")
async def no_cache_static(request, call_next):
    """The UI is tiny; always revalidate so edits (and upgrades) show up without a hard refresh."""
    response = await call_next(request)
    if request.url.path.startswith("/static") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"))
