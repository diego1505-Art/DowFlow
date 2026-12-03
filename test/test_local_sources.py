"""LocalSourceEngine: payloads, normalization, partial failures and dedup."""

from __future__ import annotations

import asyncio

import pytest

from dowflow_extension.delivery.config import LocalSourcesConfig
from dowflow_extension.engines.base import EngineError
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.worker.broker import SourceBroker, SourceBrokerError

HASH_A = "a" * 40
HASH_B = "b" * 40


def run(coroutine):
    return asyncio.run(coroutine)


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


class FakeBroker:
    def __init__(self, responses=None, error=None):
        self.responses = responses or {}
        self.error = error
        self.calls: list[dict] = []
        self.closed = False
        self.available = True

    async def request(self, payload, *, timeout=None):
        self.calls.append(dict(payload))
        if self.error is not None:
            raise self.error
        result = self.responses.get(payload["source"], [])
        if isinstance(result, Exception):
            raise result
        return {"ok": True, "streams": result}

    async def aclose(self):
        self.closed = True

    def status(self):
        return {"state": "running", "pid": 4242}


def item(info_hash: str = HASH_A, name: str = "movie.mkv", **overrides) -> dict:
    payload = {
        "info_hash": info_hash,
        "name": name,
        "source": "torrentio",
        "seeders": 12,
        "size": 2 * 1024**3,
        "resolution": "1080p",
        "quality": "WEB-DL",
        "codec": "h264",
        "languages": ["en", "fr"],
        "hdr": [],
        "seasons": [],
        "episodes": [],
        "is_cached": True,
        "files": [{"file_index": 0, "season_number": 1, "episode_number": 1}],
    }
    payload.update(overrides)
    return payload


def engine(config: LocalSourcesConfig, broker: FakeBroker) -> LocalSourceEngine:
    return LocalSourceEngine(config, broker=broker, metadata_resolver=resolver)


def test_torrentio_movie_payload_and_normalization() -> None:
    broker = FakeBroker({"torrentio": [item()]})
    config = LocalSourcesConfig(enabled=True, torrentio_enabled=True)
    local = engine(config, broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))

    call = broker.calls[0]
    assert call["op"] == "search"
    assert call["source"] == "torrentio"
    assert call["imdb_id"] == "tt1254207"
    assert call["title"] == "Big Buck Bunny"
    assert call["year"] == 2008
    assert call["media_type"] == "movie"
    assert "season" not in call
    assert call["base_url"].startswith("https://")
    assert len(streams) == 1
    stream = streams[0]
    assert stream["infoHash"] == HASH_A
    assert stream["fileIdx"] == 0
    assert "Torrentio" in stream["name"]
    assert "Big Buck Bunny" not in stream["name"]
    assert "movie.mkv" in stream["title"]
    assert stream["behaviorHints"]["filename"] == "movie.mkv"
    assert stream["behaviorHints"]["dowflowEngine"] == "local_sources"
    assert stream["behaviorHints"]["dowflowEngines"] == ["local_sources"]


def test_zilean_series_uses_title_and_episode_without_hash_lookup() -> None:
    broker = FakeBroker({"zilean": [item(name="show.S01E03.mkv")]})
    config = LocalSourcesConfig(enabled=True, zilean_enabled=True)
    local = engine(config, broker)

    streams = run(local.fetch_streams("series", "tt1234567:1:3"))

    call = broker.calls[0]
    assert call["source"] == "zilean"
    assert call["season"] == 1
    assert call["episode"] == 3
    assert "info_hash" not in call
    assert "hash" not in call
    assert len(streams) == 1


def test_torznab_endpoint_is_forwarded() -> None:
    broker = FakeBroker({"torznab": [item(name="release.mkv")]})
    config = LocalSourcesConfig(
        enabled=True,
        torznab_enabled=True,
        torznab_url="http://127.0.0.1:9696/1/api",
        torznab_name="Prowlarr",
        torznab_categories=(2000, 5030),
    )
    local = engine(config, broker)

    run(local.fetch_streams("movie", "tt1254207"))

    endpoint = broker.calls[0]["endpoint"]
    assert endpoint["url"] == "http://127.0.0.1:9696/1/api"
    assert endpoint["name"] == "Prowlarr"
    assert endpoint["categories"] == [2000, 5030]


def test_series_file_index_matches_the_episode() -> None:
    broker = FakeBroker(
        {
            "torrentio": [
                item(
                    name="season-pack.mkv",
                    files=[
                        {"file_index": 1, "season_number": 1, "episode_number": 2},
                        {"file_index": 2, "season_number": 1, "episode_number": 3},
                    ],
                )
            ]
        }
    )
    config = LocalSourcesConfig(enabled=True, torrentio_enabled=True)
    local = engine(config, broker)

    streams = run(local.fetch_streams("series", "tt1234567:1:3"))
    assert streams[0]["fileIdx"] == 2


