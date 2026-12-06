"""UX & Performance 3.0 regression tests.

Covers the measured latency fixes (parallel cached service probes, pooled HTTP
clients), the configuration page navigation, the engine section and the real
WAStream/LooStream configuration helpers.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import _bootstrap  # noqa: F401
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core.ranking import extract_features, rank_streams
from dowflow_extension.delivery import PreferencesConfig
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


def test_configuration_page_exposes_navigation_and_engines(tmp_path: Path) -> None:
    client = _app(tmp_path)
    page = client.get("/configure")
    assert page.status_code == 200
    html = page.text
    assert 'id="close-config"' in html
    assert "← Stremio" not in html
    assert "Tableau de bord" not in html
    assert "Addon local" not in html
    assert "Tester tous les moteurs" not in html
    assert "Configuration WAStream" in html
    assert "Configuration MediaFusion" in html
    assert "Configuration LooStream" in html
    assert "engine-row-comet" in html
    assert "engine-row-wastream" in html
    form_start = html.index('id="config-form"')
    form_end = html.index("</form>", form_start)
    for engine in ("comet", "wastream", "loostream", "keyless", "mediafusion"):
        position = html.index(f"id='{engine}_enabled'")
        assert form_start < position < form_end
    # Every block can be collapsed, including Engines and the search settings.
    assert '<details class="card" id="engines-card" open>' in html
    assert "<summary>Recherche et qualité</summary>" in html
    assert "#/addons" in html
    assert 'window.confirm("Supprimer l\'indexeur « "' in html
    assert "confirm('Supprimer l'indexeur" not in html
    assert "beforeunload" in html
    # No autosave: the page only posts from the explicit save button.
    assert "sessionStorage" in html


def test_remote_mediafusion_does_not_show_the_local_docker_warning(
    tmp_path: Path,
) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "engines": {
                    "mediafusion": {
                        "enabled": True,
                        "url": "https://mediafusion.invalid/secret",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    client = _app(tmp_path)
    html = client.get("/configure").text
    assert "Docker Desktop n'est pas installé sur ce PC" not in html
    assert "data-restart='mediafusion'" not in html


def test_engine_activation_flags_round_trip_through_the_config_form(tmp_path: Path) -> None:
    client = _app(tmp_path)
    response = client.post(
        "/api/config",
        json={
            "engines": {
                "keyless": {"enabled": False},
                "mediafusion": {"enabled": True},
            }
        },
        headers=OWN_ORIGIN,
    )
    assert response.status_code == 200
    page = client.get("/configure").text
    assert "id='keyless_enabled' checked" not in page
    assert "id='mediafusion_enabled' checked" in page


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


def test_engine_panels_offer_start_for_stopped_services() -> None:
    from dowflow_extension.app import _engine_panels

    statuses = {
        "comet": {"enabled": True, "online": True, "message": "en ligne", "url": "http://127.0.0.1:8000"},
        "wastream": {"enabled": True, "online": False, "message": "injoignable", "url": "http://127.0.0.1:7000"},
        "loostream": {"enabled": True, "online": False, "message": "injoignable", "url": "http://127.0.0.1:7002"},
        "keyless": {"enabled": True, "online": False, "message": "injoignable", "url": "http://127.0.0.1:7010"},
        "mediafusion": {"enabled": True, "online": False, "message": "injoignable", "url": "http://127.0.0.1:8010"},
    }
    services = {
        "comet": {"running": True, "owned": True},
        "wastream": {"running": False, "owned": False},
        "loostream": {"running": False, "owned": False},
        "keyless": {"running": False, "owned": False},
        "mediafusion": {"running": False, "owned": False},
    }
    panels = _engine_panels(statuses, services, {})
    actions = "".join(panel["actions"] for panel in panels.values())
    assert actions.count("Démarrer</button>") == 4
    assert "disabled" not in actions
    assert "state-mediafusion" in panels["mediafusion"]["summary"]

    services["comet"] = {"running": True, "owned": False}
    panels = _engine_panels(statuses, services, {})
    actions = "".join(panel["actions"] for panel in panels.values())
    assert actions.count("disabled") == 1

    services["mediafusion"] = {"running": False, "owned": False, "available": False}
    panels = _engine_panels(statuses, services, {})
    mediafusion_actions = panels["mediafusion"]["actions"]
    assert "mediafusion_enabled" in mediafusion_actions
    assert "disabled" in mediafusion_actions
    assert "Docker" in mediafusion_actions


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


def test_loostream_setup_accepts_missing_tmdb_key(tmp_path: Path) -> None:
    client = _app(tmp_path)
    response = client.post(
        "/api/engines/setup",
        headers=OWN_ORIGIN,
        json={"engine": "loostream", "pseudo": "DowFlow", "proxy_mode": "direct"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["issues"] == []
    assert "pseudo" in payload["message"].lower()
    assert "/" in payload["url"].split("127.0.0.1:7002", 1)[1]
    assert payload["decoded"]["pseudo"] == "DowFlow"

    config = client.get("/api/config").json()
    assert config["engines"]["loostream"]["pseudo"] == "DowFlow"
    assert config["engines"]["loostream"]["proxy_mode"] == "direct"


def test_wastream_setup_requires_debrid_credentials(tmp_path: Path) -> None:
    client = _app(tmp_path)
    response = client.post(
        "/api/engines/setup",
        headers=OWN_ORIGIN,
        json={"engine": "wastream", "source_url": "", "debrid_service": "alldebrid"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert any("débrideur" in issue for issue in payload["issues"])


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
