"""Delivery Engine tests.

These tests use a real local HTTP server, not a mocked transport.  They cover
Range/206, redirect validation, SSRF rejection, HLS rewriting, segment/key
delivery, the config API and the optional-services startup contract.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401
import asyncio
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import (
    DeliveryConfig,
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    IntegrationsConfig,
    ProxyTarget,
    make_target_token,
)
from dowflow_extension.engines.registry import build_registry
from dowflow_extension.delivery.limits import ConnectionLimiter
from dowflow_extension.delivery.mediaflow_adapter import MediaFlowAdapter
from dowflow_extension.settings import Settings

VIDEO = b"0123456789" * 100
SEGMENT = b"fake-mpeg-ts-segment"
KEY = b"fake-aes-key"
INIT = b"fake-init-segment"

MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="fr",LANGUAGE="fr",URI="audio.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,AUDIO="aud"
video.m3u8
#EXT-X-KEY:METHOD=AES-128,URI="key.bin"
#EXT-X-MAP:URI="init.mp4"
"""

MEDIA = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:4
#EXTINF:4.0,
segment.ts
#EXT-X-ENDLIST
"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/octet-stream", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:
        if urlsplit(self.path).path == "/video":
            self._send(200, VIDEO, "video/mp4")
            return
        self._send(404, b"not found", "text/plain")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/video":
            range_header = self.headers.get("Range", "")
            match = re.match(r"bytes=(\d+)-(\d*)", range_header)
            if match:
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else len(VIDEO) - 1
                end = min(end, len(VIDEO) - 1)
                body = VIDEO[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(VIDEO)}")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(body)
                return
            self._send(200, VIDEO, "video/mp4")
            return
        if path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/video")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/redirect-private":
            self.send_response(302)
            self.send_header("Location", "http://10.0.0.1/secret")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/master.m3u8":
            self._send(200, MASTER.encode(), "application/vnd.apple.mpegurl")
            return
        if path == "/video.m3u8":
            self._send(200, MEDIA.encode(), "application/vnd.apple.mpegurl")
            return
        if path == "/audio.m3u8":
            self._send(200, MEDIA.encode(), "application/vnd.apple.mpegurl")
            return
        if path == "/segment.ts":
            self._send(200, SEGMENT, "video/mp2t")
            return
        if path == "/key.bin":
            self._send(200, KEY, "application/octet-stream")
            return
        if path == "/init.mp4":
            self._send(200, INIT, "video/mp4")
            return
        if path == "/not-playlist":
            self._send(200, b"not hls", "text/plain")
            return
        self._send(404, b"not found", "text/plain")


@pytest.fixture()
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "missing.db",
        secret=b"delivery-test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=0.25,
        token_ttl=60,
        port=8090,
    )


def _delivery_config(upstream: str, **overrides) -> DeliveryConfig:
    port = urlsplit(upstream).port or 80
    values = {
        "allowed_domains": ("127.0.0.1",),
        "allowed_ports": (80, 443, port),
        "allow_loopback": True,
        "max_connections": 4,
        "connect_timeout": 2.0,
        "read_timeout": 5.0,
        "max_redirects": 3,
    }
    values.update(overrides)
    return DeliveryConfig(**values)


def _app(tmp_path: Path, upstream: str, **overrides):
    settings = _settings(tmp_path)
    app = create_app(settings, config_path=tmp_path / "dowflow-extension.json")
    config = _delivery_config(upstream, **overrides)
    # Engines stay disabled here: these tests never depend on a local service
    # being up, so /health is deterministic (degraded, no engine online).
    configuration = ExtensionConfig(
        delivery=config,
        engines=EnginesConfig(
            comet=EngineConfig(enabled=False),
            wastream=EngineConfig(enabled=False),
            loostream=EngineConfig(enabled=False),
            keyless=EngineConfig(enabled=False),
        ),
    )
    app.state.extension_config = configuration
    app.state.engines = build_registry(configuration.engines)
    app.state.delivery.update_config(config)
    return app, settings


def _token(url: str, mode: str, settings: Settings, headers=()) -> str:
    return make_target_token(
        ProxyTarget(url=url, mode=mode, headers=tuple(headers)),
        settings.secret,
        settings.token_ttl,
    )


def _proxy_urls(text: str, kind: str) -> list[str]:
    return re.findall(rf"/proxy/{kind}/[A-Za-z0-9_.\-/]+", text)


