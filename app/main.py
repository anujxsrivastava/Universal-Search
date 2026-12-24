"""AI Universal Personal Search - local web prototype.

Run bound to 127.0.0.1 only; nothing leaves the machine.
Milestone 2: files are stored in SQLite and rescans are incremental.
Milestone 3: background text extraction (text, DOCX, XLSX, PPTX, PDF) and OCR (images, scanned PDFs).
Milestone 4: ranked keyword/phrase search with filters, snippets, thumbnails.
Milestone 5: retries, index reset, folder management, missing-file handling.
Milestone 6: semantic image search (find photos by what they show), combined with keyword search.
Extras: results can be limited to one folder, folders can be skipped, folders are rescanned automatically.
"""
from __future__ import annotations

import itertools
import logging
import os
import subprocess
import sys
import threading
from functools import wraps
from urllib.parse import urlsplit
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, search, semantic, thumbs, duplicates, document_semantic, e5
from .autoscan import AutoScanner
from .monitor import Monitor
from .indexer import forget_excluded, forget_folder, sync_folder
from .scanner import scan_folder, safe_indexed_path
from .worker import IndexWorker, retry_failed

log = logging.getLogger("universal_search")


class _QuietStatusLogs(logging.Filter):
    """The page polls two status endpoints every second or two while indexing; keep them out of the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return "/api/index/status" not in msg and "/api/semantic/status" not in msg


logging.getLogger("uvicorn.access").addFilter(_QuietStatusLogs())

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

worker = IndexWorker()
semantic_worker = semantic.SemanticWorker(busy=lambda: worker.running)  # waits while OCR/text work runs
DEFAULT_AUTOSCAN = {"enabled": True, "minutes": 10}


def _autoscan_settings() -> tuple[bool, float]:
    with db.connect() as conn:
        s = db.get_setting(conn, "autoscan", DEFAULT_AUTOSCAN)
    return bool(s.get("enabled")), float(s.get("minutes", 10)) * 60


autoscanner = AutoScanner(run=lambda: _rescan_all(), load=_autoscan_settings)


def _watch_roots():
    with db.connect() as conn:
        return [r["path"] for r in db.list_roots(conn) if os.path.isdir(r["path"])]


def _watch_enabled():
    with db.connect() as conn:
        return bool(db.get_setting(conn, "watch_files", False))


@asynccontextmanager
async def lifespan(app: FastAPI):
    autoscanner.start()
    monitor = Monitor(_watch_roots, _rescan_all, _watch_enabled)
    monitor.start()
    try:
        yield
    finally:
        monitor.stop()
        autoscanner.stop()
        worker.stop_and_wait(5)
        semantic_worker.stop_and_wait(5)


app = FastAPI(title="AI Universal Personal Search", lifespan=lifespan)
_loopback_hosts = {"127.0.0.1", "localhost", "::1"}
_scan_lock = threading.RLock()


def serialized(fn):
    @wraps(fn)
    def locked(*args, **kwargs):
        with _scan_lock:
            return fn(*args, **kwargs)
    return locked


@app.middleware("http")
async def local_requests(request: Request, call_next):
    # Host validation mitigates DNS rebinding. Non-simple mutation header and
    # same-origin checks protect browser requests from other websites.
    host = request.headers.get("host", "")
    try:
        hostname = urlsplit("//" + host).hostname
    except ValueError:
        hostname = None
    if hostname not in _loopback_hosts:
        return JSONResponse({"detail": "Only local loopback requests are allowed"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{host}":
        return JSONResponse({"detail": "Cross-origin requests are blocked"}, status_code=403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Cross-site requests are blocked"}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        if request.headers.get("x-universal-search") != "1":
            return JSONResponse({"detail": "Local application request header required"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


class ScanRequest(BaseModel):
    folder: str


class ExcludeRequest(BaseModel):
    add: str | None = None
    remove: str | None = None


class AutoScanRequest(BaseModel):
    enabled: bool
    minutes: int


def _indexed_file(path: str, must_exist: bool = True):
    """Only allow access to files in the index (blocks arbitrary path access)."""
    with db.connect() as conn:
        row = db.find_file(conn, path)
    if row is None:
        raise HTTPException(status_code=404, detail="File is not in the index")
    if must_exist and not safe_indexed_path(row["path"]):
        raise HTTPException(
            status_code=404,
            detail="This file no longer exists on disk (or its drive is unplugged). Rescan its folder to update the index.",
        )
    return row


def _excluded() -> list[str]:
    with db.connect() as conn:
        return list(db.get_setting(conn, "exclude", []))


@serialized
def _scan_and_sync(folder: str, exclude: list[str] | None = None) -> dict:
    try:
        result = scan_folder(folder, _excluded() if exclude is None else exclude)
    except (NotADirectoryError, OSError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    with db.connect() as conn:
        summary = sync_folder(conn, result)
        thumbs.cleanup(conn)  # drop previews of files that were removed or changed
    return summary


@serialized
def _rescan_all() -> list[dict]:
    """Rescan every known folder. Folders that are unavailable (unplugged drive) are left untouched."""
    with db.connect() as conn:
        roots = db.list_roots(conn)
    exclude = _excluded()
    out = []
    for r in roots:
        if not os.path.isdir(r["path"]):
            out.append({"root": r["path"], "unavailable": True})
            continue
        try:
            out.append(_scan_and_sync(r["path"], exclude))
        except HTTPException as e:
            out.append({"root": r["path"], "error": e.detail})
    worker.start()
    semantic_worker.start()
    return out


# Universal Search uses no service worker. If another app you ran on this address (127.0.0.1:8000)
# left one behind, the browser keeps using it and shows "This site can't be reached". Serving this
# replacement makes the browser swap the old worker for one that removes itself and reloads the page.
SW_CLEANUP = """// Universal Search does not use a service worker. This one only removes a leftover worker from another app.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    await self.registration.unregister();
    const windows = await self.clients.matchAll({ type: 'window' });
    windows.forEach((w) => w.navigate(w.url));
  })());
});
"""


@app.get("/sw.js")
def sw_cleanup():
    return Response(SW_CLEANUP, media_type="application/javascript", headers={"Cache-Control": "no-store"})


@app.post("/api/scan")
def api_scan(req: ScanRequest):
    summary = _scan_and_sync(req.folder)
    worker.start()  # extract text from new and changed files in the background
    semantic_worker.start()  # image embeddings, only if the model is installed
    return summary


@app.post("/api/rescan")
def api_rescan():
    return {"roots": _rescan_all()}


@app.get("/api/roots")
def api_roots():
    with db.connect() as conn:
        roots = db.list_roots(conn)
    for r in roots:
        r["available"] = os.path.isdir(r["path"])
    return {"roots": roots}


@app.post("/api/roots/remove")
@serialized
def api_roots_remove(req: ScanRequest):
    """Stop indexing a folder and forget everything indexed under it. Files on disk are untouched."""
    with db.connect() as conn:
        removed = forget_folder(conn, req.folder)
        thumbs.cleanup(conn)
    return {"removed": removed}


@app.get("/api/settings")
def api_settings():
    with db.connect() as conn:
        exclude = db.get_setting(conn, "exclude", [])
        auto = db.get_setting(conn, "autoscan", DEFAULT_AUTOSCAN)
        watch = db.get_setting(conn, "watch_files", False)
    return {"watch_files": watch, "exclude": exclude, "autoscan": {**DEFAULT_AUTOSCAN, **auto, **autoscanner.status()}}


@app.post("/api/settings/exclude")
@serialized
def api_settings_exclude(req: ExcludeRequest):
    """Add or remove a 'skip this folder' rule (a folder name like node_modules, or a full path)."""
    removed = 0
    with db.connect() as conn:
        items = list(db.get_setting(conn, "exclude", []))
        if req.add is not None:
            entry = req.add.strip().strip('"')
            if not entry:
                raise HTTPException(status_code=400, detail="Enter a folder name or a full path.")
            if entry.lower() not in (i.lower() for i in items):
                items.append(entry)
            removed = forget_excluded(conn, entry)  # files already indexed there leave the index now
            thumbs.cleanup(conn)
        if req.remove is not None:
            items = [i for i in items if i.lower() != req.remove.strip().lower()]
        db.set_setting(conn, "exclude", items)
    return {"exclude": items, "removed": removed}


@app.post("/api/settings/autoscan")
def api_settings_autoscan(req: AutoScanRequest):
    if not 1 <= req.minutes <= 1440:
        raise HTTPException(status_code=400, detail="Minutes must be between 1 and 1440.")
    with db.connect() as conn:
        db.set_setting(conn, "autoscan", {"enabled": req.enabled, "minutes": req.minutes})
    return {"enabled": req.enabled, "minutes": req.minutes}


@app.post("/api/settings/watch")
def api_settings_watch(enabled: bool):
    with db.connect() as conn:
        db.set_setting(conn, "watch_files", enabled)
    return {"enabled": enabled}


@app.get("/api/search")
def api_search(
    q: str = Query("", max_length=300),
    type: str | None = Query(None, pattern="^(image|pdf|document)$"),
    date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    sort: str = Query("relevance", pattern="^(relevance|newest|oldest)$"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    status: str | None = Query(None, pattern="^(pending|done|failed|needs_ocr|skipped)$"),
    mode: str = Query("auto", pattern="^(auto|keyword|semantic)$"),
    folder: str | None = Query(None, max_length=1000),
):
    """Keyword search, optionally combined with search by meaning (images that look like the query)."""
    hits = None
    semantic_error = None
    if q.strip() and mode != "keyword":
        if document_semantic.ready():
            try:
                with db.connect() as conn:
                    where, args = search._filter_clauses(type, date_from, date_to, status, folder)
                    allowed = ({r[0] for r in conn.execute(
                        "SELECT f.id FROM files f WHERE " + " AND ".join(where), args
                    )} if where else None)
                    hits = semantic.query_hits(conn, q, allowed=allowed) if semantic.ready() else []
                    docs = (document_semantic.query_hits(conn, q, allowed=allowed) if
                            conn.execute("SELECT 1 FROM document_vectors LIMIT 1").fetchone() else [])
                    if docs:
                        # Interleave independently calibrated rankings instead of comparing
                        # text-to-text cosine directly with text-to-image cosine.
                        hits = [h for pair in itertools.zip_longest(hits, docs)
                                for h in pair if h is not None]
            except ValueError as e:
                if "date" in str(e).lower():
                    raise HTTPException(status_code=400, detail=str(e))
                semantic_error = f"{e.__class__.__name__}: {e}"
            except Exception as e:  # a broken model must never break normal search
                semantic_error = f"{e.__class__.__name__}: {e}"  # not type(e): "type" is a parameter here
                log.warning("Semantic search failed: %s", semantic_error)
        if mode == "semantic" and hits is None:
            raise HTTPException(
                status_code=503,
                detail=semantic_error or "Search by meaning is not set up yet. Open Folders and indexing and download the model.",
            )
    try:
        with db.connect() as conn:
            if hits or (mode == "semantic" and hits is not None):
                result = search.run_hybrid_search(
                    conn, q, hits, mode, type, date_from, date_to, sort, limit, offset, status, folder=folder
                )
            else:
                if mode == "auto":
                    result = search.natural_fallback(conn, q, type=type, date_from=date_from, date_to=date_to,
                                                 sort=sort, limit=limit, offset=offset, status=status, folder=folder)
                else:
                    result = search.run_search(conn, q, type, date_from, date_to, sort, limit, offset, status, folder=folder)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    result["semantic_error"] = semantic_error
    return result


@app.get("/api/semantic/status")
def api_semantic_status():
    return semantic_worker.status()


@app.post("/api/semantic/download")
def api_semantic_download():
    """Download the model once (the only time this app uses the network). Needs the user's click."""
    semantic.downloader.start()
    return semantic_worker.status()


