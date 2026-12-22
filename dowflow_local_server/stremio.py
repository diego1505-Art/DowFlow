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

# Runs before the Stremio bundle.  Old DowFlow versions left the legacy
# ``5001/film`` and ``8080`` streaming-server entries in the Stremio profile;
# the fork only appended the current URL, so those dead entries stayed in the
# settings list.  Replace the list with the central proxy and make sure the
# bundle receives the local API/streaming parameters even when /stremio is
# opened directly (the Close button used to do exactly that).
LOCAL_CONFIG_SCRIPT = """<script>
(function () {
  try {
    var server = location.origin + '/streaming-server';
    var params = new URLSearchParams(location.search);
    try {
      var stored = JSON.parse(localStorage.getItem('streaming_server_urls') || 'null');
      var items = stored && stored.items;
      var urls = items ? Object.keys(items) : [];
      if (!items || urls.length !== 1 || urls[0] !== server) {
        var next = {uid: null, items: {}};
        next.items[server] = new Date().toISOString();
        localStorage.setItem('streaming_server_urls', JSON.stringify(next));
      }
    } catch (storageError) { /* the app keeps its stored profile */ }
    // A profile written before the central server points the DowFlow addon at
    // the old standalone 8090 port, which no longer exists: the core then
    // filters the addon out and no stream appears. Move it to this origin
    // before the bundle starts, even when an older bundle is served.
    try {
      var profile = JSON.parse(localStorage.getItem('profile') || 'null');
      var addons = profile && Array.isArray(profile.addons) ? profile.addons : [];
      var manifestUrl = location.origin + '/addon/manifest.json';
      var repaired = false;
      for (var index = 0; index < addons.length; index += 1) {
        var addon = addons[index];
        if (!addon || !addon.manifest || addon.manifest.id !== 'org.dowflow.extension') continue;
        if (addon.transportUrl === manifestUrl) continue;
        addon.transportUrl = manifestUrl;
        repaired = true;
      }
      if (repaired) {
        localStorage.setItem('profile', JSON.stringify(profile));
      }
    } catch (profileError) { /* the app keeps its stored profile */ }
    if (params.get('dowflowApi') !== location.origin || params.get('streamingServerUrl') !== server) {
      var target = new URL(location.href);
      target.searchParams.set('dowflowApi', location.origin);
      target.searchParams.set('streamingServerUrl', server);
      location.replace(target.toString());
    }
  } catch (error) { /* the app still loads with the profile URL */ }
})();
</script>"""


def _index_response(index: Path) -> Response:
    """Serve the Stremio shell with the local configuration bootstrap."""
    try:
        page = index.read_text(encoding="utf-8")
    except OSError:
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    if "<body>" in page:
        page = page.replace("<body>", "<body>" + LOCAL_CONFIG_SCRIPT, 1)
    else:
        page += LOCAL_CONFIG_SCRIPT
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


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
            return _index_response(index)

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
                return _index_response(index)
        return Response("Not found", status_code=404)

    routes = [Route("/{path:path}", page, methods=["GET", "HEAD"])]
    return Starlette(routes=routes)
