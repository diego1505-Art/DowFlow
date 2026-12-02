"""Loopback and CSRF protection for the local entry point.

The central server is reachable from the local machine only.  Every request is
checked against an explicit Host allow-list, and browser requests that change
state must come from one of the configured local origins.  No token or Debrid
secret is ever handled here: the guard only decides whether the request may
reach the mounted applications.
"""

from __future__ import annotations

import json
from typing import Iterable
from urllib.parse import urlsplit

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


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
        if origin and not self._origin_allowed(origin):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await _http_error(send, 403, "origine non autorisée")
            return

        if scope["type"] == "http":
            method = str(scope.get("method") or "GET").upper()
            fetch_site = _header(scope, b"sec-fetch-site").strip().lower()
            if method in UNSAFE_METHODS and fetch_site == "cross-site":
                await _http_error(send, 403, "requête cross-site refusée")
                return

        await self.app(scope, receive, send)
