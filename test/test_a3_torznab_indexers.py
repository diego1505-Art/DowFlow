"""A3: user-configured Prowlarr/Jackett indexers through the existing engine."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core.unified import UnifiedSearch
from dowflow_extension.delivery.config import (
    EnginesConfig,
    ExtensionConfig,
    LocalSourcesConfig,
    PreferencesConfig,
    TorznabIndexerConfig,
    load_extension_config,
    save_extension_config,
)
from dowflow_extension.engines.base import EngineError
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.settings import Settings

HASH_A = "a" * 40
HASH_B = "b" * 40
PROWLARR_KEY = "prowlarr-secret-key"
JACKETT_KEY = "jackett-secret-key"


def run(coroutine):
    return asyncio.run(coroutine)


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


def item(info_hash: str = HASH_A, name: str = "movie.mkv") -> dict:
    return {
        "info_hash": info_hash,
        "name": name,
        "source": "torznab",
        "seeders": 12,
        "size": 2 * 1024**3,
        "resolution": "1080p",
        "quality": "WEB-DL",
        "codec": "h264",
        "languages": ["fr", "en"],
        "hdr": [],
        "seasons": [],
        "episodes": [],
        "is_cached": False,
        "files": [],
    }


def indexer(
    indexer_id: str,
    name: str,
    provider: str,
    url: str,
    key: str,
    *,
    enabled: bool = True,
    categories: tuple[int, ...] = (2000, 5000),
    timeout: float = 10.0,
) -> TorznabIndexerConfig:
    return TorznabIndexerConfig(
        id=indexer_id,
        name=name,
        provider=provider,
        url=url,
        api_key=key,
        enabled=enabled,
        categories=categories,
        timeout=timeout,
    )


class FakeBroker:
    """Runs the worker contract: one report per endpoint, isolated failures."""

    def __init__(self, results: dict[str, object] | None = None):
        self.results = results or {}
        self.calls: list[dict] = []
        self.available = True

    async def request(self, payload, *, timeout=None):
        self.calls.append(dict(payload))
        reports = []
        streams = []
        for endpoint in payload.get("endpoints") or [payload.get("endpoint")]:
            result = self.results.get(endpoint.get("id"), [])
            if isinstance(result, dict):
                report = {
                    "id": endpoint["id"],
                    "name": endpoint["name"],
                    "streams": int(result.get("streams", 0)),
                    "kind": result.get("kind", "invalid_response"),
                    "http_status": result.get("http_status"),
                    "message": result.get("message", ""),
                }
            elif isinstance(result, Exception):
                raise result
            else:
                reports.append(
                    {
                        "id": endpoint["id"],
                        "name": endpoint["name"],
                        "streams": len(result),
                        "kind": "ok" if result else "empty",
                    }
                )
                streams.extend(result)
                continue
            reports.append(report)
        return {"ok": True, "streams": streams, "indexers": reports}

    async def aclose(self):
        pass

    def status(self):
        return {"state": "running", "pid": 4242}


def engine(config: LocalSourcesConfig, broker: FakeBroker) -> LocalSourceEngine:
    return LocalSourceEngine(config, broker=broker, metadata_resolver=resolver)


def multi_config() -> LocalSourcesConfig:
    return LocalSourcesConfig(
        enabled=True,
        torznab_indexers=(
            indexer(
                "prowlarr",
                "Prowlarr",
                "prowlarr",
                "http://127.0.0.1:9696/1/api",
                PROWLARR_KEY,
                categories=(2000,),
            ),
            indexer(
                "jackett",
                "Jackett",
                "jackett",
                "http://127.0.0.1:9117/api/v2.0/indexers/all/results/torznab/api",
                JACKETT_KEY,
                categories=(5000,),
            ),
        ),
    )


def test_configuration_persists_multiple_indexers_and_splits_keys(tmp_path: Path) -> None:
    path = tmp_path / "dowflow-extension.json"
    config = ExtensionConfig(
        engines=EnginesConfig(local_sources=multi_config())
    )
    save_extension_config(config, path)

    raw = json.loads(path.read_text(encoding="utf-8"))
    saved = raw["engines"]["local_sources"]["torznab_indexers"]
    assert [entry["id"] for entry in saved] == ["prowlarr", "jackett"]
    assert all("apikey=" not in entry["url"] for entry in saved)
    assert saved[0]["api_key"] == PROWLARR_KEY

    loaded = load_extension_config(path)
    local = loaded.engines.local_sources
    assert [entry.id for entry in local.effective_torznab_indexers] == [
        "prowlarr",
        "jackett",
    ]
    assert local.effective_torznab_indexers[0].endpoint_url().endswith(
        f"apikey={PROWLARR_KEY}"
    )
    public = json.dumps(loaded.public_dict())
    assert PROWLARR_KEY not in public
    assert JACKETT_KEY not in public


def test_embedded_api_key_is_moved_out_of_the_stored_url() -> None:
    parsed = TorznabIndexerConfig.from_mapping(
        {
            "name": "Prowlarr",
            "url": "http://127.0.0.1:9696/1/api?apikey=secret&t=search",
        }
    )
    assert parsed.url == "http://127.0.0.1:9696/1/api?t=search"
    assert parsed.api_key == "secret"
    assert "secret" not in json.dumps(parsed.public_dict())
    assert parsed.endpoint_url() == "http://127.0.0.1:9696/1/api?t=search&apikey=secret"


def test_prowlarr_simulated_uses_one_multi_endpoint_request() -> None:
    broker = FakeBroker({"prowlarr": [item(HASH_A, "Prowlarr.Release.mkv")]})
    local = engine(
        multi_config(),
        broker,
    )
    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert len(broker.calls) == 1
    call = broker.calls[0]
    assert call["source"] == "torznab"
    assert [entry["id"] for entry in call["endpoints"]] == ["prowlarr", "jackett"]
    assert call["endpoints"][0]["url"].endswith(f"apikey={PROWLARR_KEY}")
    assert call["endpoints"][0]["categories"] == [2000]
    assert len(streams) == 1
    assert streams[0]["behaviorHints"]["dowflowEngine"] == "local_sources"


def test_jackett_simulated_and_same_hash_is_deduplicated() -> None:
    broker = FakeBroker(
        {
            "prowlarr": [item(HASH_A, "same.mkv")],
            "jackett": [item(HASH_A, "same.mkv")],
        }
    )
    local = engine(multi_config(), broker)
    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert len(streams) == 1
    assert streams[0]["infoHash"] == HASH_A
    assert local.source_statuses["torznab:prowlarr"]["count"] == 1
    assert local.source_statuses["torznab:jackett"]["count"] == 1


def test_one_indexer_failing_keeps_the_other_indexer_results() -> None:
    broker = FakeBroker(
        {
            "prowlarr": {"kind": "http_error", "http_status": 500, "message": "HTTP 500"},
            "jackett": [item(HASH_B, "Jackett.Release.mkv")],
        }
    )
    local = engine(multi_config(), broker)
    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert [stream["infoHash"] for stream in streams] == [HASH_B]
    assert local.source_statuses["torznab:prowlarr"]["kind"] == "http_error"
    assert local.source_statuses["torznab:prowlarr"]["http_status"] == 500
    assert local.source_statuses["torznab:jackett"]["kind"] == "ok"
    assert local.source_statuses["torznab"]["kind"] == "ok"
    assert any(
        error["source"] == "torznab:prowlarr" for error in local.source_errors
    )


def test_http_404_and_500_are_reported_per_indexer() -> None:
    broker = FakeBroker(
        {
            "prowlarr": {"kind": "http_error", "http_status": 404, "message": "HTTP 404"},
            "jackett": {"kind": "http_error", "http_status": 500, "message": "HTTP 500"},
        }
    )
    local = engine(multi_config(), broker)
    with pytest.raises(EngineError):
        run(local.fetch_streams("movie", "tt1254207"))

    assert local.source_statuses["torznab:prowlarr"]["http_status"] == 404
    assert local.source_statuses["torznab:jackett"]["http_status"] == 500
    assert local.last_error_kind == "http_error"


def test_timeout_on_one_indexer_does_not_hide_the_other() -> None:
    broker = FakeBroker(
        {
            "prowlarr": {"kind": "timeout", "message": "délai dépassé"},
            "jackett": [item(HASH_B, "healthy.mkv")],
        }
    )
    local = engine(multi_config(), broker)
    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert [stream["infoHash"] for stream in streams] == [HASH_B]
    assert local.source_statuses["torznab:prowlarr"]["kind"] == "timeout"


def test_bad_api_key_is_isolated_and_never_echoed() -> None:
    broker = FakeBroker(
        {
            "prowlarr": {
                "kind": "http_error",
                "http_status": 401,
                "message": "HTTP 401 refusé",
            },
            "jackett": [item(HASH_B, "healthy.mkv")],
        }
    )
    local = engine(multi_config(), broker)
    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert len(streams) == 1

    rendered = json.dumps(
        {
            "statuses": local.source_statuses,
            "errors": local.source_errors,
            "health": run(local.health()),
        },
        ensure_ascii=False,
    )
    assert PROWLARR_KEY not in rendered
    assert JACKETT_KEY not in rendered
    assert "401" in rendered


def test_malformed_xml_is_an_invalid_response_not_a_global_failure() -> None:
    broker = FakeBroker(
        {
            "prowlarr": {
                "kind": "invalid_response",
                "message": "réponse invalide (XML malformé)",
            },
            "jackett": [item(HASH_A, "valid.mkv")],
        }
    )
    local = engine(multi_config(), broker)
    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert [stream["infoHash"] for stream in streams] == [HASH_A]
    assert local.source_statuses["torznab:prowlarr"]["kind"] == "invalid_response"


def test_disabled_indexer_is_not_queried() -> None:
    config = LocalSourcesConfig(
        enabled=True,
        torznab_indexers=(
            indexer(
                "prowlarr",
                "Prowlarr",
                "prowlarr",
                "http://127.0.0.1:9696/1/api",
                PROWLARR_KEY,
                enabled=False,
            ),
            indexer(
                "jackett",
                "Jackett",
                "jackett",
                "http://127.0.0.1:9117/api",
                JACKETT_KEY,
            ),
        ),
    )
    broker = FakeBroker({"jackett": [item(HASH_B, "release.mkv")]})
    local = engine(config, broker)
    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert len(streams) == 1
    assert [entry["id"] for entry in broker.calls[0]["endpoints"]] == ["jackett"]
    assert local.source_statuses["torznab:prowlarr"]["kind"] == "disabled"


def test_results_go_through_the_existing_unified_pipeline() -> None:
    broker = FakeBroker(
        {
            "prowlarr": [item(HASH_A, "prowlarr.mkv")],
            "jackett": [item(HASH_A, "jackett.mkv")],
        }
    )
    local = engine(multi_config(), broker)

    class Registry:
        def __iter__(self):
            return iter([local])

        def priorities(self):
            return {"local_sources": 65}

        async def status_all(self):
            return {"local_sources": await local.health()}

    result = run(
        UnifiedSearch(
            Registry(), PreferencesConfig(max_concurrent_searches=1)
        ).search("movie", "tt1254207")
    )
    assert len(result["streams"]) == 1
    assert result["streams"][0]["infoHash"] == HASH_A
    assert result["meta"]["sources"]["torznab"]["kind"] == "ok"
    assert result["meta"]["sources"]["torznab:prowlarr"]["kind"] == "ok"
    assert result["meta"]["sources"]["torznab:jackett"]["kind"] == "ok"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "missing.db",
        secret=b"a3-test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=0.1,
        token_ttl=60,
        port=8090,
    )


def _app(tmp_path: Path):
    path = tmp_path / "config.json"
    return create_app(_settings(tmp_path), config_path=path), path


def test_api_crud_persists_and_never_returns_the_key(tmp_path: Path) -> None:
    app, path = _app(tmp_path)
    with TestClient(app) as client:
        created = client.post(
            "/api/indexers",
            json={
                "name": "Prowlarr",
                "provider": "prowlarr",
                "url": f"http://127.0.0.1:9696/1/api?apikey={PROWLARR_KEY}",
                "enabled": True,
                "categories": [2000, 5000],
                "timeout": 8,
            },
        )
        assert created.status_code == 200, created.text
        assert PROWLARR_KEY not in created.text
        indexer_id = created.json()["indexer"]["id"]
        assert indexer_id == "prowlarr"
        assert created.json()["indexer"]["api_key_configured"] is True

        listed = client.get("/api/indexers")
        assert listed.status_code == 200
        assert PROWLARR_KEY not in listed.text
        assert listed.json()["indexers"][0]["provider"] == "prowlarr"
        assert PROWLARR_KEY not in client.get("/api/config").text
        assert PROWLARR_KEY not in client.get("/health").text

        updated = client.post(
            f"/api/indexers/{indexer_id}",
            json={"name": "Prowlarr local", "timeout": 12},
        )
        assert updated.status_code == 200
        assert updated.json()["indexer"]["name"] == "Prowlarr local"
        assert PROWLARR_KEY not in updated.text

        disabled = client.post(
            f"/api/indexers/{indexer_id}/enabled", json={"enabled": False}
        )
        assert disabled.status_code == 200
        assert disabled.json()["indexer"]["enabled"] is False

        # The API key survives an update that does not repeat it.
        raw = json.loads(path.read_text(encoding="utf-8"))
        saved = raw["engines"]["local_sources"]["torznab_indexers"][0]
        assert saved["api_key"] == PROWLARR_KEY
        assert "apikey=" not in saved["url"]

    # A brand-new application instance loads the same indexers.
    reopened, _ = _app(tmp_path)
    with TestClient(reopened) as client:
        listed = client.get("/api/indexers")
        assert listed.status_code == 200
        assert listed.json()["indexers"][0]["id"] == indexer_id
        assert listed.json()["indexers"][0]["name"] == "Prowlarr local"
        assert PROWLARR_KEY not in listed.text
        deleted = client.delete(f"/api/indexers/{indexer_id}")
        assert deleted.status_code == 200
        assert client.get("/api/indexers").json()["indexers"] == []


def test_api_test_endpoint_uses_worker_diagnostic(tmp_path: Path, caplog) -> None:
    app, _path = _app(tmp_path)
    with TestClient(app) as client:
        created = client.post(
            "/api/indexers",
            json={
                "name": "Jackett",
                "provider": "jackett",
                "url": f"http://127.0.0.1:9117/api?apikey={JACKETT_KEY}",
                "enabled": True,
            },
        )
        indexer_id = created.json()["indexer"]["id"]
        local = app.state.engines.get("local_sources")

        async def fake_probe(indexer, media_type="movie", item_id="tt0012349"):
            assert JACKETT_KEY not in json.dumps(indexer.public_dict())
            return {
                "id": indexer.id,
                "label": indexer.name,
                "ok": False,
                "kind": "http_error",
                "http_status": 401,
                "count": 0,
                "latency_ms": 4,
                "message": "HTTP 401",
            }

        local.probe_indexer = fake_probe
        response = client.post(f"/api/indexers/{indexer_id}/test", json={})
        assert response.status_code == 200
        assert response.json()["result"]["http_status"] == 401
        assert JACKETT_KEY not in response.text
        assert JACKETT_KEY not in caplog.text


def test_api_exposes_the_last_indexer_diagnostic(tmp_path: Path) -> None:
    app, _path = _app(tmp_path)
    with TestClient(app) as client:
        created = client.post(
            "/api/indexers",
            json={
                "name": "Prowlarr",
                "provider": "prowlarr",
                "url": "http://127.0.0.1:9696/1/api",
                "api_key": PROWLARR_KEY,
                "enabled": True,
            },
        )
        assert created.status_code == 200
        engine = app.state.engines.get("local_sources")
        engine._broker = FakeBroker(
            {"prowlarr": [item(HASH_A, "release.mkv")]}
        )
        engine._metadata_resolver = resolver
        run(engine.fetch_streams("movie", "tt1254207"))

        listed = client.get("/api/indexers").json()["indexers"][0]
        assert listed["last_status"]["kind"] == "ok"
        assert listed["last_status"]["count"] == 1
        assert listed["last_diagnostic"] == ""
        assert PROWLARR_KEY not in json.dumps(listed)


def test_configuration_page_exposes_indexer_management(tmp_path: Path) -> None:
    app, _path = _app(tmp_path)
    with TestClient(app) as client:
        page = client.get("/configure")
        assert page.status_code == 200
        assert "Indexeurs Torznab" in page.text
        assert 'id="indexer-tbody"' in page.text
        assert "/api/indexers" in page.text