def test_partial_source_failure_keeps_the_other_results() -> None:
    broker = FakeBroker(
        {
            "torrentio": SourceBrokerError("délai dépassé", kind="timeout"),
            "zilean": [item(HASH_B, "other.mkv")],
        }
    )
    config = LocalSourcesConfig(
        enabled=True, torrentio_enabled=True, zilean_enabled=True
    )
    local = engine(config, broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert len(streams) == 1
    assert streams[0]["infoHash"] == HASH_B
    assert local.source_errors[0]["source"] == "torrentio"
    assert local.source_errors[0]["kind"] == "timeout"


def test_worker_crash_on_one_source_keeps_the_other() -> None:
    broker = FakeBroker(
        {
            "torrentio": SourceBrokerError("worker terminé", kind="crash"),
            "zilean": [item(HASH_B, "other.mkv")],
        }
    )
    config = LocalSourcesConfig(
        enabled=True, torrentio_enabled=True, zilean_enabled=True
    )
    local = engine(config, broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert len(streams) == 1
    assert local.source_errors[0] == {
        "source": "torrentio",
        "kind": "crash",
        "message": "worker terminé",
    }


def test_all_sources_failing_raises_one_engine_error() -> None:
    broker = FakeBroker(error=SourceBrokerError("worker absent", kind="unavailable"))
    config = LocalSourcesConfig(enabled=True, torrentio_enabled=True)
    local = engine(config, broker)

    with pytest.raises(EngineError) as caught:
        run(local.fetch_streams("movie", "tt1254207"))
    assert caught.value.kind == "unavailable"
    assert "worker absent" in str(caught.value)


def test_invalid_hashes_are_dropped() -> None:
    broker = FakeBroker(
        {
            "torrentio": [
                item(info_hash="not-a-hash"),
                item(HASH_B, "valid.mkv"),
            ]
        }
    )
    config = LocalSourcesConfig(enabled=True, torrentio_enabled=True)
    local = engine(config, broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert [stream["infoHash"] for stream in streams] == [HASH_B]


def test_same_hash_from_two_sources_is_deduplicated() -> None:
    broker = FakeBroker(
        {
            "torrentio": [item(HASH_A, "same.mkv")],
            "zilean": [item(HASH_A, "same.mkv")],
        }
    )
    config = LocalSourcesConfig(
        enabled=True, torrentio_enabled=True, zilean_enabled=True
    )
    local = engine(config, broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert len(streams) == 1
    assert streams[0]["infoHash"] == HASH_A


def test_max_results_is_enforced() -> None:
    broker = FakeBroker({"torrentio": [item(HASH_A, "a.mkv"), item(HASH_B, "b.mkv")]})
    config = LocalSourcesConfig(
        enabled=True, torrentio_enabled=True, max_results=1
    )
    local = engine(config, broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert len(streams) == 1


def test_disabled_engine_never_calls_the_worker() -> None:
    broker = FakeBroker({"torrentio": [item()]})
    local = engine(LocalSourcesConfig(enabled=False, torrentio_enabled=True), broker)

    assert local.enabled is False
    assert local.configured is False
    with pytest.raises(EngineError) as caught:
        run(local.fetch_streams("movie", "tt1254207"))
    assert caught.value.kind == "disabled"
    assert broker.calls == []


def test_unsupported_id_is_reported_without_starting_the_worker() -> None:
    broker = FakeBroker()
    local = engine(LocalSourcesConfig(enabled=True, torrentio_enabled=True), broker)

    with pytest.raises(EngineError) as caught:
        run(local.fetch_streams("movie", "kitsu:123"))
    assert caught.value.kind == "unsupported_id"
    assert broker.calls == []


def test_missing_worker_is_an_engine_error_and_health_says_so(tmp_path) -> None:
    broker = SourceBroker(binary=tmp_path / "absent.exe")
    local = LocalSourceEngine(
        LocalSourcesConfig(enabled=True, torrentio_enabled=True),
        broker=broker,
        metadata_resolver=resolver,
    )

    with pytest.raises(EngineError) as caught:
        run(local.fetch_streams("movie", "tt1254207"))
    assert caught.value.kind == "unavailable"

    health = run(local.health())
    assert health["online"] is False
    assert health["message"] == "worker introuvable"
    run(broker.aclose())


def test_health_reports_sources_and_worker_state() -> None:
    broker = FakeBroker()
    config = LocalSourcesConfig(
        enabled=True, torrentio_enabled=True, zilean_enabled=False
    )
    local = engine(config, broker)
    health = run(local.health())
    assert health["online"] is True
    assert health["capabilities"]["sources"]["torrentio"] is True
    assert health["sources"]["zilean"]["enabled"] is False
    assert health["worker"]["state"] == "running"


def test_close_stops_the_broker() -> None:
    broker = FakeBroker()
    local = engine(LocalSourcesConfig(enabled=True, torrentio_enabled=True), broker)
    run(local.aclose())
    assert broker.closed is True
