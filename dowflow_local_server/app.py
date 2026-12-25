"""The single DowFlow entry point.

Everything a local client needs is served from this ASGI application:

* Flask keeps every historical route at ``/``;
* DowFlow Extension is mounted at ``/addon`` with its Stremio protocol paths
  also available at the root for existing addon URLs;
* Stremio Web is mounted at ``/stremio`` and its player endpoints are proxied
  from the root;
* Comet, WAStream, LooStream, Keyless and MediaFusion are reachable only
  through ``/engines/<name>``;
* ``/api/server`` exposes health and lifecycle without exposing a Debrid key.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Starlette's WSGIMiddleware is deprecated and scheduled for removal.  a2wsgi
# provides the same ASGI-to-WSGI bridge and does not depend on that class.
from a2wsgi import WSGIMiddleware
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.responses import Response

from .config import (
    ADDON_PREFIX,
    ADDON_ROOT_ALIASES,
    DEFAULT_HOST,
    DEFAULT_PORT,
    ENGINES,
    PROXY_CONNECT_TIMEOUT_SECONDS,
    PROXY_TIMEOUT_SECONDS,
    STREAMING_PROXY_MAX_CONNECTIONS,
    STREAMING_ROOT_PATHS,
    STREAMING_SERVER_URL,
    STREAMING_TARGET,
    STREMIO_BUILD_DIR,
    STREMIO_PREFIX,
    public_url,
)
from .proxy import ProxyClient
from .security import DesktopSessionGuard, LocalOriginGuard
from .services import ServiceRegistry
from .stremio import create_stremio_app

LOGGER = logging.getLogger("dowflow.local-server")
LOCAL_SERVER_VERSION = "1.0"
UNSAFE_ACTIONS = {"start", "stop", "restart"}


def _streaming_path(path: str) -> bool:
    if path.startswith(("/proxy/http/", "/proxy/segment/", "/proxy/hls/")):
        return False
    if path == "/proxy" or path.startswith("/proxy/"):
        return True
    for prefix in STREAMING_ROOT_PATHS:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return bool(re.match(r"^/[a-f0-9]{40}(/|$)", path, re.IGNORECASE))


class AddonAliasMiddleware:
    """Keep the historical addon URLs working from the central origin."""

    def __init__(self, app, aliases: tuple[str, ...] = ADDON_ROOT_ALIASES) -> None:
        self.app = app
        self.aliases = aliases

    def _alias(self, path: str) -> str:
        if path == ADDON_PREFIX or path.startswith(ADDON_PREFIX + "/"):
            return path
        for alias in self.aliases:
            if alias.endswith("/"):
                if path.startswith(alias):
                    return ADDON_PREFIX + path
            elif path == alias or path.startswith(alias + "/"):
                return ADDON_PREFIX + path
        return path

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in {"http", "websocket"}:
            path = str(scope.get("path") or "")
            alias = self._alias(path)
            if alias != path:
                scope = dict(scope)
                scope["path"] = alias
                if "raw_path" in scope:
                    scope["raw_path"] = alias.encode("utf-8")
        await self.app(scope, receive, send)


class AddonWarmupMiddleware:
    """Start the addon's engines when its protocol routes are used directly.

    Opening the Stremio page starts Comet and the optional engines.  The local
    addon is also a standard Stremio addon: a desktop or web Stremio client
    fetches ``/addon/manifest.json`` and ``/addon/stream/...`` without ever
    loading ``/stremio``.  Without this, those requests ran with no optional
    engine and DowFlow Ultimate answered ``{"streams": []}``.  The callback
    schedules the work once and returns immediately.
    """

    def __init__(self, app, warm=None) -> None:
        self.app = app
        self.warm = warm

    @staticmethod
    def _matches(scope) -> bool:
        if scope["type"] != "http":
            return False
        if str(scope.get("method") or "GET").upper() not in {"GET", "HEAD"}:
            return False
        path = str(scope.get("path") or "")
        return path in {"/manifest.json", "/addon/manifest.json"} or path.startswith(
            ("/addon/stream/", "/stream/")
        )

    async def __call__(self, scope, receive, send) -> None:
        if self.warm is not None and self._matches(scope):
            try:
                self.warm()
            except Exception as exc:  # a warmup failure must not fail the request
                LOGGER.warning("Addon engine warmup failed: %s", exc)
        await self.app(scope, receive, send)


def _serves_app_settings(scope) -> bool:
    """True for a browser page load of the DowFlow Settings page.

    ``/settings`` is also a Streaming Server path: the Stremio app asks it on
    its own origin for the server options.  The DowFlow menu links to
    ``/settings`` for its own page, so a page navigation (HTML accepted) must
    reach Flask while Stremio's fetch (JSON or ``*/*``) keeps being proxied.
    """
    if scope.get("type") != "http":
        return False
    if str(scope.get("method") or "GET").upper() not in {"GET", "HEAD"}:
        return False
    if str(scope.get("path") or "") != "/settings":
        return False
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in scope.get("headers") or ()
    }
    if "text/html" in headers.get("accept", "").lower():
        return True
    return headers.get("sec-fetch-dest", "").lower() == "document"


class StreamingPathDispatcher:
    """Send the player's root paths to the Streaming Server."""

    def __init__(
        self,
        app,
        *,
        proxy: ProxyClient,
        upstream: str,
        public_base: str,
        ensure=None,
    ) -> None:
        self.app = app
        self.proxy = proxy
        self.upstream = upstream
        self.public_base = public_base
        self.ensure = ensure
        self._last_ensure = 0.0
        self._ensure_interval = 10.0
        self.ws_upstream = upstream.replace("http://", "ws://", 1).replace(
            "https://", "wss://", 1
        )

    async def _ensure_running(self) -> None:
        if self.ensure is None:
            return
        now = time.monotonic()
        if now - self._last_ensure < self._ensure_interval:
            return
        self._last_ensure = now
        try:
            await self.ensure()
        except Exception as exc:
            LOGGER.warning("On-demand Streaming Server start failed: %s", exc)

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] in {"http", "websocket"}
            and _streaming_path(str(scope.get("path") or ""))
            and not _serves_app_settings(scope)
        ):
            await self._ensure_running()
            path = str(scope.get("path") or "")
            strip = (
                "/streaming-server"
                if path == "/streaming-server"
                or path.startswith("/streaming-server/")
                else ""
            )
            if scope["type"] == "http":
                request = Request(scope, receive)
                response = await self.proxy.forward(
                    request,
                    self.upstream,
                    strip_prefix=strip,
                    public_prefix="",
                    public_base=self.public_base,
                    service="streaming_server",
                )
                try:
                    await response(scope, receive, send)
                except Exception as exc:
                    # The player aborts segments when it seeks, and a restarted
                    # Streaming Server cuts its open sockets: log one line
                    # instead of printing a full ASGI traceback.
                    LOGGER.debug("Streaming response ended early: %s", exc)
            else:
                websocket = WebSocket(scope, receive, send)
                await self.proxy.forward_websocket(
                    websocket,
                    self.ws_upstream,
                    service="streaming_server",
                )
            return
        await self.app(scope, receive, send)


