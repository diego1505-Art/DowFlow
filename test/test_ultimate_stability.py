"""Ultimate performance/stability focused tests (no live external engine needed)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import _bootstrap  # noqa: F401
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core.availability import AvailabilityTracker
from dowflow_extension.core.cache import ResultCache
from dowflow_extension.core.performance import AdaptivePerformance
from dowflow_extension.core.ranking import filter_streams, rank_streams
from dowflow_extension.core.unified import UnifiedSearch
from dowflow_extension.delivery.config import ExtensionConfig, PreferencesConfig
from dowflow_extension.engines.base import EngineError
from dowflow_extension.engines.normalize import normalize_streams
from dowflow_extension.engines.registry import EngineRegistry
from dowflow_extension.service_manager import ServiceManager
from dowflow_extension.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "missing.db",
        secret=b"ultimate-test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=0.1,
        token_ttl=60,
        port=8090,
    )


def test_stremio_configure_button_and_local_page(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), config_path=tmp_path / "config.json")
    app.state.extension_config = ExtensionConfig(preferences=PreferencesConfig())
    client = TestClient(app)

    manifest = client.get("/manifest.json").json()
    assert manifest["behaviorHints"]["configurable"] is True
    page = client.get("/configure")
    assert page.status_code == 200
    assert "DowFlow Ultimate" in page.text
    assert 'id="close-config"' in page.text
    assert 'id="addon-card"' not in page.text
    assert "Performances" not in page.text
    assert 'id="preferred_quality"' in page.text
    assert 'data-language-picker="audio"' in page.text
    assert 'data-language-picker="subtitles"' in page.text
    assert 'id="cache_stable_only"' not in page.text
    for field_id in (
        "max_concurrent_searches",
        "engine_retries",
        "first_result_grace",
        "availability_history_size",
        "adaptive_timeouts",
        "monitoring_enabled",
    ):
        assert f'id="{field_id}"' not in page.text


def test_ultimate_preferences_round_trip(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), config_path=tmp_path / "config.json")
    app.state.extension_config = ExtensionConfig(preferences=PreferencesConfig())
    client = TestClient(app)
    response = client.post(
        "/api/config",
        json={
            "preferences": {
                "min_resolution": "1080p",
                "excluded_qualities": ["480p"],
                "max_size_gb": 12.5,
                "cache_stable_only": False,
                "cache_url_ttl": 15,
            }
        },
    )
    assert response.status_code == 200
    preferences = response.json()["preferences"]
    assert preferences["min_resolution"] == "1080p"
    assert preferences["excluded_qualities"] == ["480p"]
    for field_name in (
        "first_result_grace",
        "max_concurrent_searches",
        "engine_retries",
        "availability_history_size",
        "adaptive_timeouts",
        "monitoring_enabled",
    ):
        assert field_name not in preferences
    assert preferences["cache_stable_only"] is False

    # A legacy client can still POST the removed fields; they are ignored and
    # never persisted or exposed again.
    legacy = client.post(
        "/api/config",
        json={
            "preferences": {
                "adaptive_timeouts": False,
                "max_concurrent_searches": 2,
                "engine_retries": 1,
                "first_result_grace": 1.5,
                "availability_history_size": 32,
                "monitoring_enabled": False,
            }
        },
    )
    assert legacy.status_code == 200
    legacy_preferences = legacy.json()["preferences"]
    for field_name in (
        "first_result_grace",
        "max_concurrent_searches",
        "engine_retries",
        "availability_history_size",
        "adaptive_timeouts",
        "monitoring_enabled",
    ):
        assert field_name not in legacy_preferences
    unified_status = client.get("/unified/status")
    assert unified_status.status_code == 200
    automatic = unified_status.json()["performance"]
    assert automatic["adaptive_timeouts"] is True
    assert 1 <= automatic["max_concurrent_searches"] <= 8
    assert 1.0 <= automatic["first_result_grace"] <= 4.0
    assert client.get("/system/status").status_code == 200


def test_ranking_is_independent_of_engine_origin() -> None:
    base = {
        "name": "Movie 2160p HDR HEVC",
        "url": "https://cdn.example/a.mp4",
        "behaviorHints": {"filename": "Movie.2160p.HDR.HEVC.mkv"},
    }
    first = {**base, "behaviorHints": {**base["behaviorHints"], "dowflowEngine": "comet"}}
    second = {
        **base,
        "url": "https://cdn.example/b.mp4",
        "behaviorHints": {**base["behaviorHints"], "dowflowEngine": "loostream"},
    }
    ranked = rank_streams(
        [first, second],
        PreferencesConfig(),
        engine_priorities={"comet": 100, "loostream": 1},
        latency_ms={"comet": 0, "loostream": 0},
    )
    assert ranked[0]["behaviorHints"]["dowflowScore"] == ranked[1]["behaviorHints"]["dowflowScore"]


def test_confirmed_file_index_outranks_a_guessed_one() -> None:
    base = {
        "name": "Movie 1080p",
        "url": "https://cdn.example/movie.mp4",
        "behaviorHints": {"filename": "Movie.1080p.mkv", "dowflowEngine": "comet"},
    }
    confirmed = {
        **base,
        "behaviorHints": {
            **base["behaviorHints"],
            "dowflowFileIdxConfirmed": True,
        },
    }
    guessed = {
        **base,
        "url": "https://cdn.example/movie-guessed.mp4",
        "behaviorHints": {
            **base["behaviorHints"],
            "dowflowFileIdxConfirmed": False,
        },
    }

    ranked = rank_streams([guessed, confirmed], PreferencesConfig())

    assert ranked[0]["behaviorHints"]["dowflowFileIdxConfirmed"] is True
    assert ranked[0]["behaviorHints"]["dowflowScore"] > ranked[1]["behaviorHints"]["dowflowScore"]


def test_filters_apply_only_when_metadata_is_known() -> None:
    preferences = PreferencesConfig(
        min_resolution="1080p",
        excluded_qualities=("480p",),
        max_size_gb=10,
    )
    streams = [
        {"name": "720p", "url": "https://cdn.example/720.mp4"},
        {"name": "1080p", "url": "https://cdn.example/1080.mp4"},
        {"name": "Unknown", "url": "https://cdn.example/unknown.mp4"},
        {"name": "4K", "url": "https://cdn.example/4k.mp4", "behaviorHints": {"filename": "x.2160p.mkv"}},
    ]
    filtered = filter_streams(streams, preferences)
    names = [stream["name"] for stream in filtered]
    assert "720p" not in names
    assert "1080p" in names
    assert "Unknown" in names  # unknown resolution is not silently discarded
    assert "4K" in names


def test_result_cache_bypasses_temporary_urls() -> None:
    cache = ResultCache(max_entries=4, ttl=60)
    stream = {"name": "temporary", "url": "https://cdn.example/expiring.mp4"}
    accepted = cache.set(
        "key",
        {"streams": [stream]},
        streams=[stream],
        stable_only=True,
        url_ttl=10,
    )
    assert accepted is False
    assert cache.get("key") is None
    assert cache.status()["url_bypasses"] == 1

    stable = {"name": "stable", "infoHash": "ABC", "fileIdx": 0}
    assert cache.set(
        "stable-key",
        {"streams": [stable]},
        streams=[stable],
        stable_only=True,
        url_ttl=10,
    )
    assert cache.get("stable-key") is not None


def test_availability_tracker_scores_without_claiming_playback() -> None:
    tracker = AvailabilityTracker(8)
    stream = {"name": "x", "infoHash": "ABC"}
    tracker.record_streams("comet", [stream], 250)
    assert tracker.score("comet", stream) > 0.5
    tracker.record_failure("comet", "timeout")
    status = tracker.status()
    assert status["engines"]["comet"]["failures"] == 1


def test_unified_url_only_results_are_not_cached_by_default() -> None:
    class FakeEngine:
        engine_id = "fake"
        label = "Fake"
        enabled = True
        priority = 50
        timeout = 5

        def __init__(self) -> None:
            self.calls = 0

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str):
            self.calls += 1
            return normalize_streams(
                [{"name": "URL only", "url": "https://cdn.example/temp.mp4"}],
                engine=self.engine_id,
                label=self.label,
            )

    async def scenario() -> None:
        registry = EngineRegistry({"fake": FakeEngine()})
        unified = UnifiedSearch(
            registry,
            PreferencesConfig(cache_enabled=True, cache_ttl=60, cache_stable_only=True),
        )
        first = await unified.search("movie", "tt-url")
        second = await unified.search("movie", "tt-url")
        assert first["meta"]["cache_hit"] is False
        assert second["meta"]["cache_hit"] is False
        assert unified.cache_status()["url_bypasses"] >= 1

    asyncio.run(scenario())


def test_first_result_grace_returns_a_partial_answer() -> None:
    class Engine:
        def __init__(self, engine_id: str, delay: float):
            self.engine_id = engine_id
            self.label = engine_id
            self.enabled = True
            self.priority = 50
            self.timeout = 3
            self.delay = delay

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str):
            await asyncio.sleep(self.delay)
            return [{"name": self.engine_id, "url": f"https://cdn.example/{self.engine_id}.mp4"}]

    async def scenario() -> dict:
        registry = EngineRegistry(
            {"fast": Engine("fast", 0.02), "slow": Engine("slow", 0.5)}
        )
        preferences = PreferencesConfig(overall_timeout=3.0)
        performance = AdaptivePerformance(first_result_grace=0.1, engine_retries=0)
        return await UnifiedSearch(
            registry, preferences, performance=performance
        ).search("movie", "tt-grace")

    result = asyncio.run(scenario())
    assert len(result["streams"]) == 1
    assert result["meta"]["partial"] is True
    assert any(error["kind"] == "first_result_grace" for error in result["meta"]["errors"])


def test_automatic_performance_is_bounded_and_learns(monkeypatch) -> None:
    monkeypatch.setattr(
        "dowflow_extension.core.performance._available_cpus", lambda: 8
    )
    performance = AdaptivePerformance()
    assert performance.adaptive_timeouts is True
    assert performance.availability_history_size == 128
    assert 1 <= performance.concurrency(1) <= 8
    assert 1 <= performance.concurrency(64) <= 8

    initial_grace = performance.first_result_grace("balanced")
    assert 1.0 <= initial_grace <= 4.0
    performance.record({"first_result_ms": 2500, "engines": {}, "errors": []})
    assert performance.first_result_grace("balanced") > initial_grace
    assert performance.first_result_grace("fast") == 0.75
    assert performance.first_result_grace("complete") == 0.0

    assert performance.retries_for("new") == 0
    performance.record(
        {
            "engines": {"new": {"online": False, "error_kind": "network"}},
            "errors": [{"kind": "network"}],
        }
    )
    assert performance.retries_for("new") == 1
    performance.record({"engines": {"new": {"online": True}}, "errors": []})
    assert performance.retries_for("new") == 0

    concurrency = performance.concurrency(4)
    performance.record(
        {
            "engines": {"new": {"online": False, "error_kind": "timeout"}},
            "errors": [{"kind": "timeout"}],
        }
    )
    assert performance.concurrency(4) < concurrency
    performance.reset()
    assert performance.concurrency(4) == concurrency


def test_deterministic_http_404_is_not_retried() -> None:
    class NotFoundEngine:
        engine_id = "not-found"
        label = "Not found"
        enabled = True
        priority = 50
        timeout = 2
        calls = 0

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str):
            self.calls += 1
            raise EngineError("introuvable", kind="http", status=404)

    async def scenario() -> int:
        engine = NotFoundEngine()
        registry = EngineRegistry({engine.engine_id: engine})
        performance = AdaptivePerformance(engine_retries=1)
        unified = UnifiedSearch(
            registry, PreferencesConfig(), performance=performance
        )
        await unified.search("movie", "tt-404-a")
        await unified.search("movie", "tt-404-b")
        return engine.calls

    assert asyncio.run(scenario()) == 2


def test_transient_http_500_is_retried_when_allowed() -> None:
    class FlakyEngine:
        engine_id = "flaky"
        label = "Flaky"
        enabled = True
        priority = 50
        timeout = 2

        def __init__(self) -> None:
            self.calls = 0

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str):
            self.calls += 1
            if self.calls == 1:
                raise EngineError("serveur occupé", kind="http", status=503)
            return normalize_streams(
                [{"name": "recovered", "url": "https://cdn.example/recovered.mp4"}],
                engine=self.engine_id,
                label=self.label,
            )

    async def scenario() -> tuple[int, dict]:
        engine = FlakyEngine()
        registry = EngineRegistry({engine.engine_id: engine})
        performance = AdaptivePerformance(engine_retries=1)
        result = await UnifiedSearch(
            registry, PreferencesConfig(), performance=performance
        ).search("movie", "tt-503")
        return engine.calls, result

    calls, result = asyncio.run(scenario())
    assert calls == 2
    assert len(result["streams"]) == 1


def test_service_manager_status_does_not_require_live_engines(tmp_path: Path) -> None:
    manager = ServiceManager(root=tmp_path)
    result = manager.status()
    assert set(result["services"]) == {
        "comet",
        "wastream",
        "loostream",
        "dowflow_extension",
        "keyless",
        "mediafusion",
    }
    assert all("metrics" in service for service in result["services"].values())
    cleaned = manager.cleanup_orphans()
    assert cleaned["removed"] == []


def test_a_partial_answer_is_not_cached() -> None:
    """A source still starting must not be hidden by the result cache."""

    class Engine:
        def __init__(self, engine_id: str, delay: float) -> None:
            self.engine_id = engine_id
            self.label = engine_id
            self.enabled = True
            self.priority = 50
            self.timeout = 3
            self.delay = delay

        def supports(self, media_type: str) -> bool:
            return True

        async def fetch_streams(self, media_type: str, item_id: str):
            await asyncio.sleep(self.delay)
            return [
                {
                    "name": self.engine_id,
                    "infoHash": "a" * 40,
                    "fileIdx": 0,
                }
            ]

    async def scenario():
        registry = EngineRegistry(
            {"fast": Engine("fast", 0.02), "slow": Engine("slow", 0.5)}
        )
        preferences = PreferencesConfig(
            cache_enabled=True,
            cache_ttl=60,
            cache_stable_only=True,
            overall_timeout=3.0,
        )
        performance = AdaptivePerformance(first_result_grace=0.1, engine_retries=0)
        unified = UnifiedSearch(registry, preferences, performance=performance)
        first = await unified.search("movie", "tt-partial-cache")
        second = await unified.search("movie", "tt-partial-cache")
        return first, second, unified

    first, second, unified = asyncio.run(scenario())
    assert first["meta"]["partial"] is True
    assert second["meta"]["cache_hit"] is False
    assert unified.cache_status()["entries"] == 0
