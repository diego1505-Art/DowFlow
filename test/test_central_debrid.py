"""The shared debrid account fills empty consumers without duplicating keys."""
from __future__ import annotations

import json
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import (
    DebridConfig,
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    SourcesConfig,
    apply_central_debrid,
    load_extension_config,
    save_extension_config,
    wastream_debrid_service,
)
from dowflow_extension.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "dowflow.db",
        secret=b"test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=1.0,
        token_ttl=60,
    )


def test_provider_change_does_not_carry_the_previous_key() -> None:
    base = DebridConfig(enabled=True, provider="realdebrid", api_key="rd-key")
    switched = DebridConfig.from_mapping({"provider": "alldebrid"}, fallback=base)
    assert switched.provider == "alldebrid"
    assert switched.api_key == ""
    assert switched.public_dict()["configured"] is False

    replaced = DebridConfig.from_mapping(
        {"provider": "alldebrid", "api_key": "ad-key"}, fallback=base
    )
    assert replaced.api_key == "ad-key"


def test_debrid_config_parses_aliases_and_hides_the_key() -> None:
    config = DebridConfig.from_mapping(
        {"enabled": True, "provider": "all-debrid", "api_key": "  secret-key  "}
    )
    assert config.enabled is True
    assert config.provider == "alldebrid"
    assert config.api_key == "secret-key"
    assert config.public_dict() == {
        "enabled": True,
        "provider": "alldebrid",
        "configured": True,
    }
    assert "secret-key" not in str(config.public_dict())

    fallback = DebridConfig(enabled=True, provider="torbox", api_key="kept")
    assert DebridConfig.from_mapping({"provider": "unknown"}, fallback=fallback) == fallback
    updated = DebridConfig.from_mapping({"enabled": False}, fallback=fallback)
    assert updated.api_key == "kept"


def test_central_key_fills_sources_and_wastream_only_when_empty() -> None:
    config = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="alldebrid", api_key="central"),
        sources=SourcesConfig(),
        engines=EnginesConfig(
            wastream=EngineConfig(
                enabled=True,
                url="http://127.0.0.1:7000/abc/def",
                debrid_service="alldebrid",
            )
        ),
    )
    runtime = apply_central_debrid(config)
    # The default Source Manager provider (Real-Debrid) had no key, so the
    # central provider becomes the selected one instead of leaving a token the
    # manager never reads.
    assert runtime.sources.provider == "alldebrid"
    assert runtime.sources.alldebrid_token == "central"
    assert runtime.engines.wastream.debrid_api_key == "central"
    assert runtime.engines.wastream.debrid_service == "alldebrid"
    # The saved configuration keeps the single key: nothing was copied into it.
    assert config.sources.alldebrid_token == ""
    assert config.engines.wastream.debrid_api_key == ""

    explicit = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="alldebrid", api_key="central"),
        sources=SourcesConfig(alldebrid_token="own-token"),
        engines=EnginesConfig(
            wastream=EngineConfig(
                enabled=True,
                url="http://127.0.0.1:7000/abc/def",
                debrid_api_key="own-wastream",
            )
        ),
    )
    preserved = apply_central_debrid(explicit)
    assert preserved.sources.alldebrid_token == "own-token"
    assert preserved.engines.wastream.debrid_api_key == "own-wastream"


def test_realdebrid_reaches_sources_but_never_wastream() -> None:
    config = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="realdebrid", api_key="rd-key"),
        engines=EnginesConfig(
            wastream=EngineConfig(enabled=True, url="http://127.0.0.1:7000/abc/def")
        ),
    )
    runtime = apply_central_debrid(config)
    assert runtime.sources.realdebrid_token == "rd-key"
    assert runtime.engines.wastream.debrid_api_key == ""
    assert wastream_debrid_service("realdebrid") == ""
    assert wastream_debrid_service("1fichier") == "1fichier"
    assert wastream_debrid_service("onefichier") == "1fichier"


def test_disabled_or_empty_central_account_changes_nothing() -> None:
    off = ExtensionConfig(
        debrid=DebridConfig(enabled=False, provider="alldebrid", api_key="central")
    )
    assert apply_central_debrid(off) is off
    empty = ExtensionConfig(debrid=DebridConfig(enabled=True, provider="alldebrid"))
    assert apply_central_debrid(empty) is empty