def _default_flask_app():
    return importlib.import_module("app").app


def _start_film_engines() -> None:
    """Start the torrent engine the DowFlow addon needs, once.

    Stremio asks the addon for streams as soon as a film page opens.  Without
    an engine the addon correctly answers ``{"streams": []}``, and the
    DowFlow group then disappears as if the addon were not installed.  Opening
    ``/stremio`` is the moment the stack is needed, whether or not the Films
    page was visited first, so the central entry starts it there.  Central
    mode starts only the Streaming Server and Comet: the addon and the Stremio
    bundle are served by this same server.
    """
    try:
        import film_service
    except Exception as exc:  # the film stack is optional for the local server
        LOGGER.warning("Film stack unavailable: %s", exc)
        return
    try:
        errors = film_service.ensure_stack()
    except Exception as exc:
        LOGGER.warning("Film stack could not start: %s", exc)
        return
    if errors:
        LOGGER.warning("Film stack reported: %s", "; ".join(errors))


async def start_optional_sources(extension_app, registry) -> None:
    """Start every optional engine the addon enabled and configured.

    The user's enabled engines are the sources the DowFlow group should show:
    without this, the addon asks services nobody started, pays a failed
    connection on every search and returns Comet alone.  MediaFusion is never
    started: it owns a Docker stack.  The shared ServiceRegistry records what
    this process started, so shutdown stops exactly those processes.
    """
    try:
        from dowflow_extension.engines.autostart import enabled_engine_names

        names = enabled_engine_names(
            extension_app.state.engines,
            extension_app.state.extension_config,
            include_comet=False,
        )
    except Exception:
        return
    for name in names:
        # A service that failed to start once can succeed on the next attempt:
        # Node or Python may still be releasing a port.  One retry is enough.
        for attempt in (1, 2):
            try:
                await registry.control(name, "start")
                break
            except Exception as exc:
                if attempt == 1:
                    await asyncio.sleep(2.0)
                    continue
                LOGGER.warning("%s engine start failed: %s", name, exc)


