"""Loopback and CSRF protection for the local entry point.

The central server is reachable from the local machine only.  Every request is
checked against an explicit Host allow-list, and browser requests that change
state must come from one of the configured local origins.  No token or Debrid
secret is ever handled here: the guard only decides whether the request may
reach the mounted applications.
"""

from __future__ import annotations

import hmac
import json
import os
from typing import Iterable
from urllib.parse import urlsplit

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DESKTOP_TOKEN_HEADER = b"x-dowflow-desktop"
HEALTH_PATH = "/api/server/health"
ADDON_PATH_PREFIX = "/addon"
# Read-only Stremio protocol routes.  A Stremio desktop or web client calls
# them from its own origin (the app itself or https://web.stremio.com), so
# they accept any origin, exactly like the standalone addon did.  Everything
# else keeps the origin check.
STREMIO_PROTOCOL_PATHS = (
    "/manifest.json",
    "/catalog/",
    "/meta/",
    "/stream/",
    "/local/",
    "/proxy/http/",
    "/proxy/segment/",
    "/proxy/hls/",
    "/icon.png",
)


def is_stremio_protocol_read(path: str, method: str) -> bool:
    """True for a read-only Stremio addon request, with or without /addon."""
    if (method or "").upper() not in SAFE_METHODS:
        return False
    normalized = path or ""
    if normalized == ADDON_PATH_PREFIX or normalized.startswith(
        ADDON_PATH_PREFIX + "/"
    ):
        normalized = normalized[len(ADDON_PATH_PREFIX):]
    for prefix in STREMIO_PROTOCOL_PATHS:
        if normalized == prefix.rstrip("/") or normalized.startswith(prefix):
            return True
    return False


def is_desktop_protected(path: str) -> bool:
    """Lifecycle endpoints must not be callable from a random local page."""
    if path == HEALTH_PATH:
        return False
    return path == "/api/server" or path.startswith("/api/server/")


def desktop_token_from_environment() -> str:
    return os.environ.get("DOWFLOW_DESKTOP_TOKEN", "").strip()


class DesktopSessionGuard:
    """Require the per-launch Electron secret on sensitive lifecycle routes.

    The health probe stays open so Electron can wait for a server it has not
    authenticated yet.  A server started without a token keeps the historical
    standalone behaviour, which is useful for development and the web UI.
    """

    def __init__(self, app, token: str | None = None) -> None:
        self.app = app
        self.token = (token if token is not None else desktop_token_from_environment()).strip()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not self.token:
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not is_desktop_protected(path):
            await self.app(scope, receive, send)
            return
        supplied = _header(scope, DESKTOP_TOKEN_HEADER).strip()
        if not hmac.compare_digest(self.token, supplied):
            await _http_error(send, 403, "jeton desktop requis")
            return
        await self.app(scope, receive, send)


def _hostname(value: str) -> str:
    try:
        return (urlsplit("//" + value).hostname or "").strip().lower()
    except ValueError:
        return ""


def _header(scope: dict, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


async def _http_error(send, status: int, detail: str) -> None:
    body = json.dumps({"error": detail}, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class LocalOriginGuard:
    """Reject non-loopback hosts, foreign browser origins and cross-site writes."""

    def __init__(
        self,
        app,
        *,
        allowed_hosts: Iterable[str] | None = None,
        allowed_origins: Iterable[str] | None = None,
    ) -> None:
        self.app = app
        self.allowed_hosts = {
            host.strip().lower()
            for host in (allowed_hosts or LOOPBACK_HOSTS)
            if host and host.strip()
        }
        self.allowed_origins = {
            origin.rstrip("/")
            for origin in (allowed_origins or ())
            if origin and origin.strip()
        }

    def _origin_allowed(self, origin: str) -> bool:
        if not origin:
            return True
        if origin == "null":
            return False
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return False
        if parsed.scheme not in {"http", "https"}:
            return False
        if parsed.hostname is None:
            return False
        hostname = parsed.hostname.strip().lower()
        if hostname not in self.allowed_hosts:
            return False
        return origin.rstrip("/") in self.allowed_origins or not self.allowed_origins

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        host = _hostname(_header(scope, b"host"))
        if host not in self.allowed_hosts:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await _http_error(send, 403, "hôte non autorisé")
            return

        origin = _header(scope, b"origin").strip()
        method = str(scope.get("method") or "GET").upper()
        if origin and not self._origin_allowed(origin):
            allowed_read = scope["type"] == "http" and is_stremio_protocol_read(
                str(scope.get("path") or ""), method
            )
            if not allowed_read:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await _http_error(send, 403, "origine non autorisée")
                return

        if scope["type"] == "http":
            fetch_site = _header(scope, b"sec-fetch-site").strip().lower()
            if method in UNSAFE_METHODS and fetch_site == "cross-site":
                await _http_error(send, 403, "requête cross-site refusée")
                return

        await self.app(scope, receive, send)
