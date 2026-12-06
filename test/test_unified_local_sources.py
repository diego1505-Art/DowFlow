"""UnifiedSearch integration: the local engine is just another source."""

from __future__ import annotations

import asyncio

from dowflow_extension.core import UnifiedSearch
from dowflow_extension.delivery.config import (
    EngineConfig,
    EnginesConfig,
    LocalSourcesConfig,
    PreferencesConfig,
)
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.engines.normalize import normalize_streams
from dowflow_extension.engines.registry import EngineRegistry, build_registry
from dowflow_extension.worker.broker import SourceBrokerError

HASH = "c" * 40
FILENAME = "big-buck-bunny-1080p.mkv"


def run(coroutine):
    return asyncio.run(coroutine)


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


class FakeBroker:
    def __init__(self, streams=None, error=None):
        self.streams = streams or []
        self.error = error
        self.available = True

    async def request(self, payload, *, timeout=None):
        if self.error is not None:
            raise self.error
        return {"ok": True, "streams": self.streams}

    async def aclose(self):
        pass

    def status(self):
        return {"state": "running", "pid": 7}


def worker_stream(**overrides) -> dict:
    payload = {
        "info_hash": HASH,
        "name": FILENAME,
        "source": "torrentio",
        "seeders": 30,
        "size": 1024**3,
        "resolution": "1080p",
        "quality": "WEB-DL",
        "codec": "h264",
        "languages": ["en"],
        "hdr": [],
        "seasons": [],
        "episodes": [],
        "is_cached": True,
        "files": [{"file_index": 0, "season_number": 0, "episode_number": 0}],
    }
    payload.update(overrides)
    return payload


class ExistingEngine:
    engine_id = "comet"
    label = "Comet"
    enabled = True
    configured = True
    priority = 100
    timeout = 5.0
    max_results = 10

    def supports(self, media_type: str) -> bool:
        return True

    async def fetch_streams(self, media_type: str, item_id: str) -> list[dict]:
        return normalize_streams(
            [
                {
                    "name": "Comet 1080p",
                    "title": FILENAME,
                    "infoHash": HASH,
                    "fileIdx": 0,
                    "behaviorHints": {"filename": FILENAME},
                }
            ],
            engine="comet",
            label="Comet",
        )

    async def aclose(self) -> None:
        pass

    def note_error(self, *args, **kwargs) -> None:
        pass


def local_engine(broker) -> LocalSourceEngine:
    return LocalSourceEngine(
        LocalSourcesConfig(enabled=True, torrentio_enabled=True),
        broker=broker,
        metadata_resolver=resolver,
    )


def preferences() -> PreferencesConfig:
    return PreferencesConfig(cache_enabled=False, overall_timeout=10.0)


def test_same_torrent_from_comet_and_local_sources_is_merged() -> None:
    broker = FakeBroker([worker_stream()])
    registry = EngineRegistry(
        {"comet": ExistingEngine(), "local_sources": local_engine(broker)}
    )
    unified = UnifiedSearch(registry, preferences())

    result = run(unified.search("movie", "tt1254207"))

    assert len(result["streams"]) == 1
    engines = set(result["streams"][0]["behaviorHints"]["dowflowEngines"])
    assert engines == {"comet", "local_sources"}
    assert result["meta"]["counts"]["raw"] == 2
    assert result["meta"]["counts"]["returned"] == 1
    assert result["meta"]["errors"] == []


def test_one_engine_can_return_150_streams() -> None:
    class ManyEngine:
        engine_id = "many"
        label = "Many"
        enabled = True
        configured = True
        priority = 100
        timeout = 5.0
        max_results = EngineConfig().max_results

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str) -> list[dict]:
            return normalize_streams(
                [
                    {
                        "name": f"Many {index} 1080p",
                        "title": f"Film {index} 1080p WEB-DL",
                        "infoHash": f"{index:040x}",
                        "fileIdx": 0,
                        "behaviorHints": {"filename": f"film-{index}.mkv"},
                    }
                    for index in range(150)
                ],
                engine="many",
                label="Many",
                max_streams=self.max_results,
            )

        async def aclose(self) -> None:
            pass

        def note_error(self, *args, **kwargs) -> None:
            pass

    assert EngineConfig().max_results == 200
    registry = EngineRegistry({"many": ManyEngine()})
    result = run(UnifiedSearch(registry, preferences()).search("movie", "tt1254207"))
    assert result["meta"]["counts"]["returned"] == 150
    assert len(result["streams"]) == 150


def test_local_failure_does_not_block_comet() -> None:
    broker = FakeBroker(error=SourceBrokerError("délai dépassé", kind="timeout"))
    registry = EngineRegistry(
        {"comet": ExistingEngine(), "local_sources": local_engine(broker)}
    )
    unified = UnifiedSearch(registry, preferences())

    result = run(unified.search("movie", "tt1254207"))

    assert len(result["streams"]) == 1
    assert result["streams"][0]["infoHash"] == HASH
    errors = {entry["engine"]: entry for entry in result["meta"]["errors"]}
    assert errors["local_sources"]["kind"] == "timeout"
    assert result["meta"]["partial"] is True


def test_missing_worker_still_returns_comet_results() -> None:
    class MissingBroker:
        available = False

        async def request(self, payload, *, timeout=None):
            raise SourceBrokerError("worker introuvable", kind="unavailable")

        async def aclose(self):
            pass

        def status(self):
            return {"state": "stopped", "pid": None}

    registry = EngineRegistry(
        {
            "comet": ExistingEngine(),
            "local_sources": local_engine(MissingBroker()),
        }
    )
    unified = UnifiedSearch(registry, preferences())

    result = run(unified.search("movie", "tt1254207"))
    assert len(result["streams"]) == 1
    errors = {entry["engine"]: entry for entry in result["meta"]["errors"]}
    assert errors["local_sources"]["kind"] == "unavailable"


def test_build_registry_adds_the_local_engine() -> None:
    registry = build_registry(
        EnginesConfig(
            local_sources=LocalSourcesConfig(enabled=True, torrentio_enabled=True)
        )
    )
    try:
        engine = registry.get("local_sources")
        assert isinstance(engine, LocalSourceEngine)
        assert engine.enabled is True
        assert set(engine.enabled_sources()) == {"torrentio"}
    finally:
        run(registry.aclose())


def test_disabled_local_configuration_is_inert() -> None:
    registry = build_registry(
        EnginesConfig(local_sources=LocalSourcesConfig(enabled=False))
    )
    try:
        engine = registry.get("local_sources")
        assert engine.enabled is False
        status = run(registry.status_all())["local_sources"]
        # Disabled sources must not even create a broker (no file discovery,
        # no process, no memory cost).
        assert engine._broker is None
        assert status["online"] is False
        assert status["message"] == "désactivé"
    finally:
        run(registry.aclose())