def test_config_migration_upgrades_only_legacy_defaults(tmp_path: Path) -> None:
    path = tmp_path / "dowflow-extension.json"
    path.write_text(
        json.dumps(
            {
                "preferences": {"max_results": 120},
                "engines": {
                    "comet": {"max_results": 120},
                    "local_sources": {"max_results": 120},
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = load_extension_config(path)
    assert loaded.preferences.max_results == 200
    assert loaded.engines.comet.max_results == 200
    assert loaded.engines.local_sources.max_results == 200

    # Saving stamps the schema version, so a later explicit choice survives.
    save_extension_config(loaded, path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == 2
    saved["preferences"]["max_results"] = 120
    saved["engines"]["comet"]["max_results"] = 120
    path.write_text(json.dumps(saved), encoding="utf-8")
    current = load_extension_config(path)
    assert current.preferences.max_results == 120
    assert current.engines.comet.max_results == 120

    # A non-default legacy value is an explicit choice and must survive.
    path.write_text('{"preferences": {"max_results": 50}}', encoding="utf-8")
    assert load_extension_config(path).preferences.max_results == 50


def test_central_key_does_not_fill_an_unused_source_provider() -> None:
    config = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="alldebrid", api_key="central"),
        sources=SourcesConfig(provider="realdebrid", realdebrid_token="own-rd"),
    )
    runtime = apply_central_debrid(config)
    assert runtime.sources.provider == "realdebrid"
    assert runtime.sources.realdebrid_token == "own-rd"
    # The AllDebrid field is not read while Real-Debrid is selected, so the
    # central key must not appear as an active AllDebrid credential.
    assert runtime.sources.alldebrid_token == ""


def test_wastream_setup_normalizes_onefichier(monkeypatch) -> None:
    from dowflow_extension.engines.setup import create_wastream_user

    captured: dict = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "addon_url": "http://127.0.0.1:7000/abc/manifest.json",
                "uuid": "abc",
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json):
            captured.update(json)
            return FakeResponse()

    monkeypatch.setattr(
        "dowflow_extension.engines.setup.httpx.Client", FakeClient
    )
    result = create_wastream_user(
        "http://127.0.0.1:7000",
        password="password123",
        debrid_service="onefichier",
        debrid_api_key="fichier-key",
    )
    assert result["ok"] is True
    assert captured["config"]["debrid_services"][0]["service"] == "1fichier"


def test_config_file_keeps_one_key_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "dowflow-extension.json"
    config = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="torbox", api_key="one-copy"),
    )
    save_extension_config(config, path)
    raw = path.read_text(encoding="utf-8")
    assert raw.count("one-copy") == 1

    loaded = load_extension_config(path)
    assert loaded.debrid == DebridConfig(
        enabled=True, provider="torbox", api_key="one-copy"
    )


def test_config_api_forgets_the_key_when_the_provider_changes(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), config_path=tmp_path / "config.json")
    client = TestClient(app)

    first = client.post(
        "/api/config",
        json={
            "debrid": {
                "enabled": True,
                "provider": "realdebrid",
                "api_key": "rd-key",
            }
        },
    )
    assert first.status_code == 200

    second = client.post(
        "/api/config",
        json={"debrid": {"enabled": True, "provider": "alldebrid"}},
    )
    assert second.status_code == 200
    assert second.json()["debrid"] == {
        "enabled": True,
        "provider": "alldebrid",
        "configured": False,
    }
    assert "rd-key" not in (tmp_path / "config.json").read_text(encoding="utf-8")


def test_wastream_setup_uses_the_central_key_without_copying_it(
    tmp_path: Path, monkeypatch
) -> None:
    app = create_app(_settings(tmp_path), config_path=tmp_path / "config.json")
    client = TestClient(app)
    created: dict[str, str] = {}

    monkeypatch.setattr(
        "dowflow_extension.app.ensure_wastream_env",
        lambda **_kwargs: {"sources": {}},
    )

    def fake_create(_base, **kwargs):
        created.update(kwargs)
        return {"ok": True, "url": "http://127.0.0.1:7000/user/pass"}

    monkeypatch.setattr("dowflow_extension.app.create_wastream_user", fake_create)

    saved = client.post(
        "/api/config",
        json={
            "debrid": {
                "enabled": True,
                "provider": "alldebrid",
                "api_key": "central-key",
            }
        },
    )
    assert saved.status_code == 200

    response = client.post(
        "/api/engines/setup",
        json={
            "engine": "wastream",
            "password": "password123",
            "source_url": "https://example.org",
            "tmdb_api_token": "tmdb-token",
        },
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    # WAStream received the central key once, for account creation.
    assert created["debrid_api_key"] == "central-key"
    assert created["debrid_service"] == "alldebrid"

    stored = load_extension_config(tmp_path / "config.json")
    assert stored.debrid.api_key == "central-key"
    assert stored.engines.wastream.debrid_api_key == ""
    assert stored.engines.wastream.debrid_service == "alldebrid"
    raw = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert raw.count("central-key") == 1


def test_config_api_saves_the_central_account_and_hides_it(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), config_path=tmp_path / "config.json")
    client = TestClient(app)

    response = client.post(
        "/api/config",
        json={
            "debrid": {
                "enabled": True,
                "provider": "alldebrid",
                "api_key": "top-secret",
            }
        },
    )
    assert response.status_code == 200
    assert "top-secret" not in response.text
    assert response.json()["debrid"] == {
        "enabled": True,
        "provider": "alldebrid",
        "configured": True,
    }
    # The runtime view receives the key while the saved file keeps one copy.
    assert app.state.sources.config.alldebrid_token == "top-secret"
    assert app.state.engines.get("wastream").config.debrid_api_key == "top-secret"
    assert (tmp_path / "config.json").read_text(encoding="utf-8").count("top-secret") == 1

    page = client.get("/configure")
    assert page.status_code == 200
    assert "Débrideur centralisé" in page.text
    assert "top-secret" not in page.text
    # The page shows the effective Source Manager configuration, not the raw
    # one where the central provider and token were still missing.
    assert "fournie par le débrideur centralisé" in page.text
    assert '<option value="alldebrid" selected>' in page.text