def test_http_proxy_range_and_full_stream(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream)
    client = TestClient(app)
    token = _token(f"{upstream}/video", "http", settings)

    ranged = client.get(f"/proxy/http/{token}", headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206
    assert ranged.content == VIDEO[:10]
    assert ranged.headers["content-range"] == f"bytes 0-9/{len(VIDEO)}"
    assert ranged.headers["accept-ranges"] == "bytes"

    full = client.get(f"/proxy/http/{token}")
    assert full.status_code == 200
    assert full.content == VIDEO

    head = client.head(f"/proxy/http/{token}")
    assert head.status_code == 200
    assert head.headers["content-length"] == str(len(VIDEO))


def test_redirects_are_followed_and_revalidated(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream)
    client = TestClient(app)

    allowed = client.get(f"/proxy/http/{_token(f'{upstream}/redirect', 'http', settings)}")
    assert allowed.status_code == 200
    assert allowed.content == VIDEO

    blocked = client.get(
        f"/proxy/http/{_token(f'{upstream}/redirect-private', 'http', settings)}"
    )
    assert blocked.status_code == 403
    assert "10.0.0.1" in blocked.json()["detail"]


def test_allowlisted_private_ip_is_still_rejected(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream, allowed_domains=("10.0.0.1",))
    client = TestClient(app)
    response = client.get(f"/proxy/http/{_token('http://10.0.0.1/video', 'http', settings)}")
    assert response.status_code == 403
    assert "priv" in response.json()["detail"].lower()


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1/video",
        "http://127.0.0.1:1/video",
        "file:///etc/passwd",
        "http://user:pass@example.com/video",
    ],
)
def test_unsafe_destinations_are_rejected(tmp_path: Path, upstream: str, url: str) -> None:
    app, settings = _app(tmp_path, upstream, allowed_ports=(80, 443, 8090))
    client = TestClient(app)
    # Ports for the loopback case are allowed by the test config; the private IP
    # and scheme/credentials are rejected before any connection is opened.
    token = _token(url, "http", settings)
    response = client.get(f"/proxy/http/{token}")
    assert response.status_code == 403


def test_hls_master_is_rewritten_and_segments_delivered(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream)
    client = TestClient(app)
    token = _token(f"{upstream}/master.m3u8", "hls", settings)

    master = client.get(f"/proxy/hls/{token}")
    assert master.status_code == 200
    assert master.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    assert "/proxy/hls/" in master.text
    assert "/proxy/segment/" in master.text
    assert upstream not in master.text
    assert re.search(r'URI="[^"]*/proxy/segment/', master.text)

    playlists = _proxy_urls(master.text, "hls")
    assert playlists
    media = client.get(playlists[0])
    assert media.status_code == 200
    assert "/proxy/segment/" in media.text

    segments = _proxy_urls(media.text, "segment")
    assert segments
    assert segments[0].endswith("/segment.ts")
    segment = client.get(segments[0])
    assert segment.status_code == 200
    assert segment.content == SEGMENT

    key_match = re.search(r'#EXT-X-KEY:[^\n]*URI="([^"]+)"', master.text)
    assert key_match
    key_response = client.get(urlsplit(key_match.group(1)).path)
    assert key_response.status_code == 200
    assert key_response.content == KEY

    init_match = re.search(r'#EXT-X-MAP:[^\n]*URI="([^"]+)"', master.text)
    assert init_match
    assert init_match.group(1).endswith("/init.mp4")
    init_response = client.get(urlsplit(init_match.group(1)).path)
    assert init_response.status_code == 200
    assert init_response.content == INIT


def test_hls_rejects_non_playlist(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream)
    client = TestClient(app)
    token = _token(f"{upstream}/not-playlist", "hls", settings)
    response = client.get(f"/proxy/hls/{token}")
    assert response.status_code == 502


def test_token_mode_mismatch_is_rejected(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream)
    client = TestClient(app)
    token = _token(f"{upstream}/master.m3u8", "hls", settings)
    response = client.get(f"/proxy/http/{token}")
    assert response.status_code == 403


