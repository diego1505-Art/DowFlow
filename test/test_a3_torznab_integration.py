"""A3: real Rust worker against two simulated Torznab servers.

The Prowlarr/Jackett endpoints are local HTTP servers serving the same Torznab
XML shape as those applications.  The test exercises the real protocol,
concurrent endpoint scraping and per-indexer diagnostics, not a Python mock.
"""

from __future__ import annotations

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from dowflow_extension.delivery.config import LocalSourcesConfig, TorznabIndexerConfig
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.worker.broker import SourceBroker, find_worker_binary

ROOT = Path(__file__).resolve().parent.parent
BINARY = find_worker_binary(ROOT)
pytestmark = pytest.mark.skipif(
    BINARY is None, reason="binaire release mediafusion-worker absent"
)

HASH_A = "a" * 40
HASH_B = "b" * 40
PROWLARR_KEY = "prowlarr-live-key"
JACKETT_KEY = "jackett-live-key"


def torznab_xml(title: str, info_hash: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
        f"<item><title>{title}</title>"
        f'<torznab:attr name="infohash" value="{info_hash}" />'
        '<torznab:attr name="seeders" value="42" />'
        "<size>2147483648</size>"
        "</item></channel></rss>"
    ).encode("utf-8")


class TorznabHandler(BaseHTTPRequestHandler):
    """Path-specific fake: healthy, 500, bad key and slow indexers."""

    seen: list[tuple[str, str]] = []
    slow_seconds = 2.0

    def do_GET(self):
        parsed = urlsplit(self.path)
        key = (parse_qs(parsed.query).get("apikey") or [""])[0]
        self.seen.append((parsed.path, key))
        if parsed.path.endswith("/slow/api"):
            time.sleep(self.slow_seconds)
            return self._send(200, torznab_xml("Slow.Release", HASH_B))
        if parsed.path.endswith("/broken/api"):
            return self._send(500, b"upstream failed")
        if parsed.path.endswith("/drop/api"):
            self.close_connection = True
            self.connection.close()
            return
        if parsed.path.endswith("/prowlarr/1/api"):
            if key != PROWLARR_KEY:
                return self._send(401, b"bad key")
            return self._send(
                200, torznab_xml("Prowlarr.Release.1080p", HASH_A)
            )
        if parsed.path.endswith("/jackett/api"):
            if key != JACKETT_KEY:
                return self._send(401, b"bad key")
            return self._send(200, torznab_xml("Jackett.Release.1080p", HASH_A))
        if parsed.path.endswith("/malformed/api"):
            return self._send(200, b"<rss><channel><item><title>Broken")
        return self._send(404, b"not found")

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        del args


@pytest.fixture(scope="module")
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), TorznabHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def indexer(indexer_id: str, path: str, key: str, *, timeout: float = 4.0):
    return TorznabIndexerConfig(
        id=indexer_id,
        name=indexer_id.title(),
        provider="prowlarr" if indexer_id == "prowlarr" else "jackett",
        url=path,
        api_key=key,
        enabled=True,
        categories=(2000,),
        timeout=timeout,
    )


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


def run_engine(config: LocalSourcesConfig):
    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=15)
        engine = LocalSourceEngine(
            config, broker=broker, metadata_resolver=resolver
        )
        try:
            streams = await engine.fetch_streams("movie", "tt1254207")
            return streams, {
                key: dict(value) for key, value in engine.source_statuses.items()
            }, list(engine.source_errors)
        finally:
            await engine.aclose()

    return asyncio.run(scenario())


def test_real_worker_queries_two_indexers_and_deduplicates(upstream: str) -> None:
    config = LocalSourcesConfig(
        enabled=True,
        source_timeout=8.0,
        timeout=10.0,
        torznab_indexers=(
            indexer("prowlarr", f"{upstream}/prowlarr/1/api", PROWLARR_KEY),
            indexer("jackett", f"{upstream}/jackett/api", JACKETT_KEY),
        ),
    )
    streams, statuses, errors = run_engine(config)

    assert len(streams) == 1
    assert streams[0]["infoHash"] == HASH_A
    assert "Prowlarr" in streams[0]["name"]
    assert statuses["torznab:prowlarr"]["kind"] == "ok"
    assert statuses["torznab:jackett"]["kind"] == "ok"
    assert statuses["torznab:prowlarr"]["count"] == 1
    assert statuses["torznab:jackett"]["count"] == 1
    assert errors == []
    assert (f"/prowlarr/1/api", PROWLARR_KEY) in TorznabHandler.seen
    assert (f"/jackett/api", JACKETT_KEY) in TorznabHandler.seen


