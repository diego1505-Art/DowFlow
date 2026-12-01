"""Stremio-protocol HTTP surface of the keyless core.

Only the three routes DowFlow needs are served.  The server binds on loopback
(``Settings.validated`` refuses anything else) and starts no thread pool of its
own: ``ThreadingHTTPServer`` gives one short-lived thread per request.
"""

from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .config import Settings
from .service import KeylessCore

STREAM_PATH = re.compile(r"^/stream/(?P<type>[a-zA-Z]+)/(?P<id>.+?)(?:\.json)?/?$")


def manifest() -> dict[str, Any]:
    return {
        "id": "org.dowflow.keyless.local",
        "version": "1.0.0",
        "name": "DowFlow Keyless (local)",
        "description": (
            "Flux torrents keyless agrégés depuis les briques locales "
            "(Prowlarr, torrents-api, Bitmagnet). Aucune clé, aucun service hébergé."
        ),
        "resources": ["stream"],
        "types": ["movie", "series"],
        "idPrefixes": ["tt"],
        "catalogs": [],
        "behaviorHints": {"adult": False, "p2p": True},
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "DowFlowKeyless/1.0"
    core: KeylessCore
    quiet = False

    # ── plumbing ────────────────────────────────────────────────────────────

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.quiet:
            sys.stderr.write("[keyless] %s\n" % (fmt % args))

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        self._handle()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle(head=True)

    def _handle(self, *, head: bool = False) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}

        if path in {"/", "/health"}:
            if head:
                self.send_response(200)
                self.end_headers()
                return
            self._send_json(self.core.health())
            return

        if path in {"/manifest.json", "/manifest"}:
            if head:
                self.send_response(200)
                self.end_headers()
                return
            self._send_json(manifest())
            return

        match = STREAM_PATH.match(path)
        if match:
            if head:
                self.send_response(200)
                self.end_headers()
                return
            self._stream(unquote(match.group("type")), unquote(match.group("id")), query)
            return

        self._send_json({"error": "not found", "path": path}, status=404)

    def _stream(self, media_type: str, item_id: str, query: dict[str, str]) -> None:
        if media_type not in {"movie", "series"}:
            self._send_json({"streams": [], "error": "type non supporté"}, status=400)
            return
        try:
            result = self.core.search(
                media_type,
                item_id,
                pool=query.get("pool", "all"),
                limit=query.get("limit"),
                title=query.get("title", ""),
                year=query.get("year", ""),
                season=query.get("season"),
                episode=query.get("episode"),
            )
        except Exception as exc:  # the addon must answer, never crash the server
            self._send_json({"streams": [], "error": str(exc)}, status=500)
            return
        # Stremio accepts extra keys; DowFlow's extension reads ``meta`` too.
        self._send_json({"streams": result["streams"], "meta": result["meta"]})


def make_server(core: KeylessCore, settings: Settings) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"core": core})
    server = ThreadingHTTPServer((settings.host, settings.port), handler)
    server.daemon_threads = True
    return server