def _default_extension_app(port: int):
    from dataclasses import replace

    from dowflow_extension.app import create_app
    from dowflow_extension.install import migrate as migrate_addon
    from dowflow_extension.settings import load_settings

    settings = replace(
        load_settings(),
        host=DEFAULT_HOST,
        port=port,
        base_path=ADDON_PREFIX,
    )
    application = create_app(settings)
    # A profile written before the central entry point still points the addon
    # at the standalone 8090 port.  Repair it once, before Stremio is served.
    try:
        if migrate_addon(
            settings.profile_path, settings.manifest_url, application.state.manifest
        ):
            LOGGER.info("Stremio profile addon moved to %s", settings.manifest_url)
    except Exception as exc:  # a broken profile must not stop the server
        LOGGER.warning("Stremio profile migration failed: %s", exc)
    return application


async def _forward_engine(request: Request, target, path: str):
    state = request.app.state
    state.registry.touch(target.name)
    return await state.proxy.forward(
        request,
        target.upstream,
        strip_prefix=target.prefix,
        public_prefix=target.prefix,
        public_base=state.public_base,
        service=target.name,
    )


def create_local_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    flask_app=None,
    extension_app=None,
    registry: ServiceRegistry | None = None,
    proxy: ProxyClient | None = None,
    stremio_build_dir: Path = STREMIO_BUILD_DIR,
    allowed_hosts: set[str] | None = None,
    allowed_origins: set[str] | None = None,
    engines: dict[str, Any] | None = None,
    streaming_upstream: str = STREAMING_SERVER_URL,
) -> FastAPI:
    targets = engines or ENGINES
    if host not in {"127.0.0.1", "localhost", "::1"}:
        host = DEFAULT_HOST
    import os

    os.environ.setdefault("DOWFLOW_CENTRAL_MODE", "1")
    os.environ.setdefault(
        "DOWFLOW_STREMIO_PUBLIC_URL", f"{public_url(host, port)}/stremio"
    )
    public_base = public_url(host, port)
    if allowed_origins is None:
        allowed_origins = {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        }
    flask_app = flask_app or _default_flask_app()
    # The Flask application is mounted here as the unified DowFlow entry point.
    # Scoped editions keep their export guard for their own executable, but
    # this server must serve the menu, Video and Films pages that Liner embeds.
    try:
        flask_app.config["DOWFLOW_CENTRAL_MODE"] = True
    except AttributeError:
        pass
    extension_app = extension_app or _default_extension_app(port)
    registry = registry or ServiceRegistry()
    proxy = proxy or ProxyClient(
        timeout=PROXY_TIMEOUT_SECONDS,
        connect_timeout=PROXY_CONNECT_TIMEOUT_SECONDS,
    )
    # The Streaming Server answers player requests that can stay silent for
    # the whole read timeout while a torrent waits for peers.  It gets its
    # own connection pool so a stuck torrent never exhausts the pool used by
    # addons, Music and engines.
    streaming_proxy = ProxyClient(
        timeout=proxy.timeout,
        connect_timeout=proxy.connect_timeout,
        pool_timeout=proxy.pool_timeout,
        max_connections=STREAMING_PROXY_MAX_CONNECTIONS,
    )
    started_at = time.monotonic()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            manager = getattr(registry, "manager", None)
            if manager is not None:
                await asyncio.to_thread(manager.cleanup_orphans)
        except Exception as exc:
            LOGGER.warning("Orphan cleanup failed: %s", exc)
        try:
            yield
        finally:
            task = getattr(app.state, "source_start_task", None)
            if task is not None and not task.done():
                task.cancel()
            try:
                await registry.shutdown()
            except Exception as exc:
                LOGGER.warning("Service shutdown failed: %s", exc)
            try:
                # A Films page starts the Streaming Server and Comet through
                # film_service, outside the engine registry.  Close only the
                # children this process spawned; previous launches stay.
                from film_service import stop_owned_services

                await asyncio.to_thread(stop_owned_services)
            except Exception as exc:
                LOGGER.warning("Owned film service shutdown failed: %s", exc)
            await proxy.aclose()
            await streaming_proxy.aclose()

    server = FastAPI(
        title="DowFlow Local Server",
        version=LOCAL_SERVER_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    server.state.public_base = public_base
    server.state.registry = registry
    server.state.proxy = proxy
    server.state.started_at = started_at
    server.state.host = host
    server.state.port = port
    server.state.engines = targets
    server.state.streaming_upstream = streaming_upstream

    # ── central API ──────────────────────────────────────────────────────

    @server.post("/api/server/shutdown")
    async def shutdown() -> Response:
        """Ask this owned server to leave through its uvicorn lifespan."""
        callback = getattr(server.state, "request_shutdown", None)
        if not callable(callback):
            return JSONResponse(
                {"error": "arrêt non disponible pour ce serveur"},
                status_code=409,
            )
        asyncio.get_running_loop().call_later(0.1, callback)
        return JSONResponse({"ok": True, "shutting_down": True})

    @server.get("/api/server/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "DowFlow Local Server",
            "version": LOCAL_SERVER_VERSION,
            "public_url": public_base,
            "uptime": round(time.monotonic() - started_at, 1),
        }

    @server.get("/api/server/status")
    async def status() -> dict[str, Any]:
        registry_status = await registry.status()
        return {
            "status": "ok",
            "service": "DowFlow Local Server",
            "version": LOCAL_SERVER_VERSION,
            "public_url": public_base,
            "host": host,
            "port": port,
            "uptime": round(time.monotonic() - started_at, 1),
            "addon_manifest": f"{public_base}{ADDON_PREFIX}/manifest.json",
            "addon_manifest_alias": f"{public_base}/manifest.json",
            "stremio": f"{public_base}{STREMIO_PREFIX}/",
            "engines": {
                name: f"{public_base}{target.prefix}"
                for name, target in targets.items()
            },
            "streaming_server": f"{public_base}{STREAMING_TARGET.prefix}",
            "proxy": {
                "timeout_seconds": proxy.timeout,
                "connect_timeout_seconds": proxy.connect_timeout,
                "scope": (
                    "silence avant le premier octet et entre deux chunks ; "
                    "la durée totale d'un flux n'est pas limitée"
                ),
            },
            "services": registry_status.get("services", registry_status),
            "started_by_server": registry_status.get("started", []),
        }

    @server.get("/api/server/services")
    async def services() -> dict[str, Any]:
        registry_status = await registry.status()
        return {
            "services": registry_status.get("services", registry_status),
            "started_by_server": registry_status.get("started", []),
        }

    @server.post("/api/server/services/prune")
    async def prune(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        idle = payload.get("idle_minutes", 30) if isinstance(payload, dict) else 30
        try:
            return await registry.prune_idle(float(idle))
        except (TypeError, ValueError):
            return JSONResponse(
                {"error": "idle_minutes doit être un nombre"}, status_code=400
            )

    @server.post("/api/server/services/{name}/{action}")
    async def control(name: str, action: str) -> Response:
        if action not in UNSAFE_ACTIONS:
            return JSONResponse(
                {"error": f"action inconnue: {action}"}, status_code=400
            )
        try:
            result = await registry.control(name, action)
        except Exception as exc:
            return JSONResponse(
                {"error": str(exc), "service": name, "action": action},
                status_code=409,
            )
        return JSONResponse(
            {"ok": True, "service": name, "action": action, "result": result}
        )

    @server.get("/api/server/resources")
    async def resources() -> dict[str, Any]:
        return await registry.resources()

    # ── Stremio protocol aliases ─────────────────────────────────────────

    server.mount(ADDON_PREFIX, extension_app)

    async def ensure_streaming() -> None:
        try:
            await registry.control("streaming_server", "start")
        except Exception as exc:
            LOGGER.warning("Streaming Server start failed: %s", exc)

    def ensure_optional_sources() -> None:
        """Start the addon's enabled optional engines once, in the background.

        Comet is started with the film stack; the other enabled engines
        (Keyless by default) belong to the addon.  The Stremio page and the
        addon's own protocol routes both call this, so the engines start
        whether the page or a standard Stremio client asks first.
        """
        if getattr(server.state, "source_start_task", None) is not None:
            return
        task = asyncio.create_task(start_optional_sources(extension_app, registry))
        server.state.source_start_task = task
        # The addon awaits this task for a few seconds on its first stream
        # request, so that request does not answer before the engines exist.
        try:
            extension_app.state.source_start_task = task
        except Exception:
            pass

    async def ensure_stremio() -> None:
        """Only the Stremio page needs the addon's engines.

        The player dispatcher also takes an ``ensure`` callback and calls it on
        every segment request; starting the torrent engine there made playback
        wait on a stack it does not use.
        """
        await ensure_streaming()
        # The optional sources start in the background, before the film stack
        # is awaited, so a film opened at once already finds them booting.
        ensure_optional_sources()
        # The engines block for seconds: they must never delay the page.
        await asyncio.to_thread(_start_film_engines)

    # A Starlette mount does not match its bare prefix: "/stremio" falls
    # through to the Flask mount and answers 404, while the page hands the
    # player exactly that URL (the trailing slash is stripped before the query
    # string is appended).  Redirect it to the mount, keeping the player
    # parameters that decide which Streaming Server it talks to.
    @server.get(STREMIO_PREFIX)
    async def stremio_root(request: Request) -> Response:
        query = request.url.query
        target = f"{STREMIO_PREFIX}/" + (f"?{query}" if query else "")
        return RedirectResponse(
            target, status_code=307, headers={"Cache-Control": "no-store"}
        )

    server.mount(
        STREMIO_PREFIX,
        create_stremio_app(stremio_build_dir, ensure=ensure_stremio),
    )

    # ── engines ──────────────────────────────────────────────────────────

    # The route factories below need the request's registry, so the actual
    # ensure call lives in the endpoint body where app.state is available.
    def exact_endpoint(target):
        async def endpoint(request: Request):
            await request.app.state.registry.ensure_for_request(target.name, "")
            return await _forward_engine(request, target, "")

        return endpoint

    def path_endpoint(target):
        async def endpoint(request: Request, path: str):
            await request.app.state.registry.ensure_for_request(target.name, path)
            return await _forward_engine(request, target, path)

        return endpoint

    for target in (*targets.values(), STREAMING_TARGET):
        server.add_api_route(
            target.prefix,
            exact_endpoint(target),
            methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            name=f"engine-{target.name}",
        )
        server.add_api_route(
            target.prefix + "/{path:path}",
            path_endpoint(target),
            methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            name=f"engine-{target.name}-path",
        )

        def websocket_endpoint(target):
            async def endpoint(websocket: WebSocket, path: str):
                await registry.ensure_for_request(target.name, path)
                registry.touch(target.name)
                upstream = target.upstream.replace("http://", "ws://", 1)
                await proxy.forward_websocket(
                    websocket,
                    upstream,
                    strip_prefix=target.prefix,
                    service=target.name,
                )

            return endpoint

        server.add_api_websocket_route(
            target.prefix + "/{path:path}",
            websocket_endpoint(target),
            name=f"engine-{target.name}-ws",
        )

    # ── historical Flask application ────────────────────────────────────

    server.mount("/", WSGIMiddleware(flask_app))

    # Middleware is added from the inside out: the last one added is the
    # outermost, so the origin guard sees every request first.
    server.add_middleware(
        StreamingPathDispatcher,
        proxy=streaming_proxy,
        upstream=streaming_upstream,
        public_base=public_base,
        ensure=ensure_streaming,
    )
    server.add_middleware(AddonWarmupMiddleware, warm=ensure_optional_sources)
    server.add_middleware(AddonAliasMiddleware)
    server.add_middleware(
        DesktopSessionGuard,
        token=os.environ.get("DOWFLOW_DESKTOP_TOKEN", ""),
    )
    server.add_middleware(
        LocalOriginGuard,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )
    return server
