"""UX & Performance 3.0 regression tests.

Covers the measured latency fixes (parallel cached service probes, pooled HTTP
clients), the configuration page navigation, the quality and language
preferences and the WAStream/LooStream configuration helpers.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import _bootstrap  # noqa: F401
from fastapi.testclient import TestClient

from dowflow_extension.app import QUALITY_CHOICES, create_app
from dowflow_extension.core.ranking import extract_features, rank_streams
from dowflow_extension.delivery import QUALITY_RESOLUTIONS, PreferencesConfig
from dowflow_extension.engines.setup import (
    build_loostream_config,
    build_loostream_url,
    decode_loostream_url,
    ensure_wastream_env,
    loostream_url_issues,
    parse_wastream_url,
    wastream_env_status,
)
from dowflow_extension.service_manager import ServiceManager
from dowflow_extension.settings import Settings

OWN_ORIGIN = {"Origin": "http://127.0.0.1:8090"}


def _app(tmp_path: Path) -> TestClient:
    config_path = tmp_path / "config.json"
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        secret=b"test-secret" * 4,
        config_path=config_path,
    )
    return TestClient(create_app(settings, config_path=config_path))


def test_installer_patches_loostream_keyless(tmp_path: Path) -> None:
    from dowflow_extension.installer import _patch_loostream_keyless

    source = tmp_path / "src" / "index.ts"
    source.parent.mkdir()
    source.write_text(
        "function getTmdbInfo() {\n"
        "  if (!tmdbKey) {\n"
        "    console.error('[TMDB] No API key configured!');\n"
        "    return null;\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    _patch_loostream_keyless(tmp_path)
    patched = source.read_text(encoding="utf-8")
    assert "repli Cinemeta (mode keyless)" in patched
    assert "No API key configured!" not in patched
    _patch_loostream_keyless(tmp_path)
    assert patched == source.read_text(encoding="utf-8")


def test_loostream_url_roundtrip_and_diagnostics() -> None:
    complete = build_loostream_config(
        pseudo="DowFlow",
        tmdb_api_key="0123456789abcdef",
        proxy_mode="direct",
        quality="1080p",
    )
    url = build_loostream_url("http://127.0.0.1:7002", complete)
    assert url.startswith("http://127.0.0.1:7002/")
    assert " " not in url
    decoded = decode_loostream_url(url)
    assert decoded["pseudo"] == "DowFlow"
    assert decoded["tmdbKey"] == "***"
    assert loostream_url_issues(url) == []

    keyless = build_loostream_url(
        "http://127.0.0.1:7002",
        build_loostream_config(pseudo="DowFlow", tmdb_api_key=""),
    )
    assert loostream_url_issues(keyless) == []

    bare = loostream_url_issues("http://127.0.0.1:7002")
    assert any("Pseudo" in issue for issue in bare)


def test_wastream_url_and_environment(tmp_path: Path) -> None:
    parsed = parse_wastream_url("http://127.0.0.1:7000/uuid/secret/manifest.json")
    assert parsed["prefixed"] is True
    assert parsed["uuid"] == "uuid"
    assert parsed["base"] == "http://127.0.0.1:7000"
    assert parse_wastream_url("http://127.0.0.1:7000")["prefixed"] is False

    directory = tmp_path / "wastream"
    directory.mkdir()
    first = ensure_wastream_env(directory)
    assert first["secret_present"] is True
    secret = (directory / ".env").read_text(encoding="utf-8")
    assert "SECRET_KEY=" in secret
    # A second call must not rotate the key (that would invalidate every user).
    second = ensure_wastream_env(directory)
    assert second["secret_created"] is False
    assert (directory / ".env").read_text(encoding="utf-8") == secret
    assert wastream_env_status(directory)["secret_present"] is True


def test_service_probes_are_parallel_and_cached(monkeypatch, tmp_path: Path) -> None:
    manager = ServiceManager(tmp_path)
    calls: list[str] = []

    def slow_probe(spec):
        calls.append(spec.name)
        time.sleep(0.15)
        return {"running": False, "port_open": False}

    monkeypatch.setattr(manager, "_probe", slow_probe)
    started = time.perf_counter()
    snapshot = manager.status(fresh=True)
    elapsed = time.perf_counter() - started
    assert len(calls) == 6
    assert len(snapshot["services"]) == 6
    # Serial probing would need at least 0.90 s for six 0.15 s probes.
    assert elapsed < 0.7

    calls.clear()
    started = time.perf_counter()
    manager.status()
    assert time.perf_counter() - started < 0.05
    assert calls == []

    manager.invalidate()
    manager.status()
    assert len(calls) == 6


def test_configuration_page_exposes_quality_and_language_preferences_only(
    tmp_path: Path,
) -> None:
    client = _app(tmp_path)
    page = client.get("/configure")
    assert page.status_code == 200
    html = page.text
    assert 'id="close-config"' in html
    assert "← Stremio" not in html
    assert "Tableau de bord" not in html
    assert "Addon local" not in html
    assert "Tester tous les moteurs" not in html
    # The manual engine configuration is gone: the central key panels below
    # fill the compatible engines automatically.
    assert 'id="engines-card"' not in html
    assert "Configuration Comet" not in html
    assert "Configuration WAStream" not in html
    assert "Configuration LooStream" not in html
    assert "Configuration MediaFusion" not in html
    assert "engine-row-comet" not in html
    assert 'id="comet_enabled"' not in html
    assert 'id="wastream_url"' not in html
    assert 'id="loostream_url"' not in html
    assert 'id="mediafusion_url"' not in html
    assert "Source Manager DMM" not in html
    assert 'href="/sources"' in html
    # Search preferences keep the quality selector and both language panels.
    assert "<summary>Recherche et qualité</summary>" in html
    assert 'id="preferred_quality"' in html
    for quality, _label in QUALITY_CHOICES:
        assert f'<option value="{quality}"' in html
    assert '<option value="auto" selected>' in html
    assert 'data-language-picker="audio"' in html
    assert 'data-language-picker="subtitles"' in html
    assert 'id="preferred_audio_languages"' in html
    assert 'id="preferred_subtitles"' in html
    assert 'data-language-input="preferred_audio_languages"' in html
    assert 'data-language-input="preferred_subtitles"' in html
    # The picker must read its hidden field from that explicit mapping: a
    # suffix-based guess (`preferred_audio`) silently lost the saved audio
    # preferences and saved an empty list.
    assert 'languageInput(kind)' in html
    assert "'preferred_' + kind" not in html
    for old_setting in (
        "search_profile",
        "max_results",
        "overall_timeout",
        "prefer_hdr",
        "prefer_dolby_vision",
        "prefer_hevc",
        "cache_enabled",
        "cache_ttl",
        "cache_max_entries",
        "min_resolution",
        "excluded_qualities",
        "max_size_gb",
    ):
        assert old_setting not in html
    assert "#/addons" in html
    assert 'window.confirm("Supprimer l\'indexeur « "' in html
    assert "confirm('Supprimer l'indexeur" not in html
    assert "beforeunload" in html
    # No autosave: the page only posts from the explicit save button.
    assert "sessionStorage" in html


def test_search_preferences_round_trip_through_the_simplified_form(
    tmp_path: Path,
) -> None:
    client = _app(tmp_path)
    response = client.post(
        "/api/config",
        json={
            "preferences": {
                "preferred_quality": "1080p",
                "preferred_audio_languages": ["ja", "fr"],
                "preferred_subtitles": ["fr"],
            }
        },
        headers=OWN_ORIGIN,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["preferences"]["preferred_audio_languages"] == ["ja", "fr"]
    assert data["preferences"]["preferred_subtitles"] == ["fr"]
    assert data["preferences"]["preferred_quality"] == "1080p"
    page = client.get("/configure").text
    assert '<option value="1080p" selected>' in page
    assert 'value="ja,fr"' in page
    assert 'value="fr"' in page
    assert 'value="ja" checked' in page
    assert 'value="fr" checked' in page

    # 360p is an accepted legacy value: it must stay selectable instead of
    # being shown as "Automatique" and overwritten on the next save.
    legacy = client.post(
        "/api/config",
        json={"preferences": {"preferred_quality": "360p"}},
        headers=OWN_ORIGIN,
    )
    assert legacy.status_code == 200
    assert legacy.json()["preferences"]["preferred_quality"] == "360p"
    assert '<option value="360p" selected>' in client.get("/configure").text


def test_preferred_quality_ranks_its_own_resolution_first() -> None:
    resolutions = tuple(QUALITY_RESOLUTIONS)
    streams = [
        {
            "name": f"DowFlow · Test · {resolution}",
            "url": f"https://cdn.example/{resolution}.mp4",
        }
        for resolution in resolutions
    ]
    # A decorated 4K stream must not override an explicitly chosen quality.
    streams.append(
        {
            "name": "DowFlow · Test · 2160p Dolby Vision HDR HEVC",
            "url": "https://cdn.example/2160p-dv.mp4",
            "behaviorHints": {"filename": "Movie.2160p.DV.HDR.HEVC.mkv"},
        }
    )
    for preferred in resolutions:
        ranked = rank_streams(streams, PreferencesConfig(preferred_quality=preferred))
        assert preferred in ranked[0]["name"]


def test_addon_install_writes_and_reports_the_profile(tmp_path: Path, monkeypatch) -> None:
    from dowflow_extension import install as install_module

    profile_path = tmp_path / "film-library.json"
    profile_path.write_text(json.dumps({"profile": {"addons": []}}), encoding="utf-8")
    manifest = {
        "id": install_module.ADDON_ID,
        "name": "DowFlow Ultimate",
        "resources": ["stream"],
        "types": ["movie", "series"],
        "idPrefixes": ["tt"],
    }

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return manifest

    monkeypatch.setattr(install_module.httpx, "get", lambda *args, **kwargs: _Response())
    url = "http://127.0.0.1:8090/manifest.json"

    assert install_module.addon_state(profile_path, url)["installed"] is False

    install_module.install(profile_path, url, keep_comet=True)
    state = install_module.addon_state(profile_path, url)
    assert state["installed"] is True
    assert state["url"] == url
    assert state["url_matches"] is True
    assert json.loads(profile_path.read_text(encoding="utf-8"))["profile"]["addons"]


def test_unconfigured_engines_are_reported_without_network() -> None:
    from dowflow_extension.delivery.config import EngineConfig, EnginesConfig
    from dowflow_extension.engines.registry import build_registry

    registry = build_registry(
        EnginesConfig(
            wastream=EngineConfig(enabled=True, url="http://127.0.0.1:7000"),
            loostream=EngineConfig(enabled=True, url="http://127.0.0.1:7002"),
        )
    )
    wastream = asyncio.run(registry.get("wastream").health())
    assert wastream["configured"] is False
    assert wastream["error_kind"] == "unconfigured"
    assert "non configuré" in wastream["message"]
    assert wastream["message"] != "WAStream: injoignable"

    loostream = asyncio.run(registry.get("loostream").health())
    assert loostream["configured"] is False
    assert loostream["error_kind"] == "unconfigured"
    assert "non configuré" in loostream["message"]


def test_loostream_without_tmdb_key_is_configured() -> None:
    from dowflow_extension.delivery.config import EngineConfig, EnginesConfig
    from dowflow_extension.engines.registry import build_registry
    from dowflow_extension.engines.setup import (
        build_loostream_config,
        build_loostream_url,
        loostream_url_issues,
    )

    config = build_loostream_config(pseudo="DowFlow", tmdb_api_key="")
    url = build_loostream_url("http://127.0.0.1:7002", config)
    assert loostream_url_issues(url) == []
    registry = build_registry(EnginesConfig(loostream=EngineConfig(enabled=True, url=url)))
    assert registry.get("loostream").configured is True


def test_central_tmdb_key_rebuilds_the_loostream_url() -> None:
    from dowflow_extension.delivery.config import (
        EngineConfig,
        EnginesConfig,
        ExtensionConfig,
        IntegrationsConfig,
        apply_central_credentials,
    )
    from dowflow_extension.engines.registry import build_registry
    from dowflow_extension.engines.setup import (
        build_loostream_config,
        build_loostream_url,
        decode_loostream_url,
        loostream_url_issues,
    )

    old_url = build_loostream_url(
        "http://127.0.0.1:7002",
        build_loostream_config(pseudo="DowFlow", tmdb_api_key="old-key"),
    )
    config = ExtensionConfig(
        integrations=IntegrationsConfig(
            tmdb_enabled=True,
            tmdb_api_key="central-key",
        ),
        engines=EnginesConfig(
            loostream=EngineConfig(enabled=True, url=old_url),
        ),
    )
    runtime = apply_central_credentials(config)
    assert runtime.engines.loostream.tmdb_api_key == "central-key"
    engine = build_registry(runtime.engines).get("loostream")
    assert engine.base_url != old_url
    assert decode_loostream_url(engine.base_url)["pseudo"] == "DowFlow"
    assert loostream_url_issues(engine.base_url) == []


def test_mediafusion_local_without_docker_is_unconfigured(monkeypatch) -> None:
    from dowflow_extension.delivery.config import EngineConfig
    from dowflow_extension.engines import adapters

    monkeypatch.setattr(adapters.shutil, "which", lambda name: None)
    local = adapters.MediaFusionEngine(
        EngineConfig(enabled=True, url="http://127.0.0.1:8010")
    )
    assert local.configured is False
    assert "Docker" in local.configuration_hint
    state = asyncio.run(local.health())
    assert state["error_kind"] == "unconfigured"
    assert "Docker" in state["configuration_hint"]

    # A disabled engine keeps its own state: it must not be reported as a
    # Docker problem and must not trigger the availability check.
    disabled = adapters.MediaFusionEngine(
        EngineConfig(enabled=False, url="http://127.0.0.1:8010")
    )
    assert disabled._local_without_docker is False
    assert asyncio.run(disabled.health())["message"] == "désactivé"

    # A remote MediaFusion manifest does not need a local Docker engine.
    remote = adapters.MediaFusionEngine(
        EngineConfig(enabled=True, url="https://mediafusion.example/secret")
    )
    assert remote.configured is True


def test_engines_api_and_origin_guard(tmp_path: Path) -> None:
    client = _app(tmp_path)
    status = client.get("/api/engines")
    assert status.status_code == 200
    payload = status.json()
    assert {engine["id"] for engine in payload["engines"]} == {
        "comet",
        "wastream",
        "loostream",
        "keyless",
        "mediafusion",
        "local_sources",
    }
    for engine in payload["engines"]:
        assert "last_error" in engine
        assert "last_latency_ms" in engine
    assert "loostream_issues" in payload

    forbidden = client.post(
        "/api/engines/test",
        headers={"Origin": "http://evil.example"},
        json={"media_type": "movie", "item_id": "tt0012349"},
    )
    assert forbidden.status_code == 403


def test_rank_streams_features_cache_is_equivalent() -> None:
    from dowflow_extension.engines.normalize import normalize_streams

    raw = [
        {
            "name": "Comet 1080p HEVC HDR VF",
            "title": "Movie.1080p.mkv 4 GB",
            "infoHash": "ABC",
            "behaviorHints": {"filename": "Movie.1080p.mkv", "videoSize": 4 * 1024**3},
        },
        {
            "name": "Comet 4K",
            "title": "Movie.2160p.mkv 20 GB",
            "url": "https://cdn.example/a.mp4",
            "behaviorHints": {"videoSize": 20 * 1024**3},
        },
    ]
    streams = normalize_streams(raw, engine="comet", label="Comet", max_streams=10)
    preferences = PreferencesConfig()
    first = rank_streams(streams, preferences)
    cache = {id(stream): extract_features(stream) for stream in streams}
    second = rank_streams(streams, preferences, features_map=cache)
    assert [item["behaviorHints"]["dowflowScore"] for item in first] == [
        item["behaviorHints"]["dowflowScore"] for item in second
    ]
