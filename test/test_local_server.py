"""Tests for the DowFlow Local Server entry point."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
import pytest
from fastapi.testclient import TestClient
from flask import Flask, Response, send_file, session

from dowflow_extension.settings import Settings
from dowflow_local_server.app import _streaming_path, create_local_server
from dowflow_local_server.config import (
    ENGINES,
    PROXY_CONNECT_TIMEOUT_SECONDS,
    PROXY_TIMEOUT_SECONDS,
)
from dowflow_local_server.proxy import ProxyClient, ProxyStreamingResponse
from dowflow_local_server.services import ServiceRegistry


class FakeRegistry:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.started: set[str] = set()

    async def status(self) -> dict:
        return {"services": {"local_server": {"running": True}}}

    async def control(self, name: str, action: str) -> dict:
        self.calls.append((name, action))
        if action == "start":
            self.started.add(name)
        return {"ok": True, "service": name, "action": action}

    async def ensure_for_request(self, name: str, path: str = "") -> None:
        return None

    def touch(self, name: str) -> None:
        return None

    async def prune_idle(self, idle_minutes: float = 30.0) -> dict:
        return {"stopped": []}

    async def shutdown(self) -> None:
        return None

    async def resources(self) -> dict:
        return {"available": False}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: D102 - test server
        return

    def _send(self, status: int, body: bytes, content_type: str, headers=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        port = self.server.server_port
        if self.path.startswith("/manifest.json"):
            body = json.dumps(
                {"id": "comet", "url": f"http://127.0.0.1:{port}/stream/x"}
            ).encode()
            self._send(200, body, "application/json")
        elif self.path.startswith("/range"):
            self._send(
                206,
                b"2345",
                "video/mp4",
                {
                    "Content-Range": "bytes 2-5/10",
                    "Accept-Ranges": "bytes",
                },
            )
        elif self.path.startswith("/playlist.m3u8"):
            body = (
                b"#EXTM3U\n#EXTINF:1,\n/hlsv2/seg.ts\n"
                + f"http://127.0.0.1:{port}/x.ts\n".encode()
            )
            self._send(200, body, "application/vnd.apple.mpegurl")
        elif self.path.startswith("/hlsv2/master.m3u8"):
            body = (
                b"#EXTM3U\n#EXTINF:1,\n"
                + f"http://127.0.0.1:{port}/hlsv2/seg.ts\n".encode()
            )
            self._send(200, body, "application/vnd.apple.mpegurl")
        elif self.path.startswith("/settings"):
            body = json.dumps(
                {"url": f"http://127.0.0.1:{port}/hlsv2/x"}
            ).encode()
            self._send(200, body, "application/json")
        elif self.path.startswith("/health"):
            self._send(200, b'{"status":"ok"}', "application/json")
        elif self.path.startswith("/fail"):
            self._send(500, b'{"error":"upstream failed"}', "application/json")
        elif self.path.startswith("/drop"):
            self.close_connection = True
            self.connection.close()
        elif self.path.startswith("/cut-body"):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"x")
            self.wfile.flush()
            self.close_connection = True
            self.connection.close()
        elif self.path.startswith("/slow-playlist"):
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.end_headers()
            self.wfile.flush()
            time.sleep(0.6)
            self.wfile.write(b"#EXTM3U\n#EXTINF:1,\nsegment.ts\n")
        elif self.path.startswith("/slow"):
            time.sleep(0.6)
            self._send(200, b"slow response", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")


@pytest.fixture()
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def central():
    return create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
    )


@pytest.fixture(scope="module", autouse=True)
def _restore_flask_central_mode():
    """The central server marks the shared Flask app; do not leak that state."""
    yield
    import app as app_module

    app_module.app.config.pop("DOWFLOW_CENTRAL_MODE", None)


def _client(server):
    return TestClient(server)


def test_flask_routes_keep_working(central) -> None:
    with _client(central) as client:
        status = client.get("/api/status")
        assert status.status_code == 200
        assert status.json()["service"] == "DowFlow"
        menu = client.get("/")
        assert menu.status_code == 200
        assert 'data-menu-id="music"' in menu.text
        assert "data-open-music" in menu.text
        csp = menu.headers["Content-Security-Policy"]
        assert "frame-ancestors" in csp
        assert "file:" in csp
        assert "http://127.0.0.1:*" in csp
        assert "http://localhost:*" in csp
        assert client.get("/video").status_code == 200


def test_the_central_menu_starts_the_liner_app(central) -> None:
    """The Music card reaches the real Flask endpoint through the central server."""
    import app as app_module

    with patch("launcher.launch_music", return_value=0) as launch:
        with _client(central) as client:
            response = client.post("/api/music/open")

    assert response.status_code == 200
    assert response.json()["success"] is True
    launch.assert_called_once_with(app_module.SOURCE_DIR, attach_to_menu=True)


def test_addon_manifest_and_pages_are_available(central) -> None:
    with _client(central) as client:
        manifest = client.get("/manifest.json")
        assert manifest.status_code == 200
        payload = manifest.json()
        assert payload["id"] == "org.dowflow.extension"
        assert payload["logo"] == "http://127.0.0.1:8765/addon/icon.png"
        assert client.get("/addon/manifest.json").json()["id"] == payload["id"]
        assert client.get("/configure").status_code == 200
        assert client.get("/sources").status_code == 200
        # These two pages call the addon API at the central root, not under
        # /addon: both prefixes must stay aliased on 8765.
        assert client.get("/api/indexers").status_code == 200
        assert client.get("/api/player/status").status_code == 200
        assert client.get("/health").status_code == 200


def test_central_health_and_status(central) -> None:
    with _client(central) as client:
        health = client.get("/api/server/health")
        assert health.status_code == 200
        assert health.json()["public_url"] == "http://127.0.0.1:8765"
        status = client.get("/api/server/status")
        assert status.status_code == 200
        payload = status.json()
        assert payload["addon_manifest"] == "http://127.0.0.1:8765/addon/manifest.json"
        assert payload["stremio"] == "http://127.0.0.1:8765/stremio/"
        assert set(payload["engines"]) == {"comet", "wastream", "loostream", "keyless", "mediafusion"}
        # 11470 has no timeout of its own: 8765 is the enforced, visible bound.
        assert payload["proxy"]["timeout_seconds"] == PROXY_TIMEOUT_SECONDS
        assert (
            payload["proxy"]["connect_timeout_seconds"]
            == PROXY_CONNECT_TIMEOUT_SECONDS
        )
        assert client.get("/api/server/services").status_code == 200


def test_csrf_and_non_loopback_host_are_rejected(central) -> None:
    with _client(central) as client:
        foreign = client.post(
            "/api/server/services/comet/start",
            headers={"origin": "http://evil.example"},
        )
        assert foreign.status_code == 403
        cross_site = client.post(
            "/api/server/services/comet/start",
            headers={"sec-fetch-site": "cross-site"},
        )
        assert cross_site.status_code == 403
        good = client.post(
            "/api/server/services/comet/start",
            headers={"origin": "http://testserver"},
        )
        assert good.status_code == 200
        bad_host = client.get("/api/status", headers={"host": "192.168.1.20:8765"})
        assert bad_host.status_code == 403


def test_stremio_clients_can_read_the_addon_from_their_origin(central) -> None:
    """Stremio desktop/web call the local addon from their own origin."""
    with _client(central) as client:
        for origin in ("https://web.stremio.com", "null"):
            manifest = client.get(
                "/addon/manifest.json", headers={"origin": origin}
            )
            assert manifest.status_code == 200
            assert manifest.json()["id"] == "org.dowflow.extension"
            assert manifest.headers["access-control-allow-origin"] == "*"
            assert (
                client.get("/manifest.json", headers={"origin": origin}).status_code
                == 200
            )
            stream = client.get(
                "/addon/stream/movie/tt1254207.json",
                headers={"origin": origin},
            )
            assert stream.status_code == 200
            assert stream.json() == {"streams": []}
        # Everything else keeps its origin check.
        flask_page = client.get(
            "/api/status", headers={"origin": "https://web.stremio.com"}
        )
        assert flask_page.status_code == 403
        refused_write = client.post(
            "/addon/api/addon/install",
            headers={"origin": "https://web.stremio.com"},
        )
        assert refused_write.status_code == 403


def test_proxy_rewrites_private_urls_and_keeps_range(upstream) -> None:
    target = replace(
        ENGINES["comet"],
        upstream=f"http://127.0.0.1:{upstream.server_port}",
        port=upstream.server_port,
    )
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        engines={"comet": target},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
    )
    with _client(server) as client:
        manifest = client.get("/engines/comet/manifest.json")
        assert manifest.status_code == 200
        assert manifest.json()["url"] == "http://127.0.0.1:8765/engines/comet/stream/x"

        ranged = client.get(
            "/engines/comet/range",
            headers={"range": "bytes=2-5"},
        )
        assert ranged.status_code == 206
        assert ranged.content == b"2345"
        assert ranged.headers["content-range"] == "bytes 2-5/10"
        assert ranged.headers["accept-ranges"] == "bytes"

        playlist = client.get("/engines/comet/playlist.m3u8")
        assert playlist.status_code == 200
        assert "http://127.0.0.1:8765/engines/comet/x.ts" in playlist.text
        assert "/engines/comet/hlsv2/seg.ts" in playlist.text


def test_streaming_root_paths_are_proxied_without_shadowing_flask(upstream) -> None:
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
    )
    with _client(server) as client:
        playlist = client.get("/hlsv2/master.m3u8")
        assert playlist.status_code == 200
        assert "http://127.0.0.1:8765/hlsv2/seg.ts" in playlist.text
        settings = client.get("/streaming-server/settings")
        assert settings.status_code == 200
        assert settings.json()["url"] == "http://127.0.0.1:8765/hlsv2/x"
        assert client.get("/api/status").json()["service"] == "DowFlow"


def test_settings_page_is_served_to_the_window_and_kept_for_stremio(upstream) -> None:
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
    )
    with _client(server) as client:
        # The menu Settings link is a page navigation: it must open DowFlow's
        # own settings page, not the Streaming Server's raw JSON.
        page = client.get(
            "/settings",
            headers={"accept": "text/html,application/xhtml+xml"},
        )
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "changeDownloadFolder" in page.text

        # The Stremio app fetches /settings on its own origin for the server
        # options; that request keeps reaching the Streaming Server.
        api = client.get("/settings")
        assert api.status_code == 200
        assert api.json()["url"].endswith("/hlsv2/x")


def test_stremio_bundle_is_mounted(tmp_path, monkeypatch) -> None:
    # A fresh checkout has no built bundle: serve a minimal one so the test
    # checks the mount itself instead of the developer's local build.
    # The page asks the film stack to start: keep the test off the network
    # (the stack downloads the Streaming Server when it is missing).
    import film_service

    monkeypatch.setattr(film_service, "ensure_stack", lambda: [])
    (tmp_path / "index.html").write_text("<title>Stremio</title>", encoding="utf-8")
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        stremio_build_dir=tmp_path,
    )
    with _client(server) as client:
        index = client.get("/stremio/")
        assert index.status_code == 200
        assert "Stremio" in index.text
        assert "streaming_server_urls" in index.text
        assert "/streaming-server" in index.text
        # A stale profile pointing the DowFlow addon at the dead 8090 port is
        # repaired before the bundle starts.
        assert "org.dowflow.extension" in index.text
        assert "/addon/manifest.json" in index.text
        spa = client.get("/stremio/board/discover")
        assert spa.status_code == 200
        assert "Stremio" in spa.text
        assert "streaming_server_urls" in spa.text


def test_streaming_proxy_preserves_an_upstream_500(upstream) -> None:
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
    )
    with _client(server) as client:
        response = client.get("/streaming-server/fail")

    assert response.status_code == 500
    assert response.json() == {"error": "upstream failed"}


def test_streaming_proxy_reports_a_bounded_upstream_timeout(upstream) -> None:
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
        proxy=ProxyClient(timeout=0.15),
    )
    with _client(server) as client:
        response = client.get("/streaming-server/slow")

    assert response.status_code == 504
    payload = response.json()
    assert payload["reason"] == "timeout"
    assert payload["service"] == "streaming_server"
    assert "ReadTimeout" in payload["detail"]
    assert "0.15" in payload["detail"]


def test_streaming_proxy_times_out_while_reading_a_playlist(upstream) -> None:
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
        proxy=ProxyClient(timeout=0.15),
    )
    with _client(server) as client:
        response = client.get("/streaming-server/slow-playlist")

    assert response.status_code == 504
    assert response.json()["reason"] == "timeout"
    assert "lecture" in response.json()["detail"]


def test_streaming_proxy_keeps_upstream_failures_as_502(upstream) -> None:
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
        proxy=ProxyClient(timeout=0.5),
    )
    with _client(server) as client:
        response = client.get("/streaming-server/drop")

    assert response.status_code == 502
    assert response.json()["reason"] == "upstream"
    assert response.json()["service"] == "streaming_server"


def test_streaming_proxy_ends_cleanly_when_the_server_cuts_the_body(upstream) -> None:
    # The Streaming Server used to be killed mid-segment, and the truncated
    # upstream body printed a full ASGI traceback in the console.
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
        proxy=ProxyClient(timeout=0.5),
    )
    with _client(server) as client:
        response = client.get("/streaming-server/cut-body")

    assert response.status_code == 200
    assert response.content == b"x"


def test_httpx_request_lines_stay_out_of_the_console() -> None:
    import logging

    import logger as dowflow_logger

    dowflow_logger.get_logger("test")
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


def test_proxy_timeout_values_are_bounded_and_coherent() -> None:
    # The player gives up on an HLS manifest after 90 s; a shorter proxy bound
    # would fail a cold torrent first and surface as "Video is not supported".
    assert 90.0 <= PROXY_TIMEOUT_SECONDS <= 120.0
    assert 0.5 <= PROXY_CONNECT_TIMEOUT_SECONDS < PROXY_TIMEOUT_SECONDS


def test_film_proxy_uses_the_same_bounded_timeout(monkeypatch) -> None:
    import film_web_server

    monkeypatch.setenv("DOWFLOW_PROXY_TIMEOUT", "42")
    assert film_web_server._upstream_timeout() == 42.0
    monkeypatch.setenv("DOWFLOW_PROXY_TIMEOUT", "not-a-number")
    assert film_web_server._upstream_timeout() == 120.0


def test_streaming_path_classification() -> None:
    assert _streaming_path("/hlsv2/master.m3u8")
    assert _streaming_path("/streaming-server/settings")
    assert _streaming_path("/proxy/subtitles.vtt")
    assert _streaming_path("/" + "a" * 40 + "/0")
    # The Stremio app resolves these against its own origin: they belong to
    # the Streaming Server, and 404ing them broke Casting and the panels.
    assert _streaming_path("/settings")
    assert _streaming_path("/casting")
    assert _streaming_path("/network-info")
    assert _streaming_path("/device-info")
    # The player asks for the torrent hash and the embedded subtitle signature
    # on the origin root as well.
    assert _streaming_path("/opensubHash")
    assert _streaming_path("/subtitleSignature")
    assert not _streaming_path("/proxy/http/token")
    assert not _streaming_path("/proxy/segment/token")
    assert not _streaming_path("/proxy/hls/token")
    assert not _streaming_path("/api/status")
    assert not _streaming_path("/settings-page")


def test_desktop_token_protects_lifecycle_but_not_health(monkeypatch) -> None:
    monkeypatch.setenv("DOWFLOW_DESKTOP_TOKEN", "desktop-secret")
    server = create_local_server(
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
    )
    with _client(server) as client:
        assert client.get("/api/server/health").status_code == 200
        assert client.get("/api/server/status").status_code == 403
        assert client.get("/api/server/services").status_code == 403
        allowed = {"X-DowFlow-Desktop": "desktop-secret"}
        assert client.get("/api/server/status", headers=allowed).status_code == 200
        assert client.get("/api/server/services", headers=allowed).status_code == 200
        wrong = {"X-DowFlow-Desktop": "wrong"}
        assert client.get("/api/server/status", headers=wrong).status_code == 403
        # Without a uvicorn server object the route refuses instead of lying.
        assert client.post("/api/server/shutdown", headers=allowed).status_code == 409


def test_extension_base_path_generates_central_urls() -> None:
    settings = Settings(port=8765, base_path="/addon/")
    assert settings.origin == "http://127.0.0.1:8765"
    assert settings.base_url == "http://127.0.0.1:8765/addon"
    assert settings.manifest_url == "http://127.0.0.1:8765/addon/manifest.json"


def test_websocket_is_proxied(upstream) -> None:
    import websockets

    holder: dict = {}
    ready = threading.Event()

    def run() -> None:
        async def handler(websocket) -> None:
            async for message in websocket:
                await websocket.send(f"echo:{message}")

        async def main() -> None:
            holder["loop"] = asyncio.get_running_loop()
            holder["stop"] = asyncio.Event()
            async with websockets.serve(handler, "127.0.0.1", 0) as server:
                holder["port"] = server.sockets[0].getsockname()[1]
                ready.set()
                await holder["stop"].wait()

        asyncio.run(main())

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(timeout=5)
    try:
        target = replace(
            ENGINES["comet"],
            upstream=f"http://127.0.0.1:{holder['port']}",
            port=holder["port"],
        )
        server = create_local_server(
            registry=FakeRegistry(),
            allowed_hosts={"testserver"},
            allowed_origins={"http://testserver"},
            engines={"comet": target},
        )
        with _client(server) as client:
            with client.websocket_connect("/engines/comet/ws") as websocket:
                websocket.send_text("hello")
                assert websocket.receive_text() == "echo:hello"
    finally:
        loop = holder.get("loop")
        if loop is not None:
            loop.call_soon_threadsafe(holder["stop"].set)
        thread.join(timeout=5)


def test_service_registry_uses_manager_for_engines() -> None:
    class Manager:
        def __init__(self) -> None:
            self.calls: list[tuple[str, list[str]]] = []

        def specs(self) -> dict:
            return {"comet": object(), "wastream": object()}

        def start(self, names):
            self.calls.append(("start", list(names)))
            return {"started": list(names), "skipped": [], "errors": []}

        def stop(self, names):
            self.calls.append(("stop", list(names)))
            return {"stopped": list(names), "skipped": [], "errors": []}

    manager = Manager()
    registry = ServiceRegistry(manager=manager)
    result = asyncio.run(registry.control("comet", "start"))
    assert result["started"] == ["comet"]
    assert manager.calls == [("start", ["comet"])]
    assert "comet" in registry.started


def test_wsgi_bridge_uses_a2wsgi() -> None:
    from a2wsgi import WSGIMiddleware as A2WSGIMiddleware

    import dowflow_local_server.app as local_app

    assert local_app.WSGIMiddleware is A2WSGIMiddleware


def test_flask_bridge_preserves_streaming_range_and_session(tmp_path) -> None:
    flask_app = Flask(__name__)
    flask_app.secret_key = "dowflow-test"

    @flask_app.get("/bridge/stream")
    def bridge_stream():
        return Response((chunk for chunk in (b"a", b"b")), mimetype="text/plain")

    @flask_app.get("/bridge/file")
    def bridge_file():
        path = tmp_path / "payload.bin"
        path.write_bytes(b"0123456789")
        return send_file(path, mimetype="application/octet-stream")

    @flask_app.get("/bridge/login")
    def bridge_login():
        session["bridge"] = "ok"
        return "logged-in"

    @flask_app.get("/bridge/session")
    def bridge_session():
        return session.get("bridge", "missing")

    server = create_local_server(
        flask_app=flask_app,
        registry=FakeRegistry(),
        allowed_hosts={"testserver"},
        allowed_origins={"http://testserver"},
    )
    with _client(server) as client:
        assert client.get("/bridge/stream").text == "ab"
        response = client.get("/bridge/file", headers={"Range": "bytes=0-4"})
        assert response.status_code == 206
        assert response.content == b"01234"
        assert client.get("/bridge/login").text == "logged-in"
        assert client.get("/bridge/session").text == "ok"


def test_import_does_not_use_deprecated_starlette_wsgi() -> None:
    project_root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [
            sys.executable,
            "-W",
            "error:starlette.middleware.wsgi is deprecated",
            "-c",
            "import dowflow_local_server.app",
        ],
        check=False,
        cwd=project_root,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr


def _streaming_request(method: str = "GET", path: str = "/streaming-server/hlsv2/id/master.m3u8"):
    from starlette.requests import Request

    messages: asyncio.Queue = asyncio.Queue()

    async def receive():
        return await messages.get()

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8765),
    }
    return Request(scope, receive), messages


def test_proxy_frees_a_silent_upstream_when_the_browser_disconnects() -> None:
    """An aborted player request must give its pool slot back at once.

    The Streaming Server stays silent while a cold torrent waits for peers.
    When the player aborts (seek, retry, Back), keeping the pooled connection
    for the full read timeout is how the proxy pool fills up and every other
    proxied call fails with PoolTimeout.
    """

    async def scenario() -> tuple[int, float, str]:
        held: list[asyncio.StreamWriter] = []
        release = asyncio.Event()

        async def silent(reader, writer):
            held.append(writer)
            await release.wait()

        async def alive(reader, writer):
            await reader.read(2048)
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")
            await writer.drain()
            writer.close()

        silent_server = await asyncio.start_server(silent, "127.0.0.1", 0)
        alive_server = await asyncio.start_server(alive, "127.0.0.1", 0)
        try:
            proxy = ProxyClient(timeout=5.0, pool_timeout=1.0, max_connections=1)
            request, messages = _streaming_request()
            messages.put_nowait(
                {"type": "http.request", "body": b"", "more_body": False}
            )
            asyncio.get_running_loop().call_later(
                0.15, messages.put_nowait, {"type": "http.disconnect"}
            )
            port = silent_server.sockets[0].getsockname()[1]
            started = time.monotonic()
            response = await proxy.forward(
                request,
                f"http://127.0.0.1:{port}",
                public_base="http://127.0.0.1:8765",
                service="streaming_server",
            )
            elapsed = time.monotonic() - started
            alive_port = alive_server.sockets[0].getsockname()[1]
            client = await proxy.client()
            second = await client.get(f"http://127.0.0.1:{alive_port}/ok")
            await proxy.aclose()
            return response.status_code, elapsed, second.text
        finally:
            release.set()
            for writer in held:
                writer.close()
            silent_server.close()
            alive_server.close()
            await silent_server.wait_closed()
            await alive_server.wait_closed()

    status, elapsed, text = asyncio.run(asyncio.wait_for(scenario(), 10.0))
    assert status == 499
    assert elapsed < 2.0
    assert text == "ok"


def test_proxy_pool_wait_is_bounded_when_the_streaming_pool_is_busy() -> None:
    """A full pool answers 504 after the pool timeout, not after two minutes."""

    async def scenario() -> tuple[int, float, dict]:
        release = asyncio.Event()

        async def silent(reader, writer):
            await release.wait()
            writer.close()

        silent_server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = silent_server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        proxy = ProxyClient(timeout=5.0, pool_timeout=0.25, max_connections=2)
        pending = []
        for index in range(2):
            request, _messages = _streaming_request(path=f"/streaming-server/slow/{index}")
            pending.append(
                asyncio.create_task(
                    proxy.forward(
                        request,
                        base,
                        public_base="http://127.0.0.1:8765",
                        service="streaming_server",
                    )
                )
            )
        await asyncio.sleep(0.1)
        request, _messages = _streaming_request(path="/streaming-server/slow/next")
        started = time.monotonic()
        try:
            response = await proxy.forward(
                request,
                base,
                public_base="http://127.0.0.1:8765",
                service="streaming_server",
            )
            elapsed = time.monotonic() - started
            payload = json.loads(response.body)
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await proxy.aclose()
            release.set()
            silent_server.close()
            await silent_server.wait_closed()
        return response.status_code, elapsed, payload

    status, elapsed, payload = asyncio.run(asyncio.wait_for(scenario(), 10.0))
    assert status == 504
    assert payload["reason"] == "timeout"
    assert payload["service"] == "streaming_server"
    assert "PoolTimeout" in payload["detail"]
    assert elapsed < 1.5


def test_proxy_stops_a_stream_when_the_browser_disconnects() -> None:
    """Once headers are sent, leaving the stream must still free its slot.

    Uvicorn does not cancel the request task when the browser closes its
    socket: it only drops the following sends.  The proxy must watch
    http.disconnect itself, otherwise every seek, aborted segment or Back
    keeps a pool connection until the upstream ends or the read timeout
    fires, and the streaming pool fills up with PoolTimeout for everyone.
    """

    async def scenario() -> tuple[float, str, list[dict]]:
        release = asyncio.Event()
        held: list[asyncio.StreamWriter] = []

        async def upstream(reader, writer):
            request = await reader.read(4096)
            if b"GET /ok" in request:
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")
                await writer.drain()
                writer.close()
                return
            held.append(writer)
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: video/mp4\r\ncontent-length: 1000\r\n\r\n"
                + b"x" * 10
            )
            await writer.drain()
            await release.wait()
            writer.close()

        server = await asyncio.start_server(upstream, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        proxy = ProxyClient(timeout=10.0, pool_timeout=0.6, max_connections=2)
        try:
            client = await proxy.client()
            # Occupy one of the two pool slots for the whole scenario.
            blocker = await client.send(
                client.build_request("GET", base + "/hold"), stream=True
            )

            request, messages = _streaming_request(path="/streaming-server/hash/0")
            messages.put_nowait(
                {"type": "http.request", "body": b"", "more_body": False}
            )
            forwarded = await proxy.forward(
                request,
                base,
                public_base="http://127.0.0.1:8765",
                service="streaming_server",
            )
            assert isinstance(forwarded, ProxyStreamingResponse)

            async def receive():
                await asyncio.sleep(0.15)
                return {"type": "http.disconnect"}

            sent: list[dict] = []

            async def send(message):
                sent.append(message)

            scope = {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/streaming-server/hash/0",
                "raw_path": b"/streaming-server/hash/0",
                "query_string": b"",
                "headers": [],
                "client": ("127.0.0.1", 50001),
                "server": ("127.0.0.1", 8765),
                "asgi": {"version": "3.0", "spec_version": "2.4"},
            }
            started = time.monotonic()
            await asyncio.wait_for(forwarded(scope, receive, send), timeout=3.0)
            elapsed = time.monotonic() - started

            assert sent[0]["type"] == "http.response.start"
            assert any(message.get("body") for message in sent)
            # Two slots: the blocker and the stream the browser just left.  A
            # held stream makes this call fail with PoolTimeout after 0.6 s.
            second = await client.get(base + "/ok")
            await blocker.aclose()
        finally:
            release.set()
            for writer in held:
                writer.close()
            await proxy.aclose()
            server.close()
            await server.wait_closed()
        return elapsed, second.text, sent

    elapsed, text, sent = asyncio.run(asyncio.wait_for(scenario(), 10.0))
    assert text == "ok"
    assert elapsed < 2.0
    assert sent[0]["type"] == "http.response.start"


def test_proxy_frees_a_pending_magnet_create_when_the_browser_disconnects() -> None:
    """A POST /<hash>/create waiting for torrent metadata is cancellable too.

    The browser sends a small JSON body; the upstream waits for the torrent
    metadata.  When the player moves to another stream, that pending call
    must give its pool slot back at once.
    """

    async def scenario() -> tuple[int, float, str, bytes, bytes]:
        release = asyncio.Event()
        received = asyncio.Event()
        seen: dict = {}
        held: list[asyncio.StreamWriter] = []

        async def upstream(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            if head.startswith(b"GET /ok"):
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")
                await writer.drain()
                writer.close()
                return
            if head.startswith(b"GET /hold"):
                held.append(writer)
                writer.write(
                    b"HTTP/1.1 200 OK\r\ncontent-type: video/mp4\r\ncontent-length: 1000\r\n\r\n"
                    + b"x" * 10
                )
                await writer.drain()
                await release.wait()
                writer.close()
                return
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            body = await reader.readexactly(length) if length else b""
            if head.startswith(b"POST "):
                seen["request"] = head.split(b"\r\n", 1)[0]
                seen["body"] = body
                received.set()
            held.append(writer)
            await release.wait()
            writer.close()

        server = await asyncio.start_server(upstream, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        hash_ = b"a" * 40
        body = b'{"torrent":{"infoHash":"' + hash_ + b'"},"guessFileIdx":{}}'
        proxy = ProxyClient(timeout=10.0, pool_timeout=0.6, max_connections=2)
        disconnect_task: asyncio.Task | None = None
        try:
            client = await proxy.client()
            blocker = await client.send(
                client.build_request("GET", base + "/hold"), stream=True
            )

            request, messages = _streaming_request(
                method="POST", path="/streaming-server/" + hash_.decode() + "/create"
            )
            messages.put_nowait(
                {"type": "http.request", "body": body, "more_body": False}
            )

            async def disconnect():
                # The browser leaves only once the upstream holds the call.
                await asyncio.wait_for(received.wait(), timeout=3.0)
                messages.put_nowait({"type": "http.disconnect"})

            disconnect_task = asyncio.create_task(disconnect())
            started = time.monotonic()
            response = await asyncio.wait_for(
                proxy.forward(
                    request,
                    base,
                    strip_prefix="/streaming-server",
                    public_base="http://127.0.0.1:8765",
                    service="streaming_server",
                ),
                timeout=3.0,
            )
            elapsed = time.monotonic() - started
            second = await client.get(base + "/ok")
            await blocker.aclose()
        finally:
            if disconnect_task is not None and not disconnect_task.done():
                disconnect_task.cancel()
            release.set()
            for writer in held:
                writer.close()
            await proxy.aclose()
            server.close()
            await server.wait_closed()
        return response.status_code, elapsed, second.text, seen.get("request", b""), seen.get("body", b"")

    status, elapsed, text, request_line, forwarded_body = asyncio.run(
        asyncio.wait_for(scenario(), 10.0)
    )
    assert status == 499
    assert elapsed < 2.0
    assert text == "ok"
    assert request_line == b"POST /" + b"a" * 40 + b"/create HTTP/1.1"
    assert forwarded_body == b'{"torrent":{"infoHash":"' + b"a" * 40 + b'"},"guessFileIdx":{}}'


def test_client_disconnect_warning_from_asyncio_is_quieted() -> None:
    import logging

    from dowflow_local_server.__main__ import (
        _ClientDisconnectFilter,
        quiet_client_disconnects,
    )

    loop = asyncio.new_event_loop()
    asyncio_logger = logging.getLogger("asyncio")
    try:
        quiet_client_disconnects(loop)
        quiet_client_disconnects(loop)
        filters = [
            item
            for item in asyncio_logger.filters
            if isinstance(item, _ClientDisconnectFilter)
        ]
        assert len(filters) == 1
        dropped = asyncio_logger.makeRecord(
            "asyncio",
            logging.WARNING,
            __file__,
            1,
            "socket.send() raised exception.",
            (),
            None,
        )
        kept = asyncio_logger.makeRecord(
            "asyncio",
            logging.WARNING,
            __file__,
            1,
            "another warning",
            (),
            None,
        )
        assert filters[0].filter(dropped) is False
        assert filters[0].filter(kept) is True
    finally:
        for item in list(asyncio_logger.filters):
            if isinstance(item, _ClientDisconnectFilter):
                asyncio_logger.removeFilter(item)
        loop.close()