@app.post("/api/semantic/document/download")
def api_document_download():
    e5.start_download()
    return e5.status()


@app.post("/api/semantic/start")
def api_semantic_start():
    if not document_semantic.ready():
        raise HTTPException(status_code=400, detail="Download a model and install the packages first.")
    semantic_worker.start()
    return semantic_worker.status()


@app.post("/api/semantic/pause")
def api_semantic_pause():
    semantic_worker.pause()
    return semantic_worker.status()


@app.post("/api/semantic/retry")
def api_semantic_retry():
    with db.connect() as conn:
        n = semantic.retry_failed(conn)
    semantic_worker.start()
    return {"requeued": n}


@app.get("/api/duplicates")
def api_duplicates():
    with db.connect() as conn:
        return {"groups": duplicates.groups(conn)}


@app.post("/api/duplicates/scan")
def api_duplicates_scan():
    with db.connect() as conn:
        duplicates.backfill(conn)
        return {"groups": duplicates.groups(conn)}


@app.get("/api/files")
def api_files(
    type: str | None = Query(None, pattern="^(image|pdf|document)$"),
    limit: int = Query(300, ge=1, le=2000),
):
    with db.connect() as conn:
        files = db.list_files(conn, type, limit)
        total = db.count_files(conn, type)
        root = db.last_root(conn)
    return {"root": root, "count": total, "files": files}


