"""Integration with the real Rust worker, using its offline fixtures.

Skipped when the release binary is absent: the Python suite must stay runnable
without a Rust toolchain.  Live HTTP sources are opt-in via
``DOWFLOW_LIVE_SOURCES=1`` and never asserted to return a given number of
streams.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery.config import (
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    LocalSourcesConfig,
    save_extension_config,
)
from dowflow_extension.engines.base import EngineError
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.settings import Settings
from dowflow_extension.worker.broker import SourceBroker, find_worker_binary

ROOT = Path(__file__).resolve().parent.parent
WORKER_DIR = ROOT / "tools" / "mediafusion_worker"
FIXTURES = WORKER_DIR / "fixtures"
BINARY = find_worker_binary(ROOT)

pytestmark = pytest.mark.skipif(
    BINARY is None, reason="binaire release mediafusion-worker absent"
)


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


def test_real_worker_ping_and_three_fixtures() -> None:
    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=30)
        try:
            ping = await broker.ping()
            torrentio = await broker.request(
                {
                    "op": "fixture",
                    "source": "torrentio",
                    "payload": (FIXTURES / "torrentio.json").read_text(encoding="utf-8"),
                },
                timeout=30,
            )
            zilean = await broker.request(
                {
                    "op": "fixture",
                    "source": "zilean",
                    # The fixture contains movie releases (Dune 2024).
                    "payload": (FIXTURES / "zilean.json").read_text(encoding="utf-8"),
                    "media_type": "movie",
                },
                timeout=30,
            )
            torznab = await broker.request(
                {
                    "op": "fixture",
                    "source": "torznab",
                    "payload": (FIXTURES / "torznab.xml").read_text(encoding="utf-8"),
                },
                timeout=30,
            )
            return ping, torrentio, zilean, torznab
        finally:
            await broker.aclose()

    ping, torrentio, zilean, torznab = asyncio.run(scenario())
    assert ping["ok"] is True
    for answer in (torrentio, zilean, torznab):
        assert answer["ok"] is True
        assert isinstance(answer["streams"], list)
        assert answer["outcome"]["kind"] == ("ok" if answer["streams"] else "empty")
        assert answer["outcome"].get("http_status") is None
    assert torrentio["streams"]
    assert zilean["streams"]
    assert torznab["streams"]


def test_engine_reports_a_network_error_instead_of_an_empty_search() -> None:
    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=20)
        engine = LocalSourceEngine(
            LocalSourcesConfig(
                enabled=True,
                torrentio_enabled=True,
                # Closed loopback port: an unreachable source is an error,
                # never a successful search with zero results.
                torrentio_url="http://127.0.0.1:9",
                source_timeout=5.0,
            ),
            broker=broker,
            metadata_resolver=resolver,
        )
        try:
            await engine.fetch_streams("movie", "tt1254207")
        except EngineError as exc:
            return exc, dict(engine.source_statuses)
        else:  # pragma: no cover - the executed branch must raise
            raise AssertionError("une erreur réseau ne doit pas être un succès")
        finally:
            await engine.aclose()

    failure, statuses = asyncio.run(scenario())
    assert failure.kind == "network_error"
    assert failure.status is None
    assert statuses["torrentio"]["kind"] == "network_error"
    assert statuses["torrentio"]["http_status"] is None
    assert statuses["zilean"]["kind"] == "disabled"


def test_real_worker_large_torrentio_answer_exceeds_the_pipe_limit() -> None:
    """A real answer above 64 KiB must survive the worker pipe and be parsed."""
    streams = []
    for index in range(400):
        streams.append(
            {
                "name": "Torrentio\n1080p",
                "title": (
                    f"Big.Buck.Bunny.2008.1080p.BluRay.x264-GRP{index}"
                    "\n👤 10 💾 2.0 GB"
                ),
                "infoHash": f"{index:040x}",
                "fileIdx": 0,
            }
        )
    payload = json.dumps({"streams": streams})
    assert len(payload.encode("utf-8")) > 64 * 1024

    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=30)
        try:
            return await broker.request(
                {"op": "fixture", "source": "torrentio", "payload": payload},
                timeout=30,
            )
        finally:
            await broker.aclose()

    answer = asyncio.run(scenario())
    assert answer["ok"] is True
    assert len(answer["streams"]) == len(streams)
    assert len(json.dumps(answer).encode("utf-8")) > 64 * 1024


def test_app_stream_endpoint_reaches_the_real_worker(tmp_path) -> None:
    """End-to-end: /stream -> UnifiedSearch -> LocalSourceEngine -> Rust."""
    body = (FIXTURES / "torrentio.json").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/stream/movie/tt1254207.json":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            del args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    config_path = tmp_path / "config.json"
    config = ExtensionConfig(
        engines=EnginesConfig(
            comet=EngineConfig(enabled=False),
            keyless=EngineConfig(enabled=False),
            local_sources=LocalSourcesConfig(
                enabled=True,
                torrentio_enabled=True,
                torrentio_url=f"http://127.0.0.1:{port}",
                metadata_url="",
                source_timeout=10.0,
                timeout=15.0,
            ),
        )
    )
    save_extension_config(config, config_path)
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        secret=b"test-secret" * 4,
        config_path=config_path,
    )
    app = create_app(settings, config_path=config_path)
    try:
        with TestClient(app) as client:
            response = client.get("/stream/movie/tt1254207")
            assert response.status_code == 200
            streams = response.json()["streams"]
            assert streams
            assert all(stream["infoHash"] for stream in streams)
            assert any("Torrentio" in stream["name"] for stream in streams)
            engines = client.get("/api/engines").json()["engines"]
            local = next(item for item in engines if item["id"] == "local_sources")
            assert local["online"] is True
            assert local["worker"]["state"] == "running"
            worker_pid = local["worker"]["pid"]
            assert worker_pid
        # Leaving the TestClient runs the shutdown handler.
        assert psutil.pid_exists(worker_pid) is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.skipif(
    os.environ.get("DOWFLOW_LIVE_SOURCES") != "1",
    reason="tests live désactivés (DOWFLOW_LIVE_SOURCES=1 pour les activer)",
)
def test_live_torrentio_returns_a_list() -> None:
    async def scenario():
        engine = LocalSourceEngine(
            LocalSourcesConfig(
                enabled=True,
                torrentio_enabled=True,
                source_timeout=15.0,
                timeout=20.0,
            ),
            metadata_resolver=resolver,
            broker=SourceBroker(binary=BINARY, request_timeout=20),
        )
        try:
            return await engine.fetch_streams("movie", "tt1254207")
        finally:
            await engine.aclose()

    streams = asyncio.run(scenario())
    assert isinstance(streams, list)