def test_config_api_hides_secrets_and_creates_backup(tmp_path: Path, upstream: str) -> None:
    app, _settings_value = _app(tmp_path, upstream)
    client = TestClient(app)

    initial = client.get("/api/config")
    assert initial.status_code == 200
    assert "mediaflow_api_password" not in initial.json()["delivery"]
    assert "tmdb_api_key" not in initial.json()["integrations"]

    first = client.post(
        "/api/config",
        json={
            "delivery": {
                "allowed_domains": ["example.com"],
                "mediaflow_enabled": True,
                "mediaflow_url": "http://127.0.0.1:8888",
                "mediaflow_api_password": "not-a-real-secret",
            },
            "integrations": {"tmdb_enabled": True},
        },
    )
    assert first.status_code == 200
    first_data = first.json()
    assert first_data["delivery"]["mediaflow_configured"] is True
    assert "mediaflow_api_password" not in first_data["delivery"]
    assert "not-a-real-secret" not in first.text
    assert (tmp_path / "dowflow-extension.json").is_file()

    second = client.post(
        "/api/config",
        json={"delivery": {"http_enabled": False}, "integrations": {}},
    )
    assert second.status_code == 200
    assert second.json()["backup"]
    assert Path(second.json()["backup"]).is_file()
    assert second.json()["delivery"]["http_enabled"] is False

    current = client.get("/api/config").json()
    assert current["delivery"]["http_enabled"] is False
    assert current["delivery"]["mediaflow_configured"] is True

    blocked = client.post(
        "/api/config",
        json={"delivery": {}},
        headers={"Origin": "https://evil.example"},
    )
    assert blocked.status_code == 403


def test_optional_services_do_not_block_startup(tmp_path: Path, upstream: str) -> None:
    app, _settings_value = _app(tmp_path, upstream)
    client = TestClient(app)

    assert client.get("/manifest.json").status_code == 200
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "degraded"
    assert health.json()["integrations"]["tmdb_enabled"] is False
    assert health.json()["integrations"]["aiostreams_enabled"] is False
    assert health.json()["integrations"]["trakt_enabled"] is False
    assert client.get("/configure").status_code == 200
    assert client.get("/dowflow/config").status_code == 200


def test_direct_plan_and_mediaflow_url_builder(tmp_path: Path, upstream: str) -> None:
    app, _settings_value = _app(tmp_path, upstream)
    plan = asyncio.run(app.state.delivery.plan(f"{upstream}/video", "direct"))
    assert plan.mode == "direct"
    assert plan.proxied is False

    config = DeliveryConfig(
        mediaflow_enabled=True,
        mediaflow_url="http://127.0.0.1:8888",
        mediaflow_api_password="p",
    )
    adapter = MediaFlowAdapter()
    built = adapter.build_url(
        config,
        "https://media.example/master.m3u8",
        "hls",
        {"Referer": "https://media.example/"},
    )
    assert built is not None
    assert "/proxy/hls/manifest.m3u8" in built
    assert "d=https%3A%2F%2Fmedia.example%2Fmaster.m3u8" in built
    assert "h_referer=" in built
    assert "api_password=p" in built


def test_connection_limiter() -> None:
    async def scenario() -> None:
        limiter = ConnectionLimiter(1)
        assert await limiter.acquire() is True
        assert await limiter.acquire() is False
        limiter.release()
        assert await limiter.acquire() is True
        limiter.release()

    asyncio.run(scenario())


def test_range_resume_from_arbitrary_offset(tmp_path: Path, upstream: str) -> None:
    app, settings = _app(tmp_path, upstream)
    client = TestClient(app)
    token = _token(f"{upstream}/video", "http", settings)
    response = client.get(f"/proxy/http/{token}", headers={"Range": "bytes=500-599"})
    assert response.status_code == 206
    assert response.content == VIDEO[500:600]
    assert response.headers["content-range"] == f"bytes 500-599/{len(VIDEO)}"


def test_expired_stream_token_is_rejected(tmp_path: Path, upstream: str) -> None:
    app, _settings_value = _app(tmp_path, upstream)
    client = TestClient(app)
    expiring = Settings(
        db_path=tmp_path / "missing.db",
        secret=b"delivery-test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=0.25,
        token_ttl=1,
        port=8090,
    )
    token = _token(f"{upstream}/video", "http", expiring)
    # The token stores an integer Unix expiry, so cross at least two ticks.
    time.sleep(2.1)
    response = client.get(f"/proxy/http/{token}")
    assert response.status_code == 403
    assert "expir" in response.json()["detail"].lower()


def test_two_concurrent_stream_requests(tmp_path: Path, upstream: str) -> None:
    from concurrent.futures import ThreadPoolExecutor

    app, settings = _app(tmp_path, upstream)
    token = _token(f"{upstream}/video", "http", settings)

    def fetch() -> int:
        response = TestClient(app).get(f"/proxy/http/{token}")
        assert response.content == VIDEO
        return response.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _index: fetch(), range(2)))
    assert statuses == [200, 200]