@app.get("/api/index/status")
def api_index_status():
    return worker.status()


@app.post("/api/index/start")
def api_index_start():
    worker.start()
    return worker.status()


@app.post("/api/index/pause")
def api_index_pause():
    worker.pause()
    return worker.status()


@app.post("/api/index/retry")
def api_index_retry():
    """Re-queue failed files and files that were waiting for an OCR engine."""
    with db.connect() as conn:
        n = retry_failed(conn)
    worker.start()
    return {"requeued": n}


@app.post("/api/index/reset")
@serialized
def api_index_reset():
    """Delete the whole search index and all previews. Original files are never touched."""
    if not (worker.stop_and_wait(60) and semantic_worker.stop_and_wait(60)):
        raise HTTPException(status_code=409, detail="Indexing is still stopping. Try again in a moment.")
    with db.connect() as conn:
        db.reset_index(conn)
    thumbs.clear()
    return {"reset": True}


@app.get("/api/content")
def api_content(path: str, max_chars: int = Query(20000, ge=100, le=200000)):
    row = _indexed_file(path, must_exist=False)  # stored text stays readable even if the file is gone
    with db.connect() as conn:
        content = db.get_content(conn, row["id"], max_chars)
    return {"name": row["name"], "status": row["status"], "content": content}


@app.get("/api/preview")
def api_preview(path: str):
    row = _indexed_file(path)
    if row["type"] != "image":
        raise HTTPException(status_code=400, detail="Preview only for images")
    return FileResponse(row["path"])


@app.get("/api/thumb")
def api_thumb(path: str):
    row = _indexed_file(path)
    if row["type"] != "image":
        raise HTTPException(status_code=404, detail="Only images have previews")
    thumb = thumbs.get_thumbnail(row)
    if thumb is None:
        raise HTTPException(status_code=415, detail="No preview available")
    return FileResponse(thumb, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/reveal")
def api_reveal(path: str):
    """Show the original file in Windows Explorer."""
    row = _indexed_file(path)
    if sys.platform != "win32":
        raise HTTPException(status_code=501, detail="Show in folder is implemented for Windows only")
    subprocess.Popen(["explorer", f"/select,{row['path']}"])  # noqa: S603 - path comes from the index
    return {"revealed": row["name"]}


@app.post("/api/open")
def api_open(path: str):
    """Open the original file in the system's default viewer (Windows)."""
    row = _indexed_file(path)
    if sys.platform != "win32":
        raise HTTPException(status_code=501, detail="Open is implemented for Windows only")
    os.startfile(row["path"])  # noqa: S606 - path is validated against the index
    return {"opened": row["name"]}


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
