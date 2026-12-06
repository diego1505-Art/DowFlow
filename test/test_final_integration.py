"""Final Integration & Quality checks: profiles, persistent reliability, process proof."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import _bootstrap  # noqa: F401
from fastapi.testclient import TestClient

import film_service
from dowflow_extension.app import create_app
from dowflow_extension.core.performance import AdaptivePerformance
from dowflow_extension.core.reliability import ReliabilityStore
from dowflow_extension.core.unified import UnifiedSearch
from dowflow_extension.delivery.config import ExtensionConfig, PreferencesConfig
from dowflow_extension.engines.normalize import dedup_key
from dowflow_extension.engines.registry import EngineRegistry
from dowflow_extension.service_manager import ServiceManager
from dowflow_extension.settings import Settings


class _Engine:
    def __init__(self, engine_id: str, delay: float):
        self.engine_id = engine_id
        self.label = engine_id
        self.enabled = True
        self.priority = 50
        self.timeout = 3.0
        self.delay = delay

    def supports(self, media_type: str) -> bool:
        return True

    async def fetch_streams(self, media_type: str, item_id: str):
        await asyncio.sleep(self.delay)
        return [{"name": self.engine_id, "url": f"https://cdn.example/{self.engine_id}.mp4"}]


def test_profiles_resolve_to_effective_windows() -> None:
    registry = EngineRegistry({"slow": _Engine("slow", 0.01)})
    fast = PreferencesConfig(search_profile="fast")
    fast_search = UnifiedSearch(registry, fast)
    assert fast_search.resolved_profile()["first_result_grace"] == 0.75

    complete = PreferencesConfig(search_profile="complete", overall_timeout=5.0)
    complete_search = UnifiedSearch(registry, complete)
    resolved = complete_search.resolved_profile()
    assert resolved["first_result_grace"] == 0.0
    assert resolved["overall_timeout"] >= 5.0


def test_complete_profile_waits_for_all_active_engines() -> None:
    async def scenario() -> dict:
        registry = EngineRegistry(
            {"fast": _Engine("fast", 0.01), "slow": _Engine("slow", 0.4)}
        )
        preferences = PreferencesConfig(search_profile="complete", overall_timeout=0.1)
        performance = AdaptivePerformance(engine_retries=0)
        return await UnifiedSearch(
            registry, preferences, performance=performance
        ).search("movie", "tt-all")

    result = asyncio.run(scenario())
    assert len(result["streams"]) == 2
    assert result["meta"]["partial"] is False


def test_fast_profile_cancels_slow_engine_after_short_grace() -> None:
    async def scenario() -> dict:
        registry = EngineRegistry(
            {"fast": _Engine("fast", 0.01), "slow": _Engine("slow", 0.8)}
        )
        preferences = PreferencesConfig(search_profile="fast", overall_timeout=3.0)
        performance = AdaptivePerformance(first_result_grace=0.05, engine_retries=0)
        return await UnifiedSearch(
            registry, preferences, performance=performance
        ).search("movie", "tt-fast")

    result = asyncio.run(scenario())
    assert len(result["streams"]) == 1
    assert result["meta"]["partial"] is True
    assert any(error["kind"] == "first_result_grace" for error in result["meta"]["errors"])


def test_reliability_survives_a_new_store_instance(tmp_path: Path) -> None:
    path = tmp_path / "reliability.db"
    stream = {"name": "stable", "infoHash": "ABC", "fileIdx": 0}
    first = ReliabilityStore(path)
    first.record_streams("comet", [stream], 120)
    first.record_failure("comet", "timeout")
    first.record_delivery("http", True, bytes_sent=1024)

    second = ReliabilityStore(path)
    status = second.status()
    assert status["engines"][0]["successes"] == 1
    assert status["engines"][0]["failures"] == 1
    assert status["deliveries"][0]["successes"] == 1
    assert second.scores([("comet", stream)])[f"comet|{dedup_key(stream)}"] > 0.5


def test_app_exposes_reliability_and_profile(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "missing.db",
        secret=b"final-integration-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=0.1,
        token_ttl=60,
        port=8090,
    )
    app = create_app(settings, config_path=tmp_path / "config.json")
    app.state.extension_config = ExtensionConfig(
        preferences=PreferencesConfig(search_profile="fast")
    )
    client = TestClient(app)
    reliability = client.get("/reliability/status")
    assert reliability.status_code == 200
    assert "engines" in reliability.json()
    page = client.get("/configure")
    assert page.status_code == 200
    assert "Langues audio préférées" in page.text
    assert "Sous-titres préférés" in page.text
    assert "Profil de recherche" not in page.text
    assert "Fiabilité persistante" not in page.text
    assert "<summary>Diagnostics</summary>" not in page.text


def test_service_manager_refuses_to_stop_an_unproven_pid(tmp_path: Path) -> None:
    manager = ServiceManager(root=tmp_path)
    state_path = tmp_path / "logs" / "dowflow-engines.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "loostream": {
                    "pid": os.getpid(),
                    "command": ["node", "dist/index.js"],
                    "image": "node.exe",
                }
            }
        ),
        encoding="utf-8",
    )
    result = manager.stop(["loostream"])
    assert result["stopped"] == []
    assert any("non vérifiée" in item for item in result["skipped"])


def test_film_service_identity_requires_the_recorded_command() -> None:
    identity = {
        "image": "python.exe",
        "cmdline": ("C:\\env\\python.exe", "-m", "dowflow_extension"),
        "create_time": 100.0,
    }
    matching = {
        "image": "python.exe",
        "command": ["C:\\env\\python.exe", "-m", "dowflow_extension"],
        "create_time": 100.5,
    }
    wrong = {
        "image": "python.exe",
        "command": ["C:\\env\\python.exe", "-m", "comet.main"],
        "create_time": 100.5,
    }
    assert film_service._state_identity_matches(matching, identity) is True
    assert film_service._state_identity_matches(wrong, identity) is False
