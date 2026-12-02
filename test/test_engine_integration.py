"""Engine integration tests using real loopback HTTP servers.

No external engine or network service is required.  These tests cover:
- independent engines queried in parallel;
- a broken engine not blocking the others;
- cross-engine deduplication and ranking;
- timeout handling;
- engine/preference configuration and unified diagnostics.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core import UnifiedSearch
from dowflow_extension.core.ranking import rank_streams
from dowflow_extension.delivery import PreferencesConfig
from dowflow_extension.engines import EngineRegistry, normalize_streams
from dowflow_extension.settings import Settings

MANIFEST = {
    "id": "test.engine",
    "version": "1.0.0",
    "name": "Test engine",
    "types": ["movie", "series"],
    "resources": [{"name": "stream", "types": ["movie", "series"]}],
    "idPrefixes": ["tt"],
}


def _stream(name: str, **extra) -> dict:
    payload = {"name": name, "description": f"{name} description"}
    payload.update(extra)
    return payload


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        return

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        prefix = path.strip("/").split("/", 1)[0]
        if path.endswith("/manifest.json"):
            if prefix == "broken":
                self._json({"error": "down"}, 503)
                return
            self._json(MANIFEST)
            return
        if path.startswith("/") and "/stream/movie/tt1.json" in path:
            if prefix == "comet":
                self._json(
                    {
                        "streams": [
                            _stream(
                                "Comet 1080p HEVC HDR VF",
                                infoHash="ABC",
                                fileIdx=0,
                                behaviorHints={
                                    "filename": "Movie.1080p.mkv",
                                    "videoSize": 4 * 1024**3,
                                },
                            ),
                            _stream(
                                "Comet 4K HDR",
                                url="https://cdn.example/comet-4k.mp4",
                                behaviorHints={"videoSize": 8 * 1024**3},
                            ),
                        ]
                    }
                )
                return
            if prefix == "mediafusion":
                self._json(
                    {
                        "streams": [
                            _stream(
                                "MediaFusion 2160p HDR",
                                url="https://cdn.example/mediafusion-4k.mp4",
                                behaviorHints={"videoSize": 12 * 1024**3},
                            )
                        ]
                    }
                )
                return
            if prefix == "wastream":
                time.sleep(0.05)
                self._json(
                    {
                        "streams": [
                            _stream(
                                "WAStream duplicate 1080p",
                                infoHash="abc",
                                fileIdx=0,
                                behaviorHints={"filename": "Movie.1080p.mkv"},
                            ),
                            _stream(
                                "WAStream 720p",
                                url="https://cdn.example/wa-720.mp4",
                            ),
                        ]
                    }
                )
                return
            if prefix == "broken":
                self._json({"error": "down"}, 503)
                return
            if prefix == "slow":
                time.sleep(1.5)
                self._json({"streams": []})
                return
        self._json({"streams": []})


@pytest.fixture()
def upstream() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _app(
    tmp_path: Path,
    upstream: str,
    *,
    broken: bool = False,
    slow: bool = False,
    mediafusion: bool = False,
):
    config_path = tmp_path / "dowflow-extension.json"
    engines = {
        "comet": {
            "enabled": True,
            "url": upstream + "/comet",
            "priority": 100,
            "timeout": 2,
        },
        "wastream": {
            "enabled": True,
            "url": upstream
            + ("/slow" if slow else "/broken" if broken else "/wastream")
            + "/uuid",
            "priority": 60,
            "timeout": 0.3 if slow else 2,
            "debrid_service": "alldebrid",
            "debrid_api_key": "test-debrid-key",
            "source_url": "https://source.example",
            "tmdb_api_key": "test-tmdb-token",
        },
        "loostream": {
            "enabled": False,
            "url": upstream + "/loostream",
            "priority": 50,
            "timeout": 2,
        },
        # Keep this test on the engines it controls.  The default keyless
        # engine points at port 7010 and would make the result depend on a
        # developer's local service.
        "keyless": {"enabled": False},
        "mediafusion": {
            "enabled": mediafusion,
            # A user manifest carries an opaque prefix that DowFlow must keep
            # when it builds /stream calls.
            "url": upstream + "/mediafusion/secret/manifest.json",
            "priority": 80,
            "timeout": 2,
        },
    }
    config_path.write_text(
        json.dumps(
            {
                "engines": engines,
                "preferences": {
                    "preferred_quality": "2160p",
                    "preferred_audio_languages": ["fr"],
                    "max_results": 20,
                    "overall_timeout": 2,
                    "cache_enabled": False,
                },
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        secret=b"test-secret",
        port=8090,
        comet_url=upstream + "/comet",
        comet_timeout=2,
        config_path=config_path,
    )
    return create_app(settings), settings


def test_parallel_engines_deduplicate_and_rank(tmp_path: Path, upstream: str) -> None:
    app, _settings = _app(tmp_path, upstream)
    client = TestClient(app)

    response = client.get("/stream/movie/tt1.json")
    assert response.status_code == 200
    streams = response.json()["streams"]
    assert streams
    assert len(streams) == 3
    hashes = [stream.get("infoHash") for stream in streams if stream.get("infoHash")]
    assert len(hashes) == len(set(str(value).casefold() for value in hashes))

    # The 4K HDR result must outrank the 720p fallback.
    assert "4K" in streams[0]["name"]
    assert any("wastream" in " ".join(stream["behaviorHints"]["dowflowEngines"]) for stream in streams)
    duplicates = [
        stream
        for stream in streams
        if stream.get("behaviorHints", {}).get("dowflowDuplicateCount", 1) == 2
    ]
    assert len(duplicates) == 1
    duplicate_engines = duplicates[0]["behaviorHints"]["dowflowEngines"]
    assert "comet" in duplicate_engines
    assert "wastream" in duplicate_engines


def test_broken_engine_does_not_block_other_engines(tmp_path: Path, upstream: str) -> None:
    app, _settings = _app(tmp_path, upstream, broken=True)
    client = TestClient(app)

    response = client.get("/stream/movie/tt1.json")
    assert response.status_code == 200
    assert len(response.json()["streams"]) == 2

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["engines"]["wastream"]["online"] is False
    assert health.json()["engines"]["comet"]["online"] is True


def test_mediafusion_is_an_independent_unified_source(
    tmp_path: Path, upstream: str
) -> None:
    app, _settings = _app(tmp_path, upstream, broken=True, mediafusion=True)
    client = TestClient(app)

    response = client.get("/stream/movie/tt1.json")
    assert response.status_code == 200
    streams = response.json()["streams"]
    assert len(streams) == 3
    mediafusion_streams = [
        stream
        for stream in streams
        if "mediafusion"
        in stream.get("behaviorHints", {}).get("dowflowEngines", [])
    ]
    assert len(mediafusion_streams) == 1
    assert "MediaFusion" in mediafusion_streams[0]["name"]


def test_engine_timeout_returns_partial_streams(tmp_path: Path, upstream: str) -> None:
    app, _settings = _app(tmp_path, upstream, slow=True)
    client = TestClient(app)

    response = client.get("/stream/movie/tt1.json")
    assert response.status_code == 200
    assert len(response.json()["streams"]) == 2


def test_ranking_prefers_dolby_vision_and_exact_quality() -> None:
    streams = [
        {
            "name": "DowFlow · Comet · 1080p HEVC",
            "url": "https://cdn.example/1080.mp4",
        },
        {
            "name": "DowFlow · LooStream · 4K Dolby Vision",
            "url": "https://cdn.example/4k.mp4",
            "behaviorHints": {"filename": "Movie.2160p.DV.mkv"},
        },
    ]
    prefs = PreferencesConfig(
        preferred_quality="2160p",
        prefer_dolby_vision=True,
        prefer_hdr=True,
    )
    ranked = rank_streams(streams, prefs, engine_priorities={"comet": 100, "loostream": 50})
    assert "4K" in ranked[0]["name"]
    assert ranked[0]["behaviorHints"]["dowflowScore"] > ranked[1]["behaviorHints"]["dowflowScore"]


def test_external_only_configuration_links_are_not_streams() -> None:
    normalized = normalize_streams(
        [
            {
                "name": "LooStream setup",
                "title": "Pseudo requis",
                "externalUrl": "http://127.0.0.1:7002/configure",
            },
            {
                "name": "Playable",
                "url": "https://cdn.example/video.mp4",
            },
        ],
        engine="loostream",
        label="LooStream",
    )
    assert len(normalized) == 1
    assert normalized[0]["name"].endswith("Playable")


def test_cache_prevents_duplicate_engine_requests() -> None:
    class FakeEngine:
        engine_id = "fake"
        label = "Fake"
        enabled = True
        priority = 50

        def __init__(self) -> None:
            self.calls = 0

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str):
            self.calls += 1
            return normalize_streams(
                [{"name": "cached", "infoHash": "ABC", "fileIdx": 0}],
                engine=self.engine_id,
                label=self.label,
            )

    async def scenario() -> None:
        engine = FakeEngine()
        registry = EngineRegistry({"fake": engine})
        preferences = PreferencesConfig(cache_enabled=True, cache_ttl=60)
        unified = UnifiedSearch(registry, preferences)
        first = await unified.search("movie", "tt-cache")
        second = await unified.search("movie", "tt-cache")
        assert engine.calls == 1
        assert first["meta"]["cache_hit"] is False
        assert second["meta"]["cache_hit"] is True
        assert len(second["streams"]) == 1
        assert unified.cache_status()["result"]["entries"] == 1

    import asyncio

    asyncio.run(scenario())


def test_config_updates_engines_and_preferences(tmp_path: Path, upstream: str) -> None:
    app, _settings = _app(tmp_path, upstream)
    client = TestClient(app)

    response = client.post(
        "/api/config",
        json={
            "engines": {
                "wastream": {
                    "enabled": False,
                    "url": upstream + "/wastream",
                    "priority": 40,
                }
            },
            "preferences": {
                "cache_enabled": True,
                "cache_ttl": 30,
                "preferred_audio_languages": ["fr", "en"],
            },
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["engines"]["wastream"]["enabled"] is False
    assert data["engines"]["wastream"]["priority"] == 40
    assert data["preferences"]["cache_enabled"] is True
    assert data["preferences"]["preferred_audio_languages"] == ["fr", "en"]

    status = client.get("/unified/status")
    assert status.status_code == 200
    assert status.json()["cache"]["enabled"] is True
    assert status.json()["cache"]["ttl"] == 30
    assert "comet" in status.json()["engines"]
