"""Serve the DowFlow Stremio bundle below the central entry point.

The build uses relative asset URLs, so mounting it at ``/stremio`` works
without rewriting the bundle.  The player itself calls ``/streaming-server``
and ``/hlsv2`` against its own origin; those root paths are proxied to the
Streaming Server by the local server.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.routing import Route

LOGGER = logging.getLogger("dowflow.local-server.stremio")

SERVICE_WORKER_STUB = b"""// DowFlow: the application is served from a local bundle, no offline copy.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        for (const name of await caches.keys()) {
            await caches.delete(name);
        }
        await self.registration.unregister();
    })());
});
"""


def _safe_file(root: Path, relative: str) -> Path | None:
    if not relative:
        return None
    candidate = (root / relative.lstrip("/")).resolve()
    try:
        candidate.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def create_stremio_app(build_dir: Path, *, ensure=None) -> Starlette:
    root = Path(build_dir)
    index = root / "index.html"
    ensured = False
    ensure_lock = asyncio.Lock()

    async def ensure_once() -> None:
        nonlocal ensured
        if ensured or ensure is None:
            return
        async with ensure_lock:
            if ensured:
                return
            try:
                await ensure()
            except Exception as exc:  # a missing server is reported by the UI
                LOGGER.warning("Streaming Server could not be started: %s", exc)
            ensured = True

    async def page(request: Request) -> Response:
        relative = str(request.path_params.get("path") or "").strip("/")
        if not relative or relative == "index.html":
            await ensure_once()
            if not index.is_file():
                return HTMLResponse(
                    "<h1>DowFlow</h1><p>The Stremio bundle is not built. "
                    "Run <code>npm run build</code> in <code>films/stremio-web</code>.</p>",
                    status_code=503,
                    headers={"Cache-Control": "no-store"},
                )
            return FileResponse(index, headers={"Cache-Control": "no-cache"})

        if relative == "service-worker.js":
            return Response(
                SERVICE_WORKER_STUB,
                media_type="application/javascript",
                headers={"Cache-Control": "no-store"},
            )

        candidate = _safe_file(root, relative)
        if candidate is not None:
            return FileResponse(candidate, headers={"Cache-Control": "no-cache"})

        # Hash routing: an unknown route without a file extension is the app.
        if "." not in relative.rsplit("/", 1)[-1]:
            await ensure_once()
            if index.is_file():
                return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return Response("Not found", status_code=404)

    routes = [Route("/{path:path}", page, methods=["GET", "HEAD"])]
    return Starlette(routes=routes)