def test_real_worker_keeps_healthy_indexer_when_another_returns_500(
    upstream: str,
) -> None:
    config = LocalSourcesConfig(
        enabled=True,
        source_timeout=8.0,
        timeout=10.0,
        torznab_indexers=(
            indexer("broken", f"{upstream}/broken/api", "x"),
            indexer("jackett", f"{upstream}/jackett/api", JACKETT_KEY),
        ),
    )
    streams, statuses, errors = run_engine(config)
    assert len(streams) == 1
    assert statuses["torznab:broken"]["kind"] == "http_error"
    assert statuses["torznab:broken"]["http_status"] == 500
    assert statuses["torznab:jackett"]["kind"] == "ok"
    assert any(error["source"] == "torznab:broken" for error in errors)


def test_real_worker_reports_a_bad_key_for_one_indexer_only(upstream: str) -> None:
    config = LocalSourcesConfig(
        enabled=True,
        source_timeout=8.0,
        timeout=10.0,
        torznab_indexers=(
            indexer("prowlarr", f"{upstream}/prowlarr/1/api", "wrong-key"),
            indexer("jackett", f"{upstream}/jackett/api", JACKETT_KEY),
        ),
    )
    streams, statuses, errors = run_engine(config)
    assert len(streams) == 1
    assert statuses["torznab:prowlarr"]["http_status"] == 401
    assert statuses["torznab:jackett"]["kind"] == "ok"
    assert "wrong-key" not in str(statuses)
    assert "wrong-key" not in str(errors)


def test_real_worker_timeout_is_confined_to_the_slow_indexer(upstream: str) -> None:
    config = LocalSourcesConfig(
        enabled=True,
        source_timeout=8.0,
        timeout=10.0,
        torznab_indexers=(
            indexer("slow", f"{upstream}/slow/api", "x", timeout=1.0),
            indexer("jackett", f"{upstream}/jackett/api", JACKETT_KEY),
        ),
    )
    streams, statuses, _errors = run_engine(config)
    assert len(streams) == 1
    assert statuses["torznab:slow"]["kind"] == "timeout"
    assert statuses["torznab:jackett"]["kind"] == "ok"


def test_real_worker_reports_an_unreachable_endpoint_without_losing_results(
    upstream: str,
) -> None:
    config = LocalSourcesConfig(
        enabled=True,
        source_timeout=8.0,
        timeout=10.0,
        torznab_indexers=(
            indexer("unreachable", f"{upstream}/drop/api", "x", timeout=2.0),
            indexer("jackett", f"{upstream}/jackett/api", JACKETT_KEY),
        ),
    )
    streams, statuses, errors = run_engine(config)
    assert len(streams) == 1
    assert statuses["torznab:unreachable"]["kind"] == "network_error"
    assert statuses["torznab:jackett"]["kind"] == "ok"
    assert any(error["source"] == "torznab:unreachable" for error in errors)


def test_real_worker_tolerates_malformed_xml_without_losing_other_results(
    upstream: str,
) -> None:
    config = LocalSourcesConfig(
        enabled=True,
        source_timeout=8.0,
        timeout=10.0,
        torznab_indexers=(
            indexer("malformed", f"{upstream}/malformed/api", "x"),
            indexer("jackett", f"{upstream}/jackett/api", JACKETT_KEY),
        ),
    )
    streams, statuses, _errors = run_engine(config)
    assert len(streams) == 1
    assert statuses["torznab:malformed"]["kind"] in {"empty", "invalid_response"}
    assert statuses["torznab:jackett"]["kind"] == "ok"
