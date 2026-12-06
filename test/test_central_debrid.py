"""The shared debrid account fills empty consumers without duplicating keys."""
from __future__ import annotations

import json
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import (
    DebridConfig,
    DeliveryConfig,
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    IntegrationsConfig,
    SourcesConfig,
    TorznabIndexerConfig,
    apply_central_credentials,
    apply_central_debrid,
    load_extension_config,
    save_extension_config,
    wastream_debrid_service,
)
from dowflow_extension.delivery.config import LocalSourcesConfig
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
    # A central key is enough to use the manager: no separate switch to find.
    assert runtime.sources.enabled is True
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

    # With the activation checkbox gone, a central account also makes an
    # already-keyed Source Manager usable instead of leaving it off.
    disabled_source = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="alldebrid", api_key="central"),
        sources=SourcesConfig(alldebrid_token="own-token", enabled=False),
    )
    activated = apply_central_credentials(disabled_source)
    assert activated.sources.enabled is True
    assert activated.sources.alldebrid_token == "own-token"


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


def test_central_tmdb_key_fills_both_keyless_engines() -> None:
    config = ExtensionConfig(
        integrations=IntegrationsConfig(tmdb_enabled=True, tmdb_api_key="tmdb-key"),
        engines=EnginesConfig(
            wastream=EngineConfig(enabled=True, url="http://127.0.0.1:7000/abc/def"),
            loostream=EngineConfig(enabled=True, url="http://127.0.0.1:7002"),
        ),
    )
    runtime = apply_central_credentials(config)
    assert runtime.engines.wastream.tmdb_api_key == "tmdb-key"
    assert runtime.engines.loostream.tmdb_api_key == "tmdb-key"
    assert runtime.engines.loostream.enabled is True
    assert config.engines.wastream.tmdb_api_key == ""
    assert config.engines.loostream.tmdb_api_key == ""

    fresh = ExtensionConfig(
        integrations=IntegrationsConfig(tmdb_enabled=True, tmdb_api_key="tmdb-key"),
        engines=EnginesConfig(loostream=EngineConfig(url="http://127.0.0.1:7002")),
    )
    assert apply_central_credentials(fresh).engines.loostream.enabled is True

    prefixed_wastream = ExtensionConfig(
        debrid=DebridConfig(enabled=True, provider="alldebrid", api_key="central"),
        integrations=IntegrationsConfig(tmdb_enabled=True, tmdb_api_key="tmdb-key"),
        engines=EnginesConfig(
            wastream=EngineConfig(url="http://127.0.0.1:7000/abc/def")
        ),
    )
    completed = apply_central_credentials(prefixed_wastream)
    assert completed.engines.wastream.enabled is True
    assert completed.engines.wastream.debrid_api_key == "central"

    explicit = ExtensionConfig(
        integrations=IntegrationsConfig(tmdb_enabled=True, tmdb_api_key="tmdb-key"),
        engines=EnginesConfig(
            wastream=EngineConfig(tmdb_api_key="own-wastream"),
            loostream=EngineConfig(tmdb_api_key="own-loo"),
        ),
    )
    preserved = apply_central_credentials(explicit)
    assert preserved.engines.wastream.tmdb_api_key == "own-wastream"
    assert preserved.engines.loostream.tmdb_api_key == "own-loo"

    disabled = ExtensionConfig(
        integrations=IntegrationsConfig(tmdb_enabled=False, tmdb_api_key="tmdb-key"),
        engines=EnginesConfig(
            wastream=EngineConfig(),
            loostream=EngineConfig(),
        ),
    )
    assert apply_central_credentials(disabled) is disabled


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


def test_engine_status_url_hides_the_encoded_loostream_configuration() -> None:
    from dowflow_extension.engines.registry import build_registry
    from dowflow_extension.engines.setup import (
        build_loostream_config,
        build_loostream_url,
        decode_loostream_url,
    )

    url = build_loostream_url(
        "http://127.0.0.1:7002",
        build_loostream_config(pseudo="DowFlow", tmdb_api_key="central-key"),
    )
    engine = build_registry(
        EnginesConfig(
            loostream=EngineConfig(enabled=True, url=url, tmdb_api_key="central-key")
        )
    ).get("loostream")
    assert engine is not None
    public = engine.public_url
    assert public == "http://127.0.0.1:7002"
    assert decode_loostream_url(public) == {}
    status = engine._status(
        online=False,
        status=None,
        message="test",
        manifest=None,
    )
    assert status["url"] == public


def test_health_and_engine_api_do_not_expose_the_encoded_url(tmp_path: Path) -> None:
    from dowflow_extension.engines.setup import (
        build_loostream_config,
        build_loostream_url,
    )

    old_url = build_loostream_url(
        "http://127.0.0.1:7002",
        build_loostream_config(pseudo="DowFlow", tmdb_api_key="old-key"),
    )
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "integrations": {
                    "tmdb_enabled": True,
                    "tmdb_api_key": "central-key",
                },
                "engines": {
                    "loostream": {"enabled": True, "url": old_url},
                },
            }
        ),
        encoding="utf-8",
    )
    app = create_app(_settings(tmp_path), config_path=config_path)
    engine = app.state.engines.get("loostream")

    async def fake_status(force: bool = False) -> dict:
        return {
            "loostream": engine._status(
                online=False,
                status=None,
                message="test",
                manifest=None,
            )
        }

    app.state.engines.status_all = fake_status
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["engines"]["loostream"]["url"] == "http://127.0.0.1:7002"
    api = client.get("/api/engines")
    assert api.status_code == 200
    loo = next(item for item in api.json()["engines"] if item["id"] == "loostream")
    assert loo["url"] == "http://127.0.0.1:7002"
    assert api.json()["loostream_issues"] == []


def test_public_config_and_status_omit_engine_secret_urls() -> None:
    from dowflow_extension.engines.registry import build_registry

    config = ExtensionConfig(
        engines=EnginesConfig(
            wastream=EngineConfig(
                enabled=True,
                url="http://127.0.0.1:7000/user/encrypted-secret",
            ),
            mediafusion=EngineConfig(
                enabled=True,
                url="https://mf.example/secret-prefix/manifest.json",
            ),
        )
    )
    public = config.public_dict()["engines"]
    assert "url" not in public["wastream"]
    assert "url" not in public["mediafusion"]

    registry = build_registry(config.engines)
    wastream = registry.get("wastream")
    mediafusion = registry.get("mediafusion")
    assert wastream.public_url == "http://127.0.0.1:7000"
    assert mediafusion.public_url == "https://mf.example"


def test_clear_secrets_removes_encoded_engine_keys(tmp_path: Path) -> None:
    from dowflow_extension.engines.setup import (
        build_loostream_config,
        build_loostream_url,
        decode_loostream_url,
    )

    old_url = build_loostream_url(
        "http://127.0.0.1:7002",
        build_loostream_config(pseudo="DowFlow", tmdb_api_key="old-key"),
    )
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "engines": {
                    "loostream": {
                        "enabled": True,
                        "url": old_url,
                        "tmdb_api_key": "old-key",
                    },
                    "wastream": {
                        "enabled": True,
                        "url": "http://127.0.0.1:7000/uuid/secret",
                        "debrid_api_key": "old-debrid",
                        "tmdb_api_key": "old-tmdb",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    client = TestClient(create_app(_settings(tmp_path), config_path=config_path))
    response = client.post("/api/config", json={"clear_secrets": True})
    assert response.status_code == 200
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    loo = saved["engines"]["loostream"]
    wastream = saved["engines"]["wastream"]
    assert loo["tmdb_api_key"] == ""
    decoded = decode_loostream_url(loo["url"])
    assert "tmdbKey" not in decoded
    assert "mfPass" not in decoded
    assert decoded["pseudo"] == "DowFlow"
    assert loo["url"].startswith("http://127.0.0.1:7002/")
    assert wastream["debrid_api_key"] == ""
    assert wastream["tmdb_api_key"] == ""
    assert wastream["url"] == "http://127.0.0.1:7000"


def test_clear_secrets_removes_every_saved_credential(tmp_path: Path) -> None:
    from dowflow_extension.engines.setup import (
        build_loostream_config,
        build_loostream_url,
        decode_loostream_url,
    )

    old_loo = build_loostream_url(
        "http://127.0.0.1:7002",
        build_loostream_config(
            pseudo="DowFlow",
            tmdb_api_key="loo-tmdb",
            proxy_mode="mediaflow",
            mediaflow_url="https://mf.example",
            mediaflow_password="loo-mf-pass",
        ),
    )
    config = ExtensionConfig(
        delivery=DeliveryConfig(mediaflow_api_password="delivery-mf-pass"),
        integrations=IntegrationsConfig(
            tmdb_api_key="tmdb-key",
            aiostreams_api_key="aiostreams-key",
            aiostreams_url="https://aio.example?token=ai-secret",
            trakt_client_id="trakt-key",
        ),
        debrid=DebridConfig(
            enabled=True, provider="realdebrid", api_key="central-key"
        ),
        engines=EnginesConfig(
            wastream=EngineConfig(
                enabled=True,
                url="http://127.0.0.1:7000/user/encrypted-prefix",
                debrid_api_key="wastream-debrid",
                tmdb_api_key="wastream-tmdb",
            ),
            loostream=EngineConfig(
                enabled=True, url=old_loo, tmdb_api_key="loo-tmdb"
            ),
            mediafusion=EngineConfig(
                enabled=True,
                url="https://mf.example/private-prefix/manifest.json?token=mf-token",
            ),
            local_sources=LocalSourcesConfig(
                torznab_url="http://127.0.0.1:9696/1/api?apikey=legacy-secret",
                torznab_indexers=(
                    TorznabIndexerConfig(
                        id="indexer-1",
                        name="Indexer",
                        url="http://127.0.0.1:9696/1/api?apikey=indexer-secret",
                        api_key="indexer-secret",
                    ),
                ),
            ),
        ),
        sources=SourcesConfig(
            enabled=True,
            provider="realdebrid",
            realdebrid_token="rd-token",
            alldebrid_token="ad-token",
            torbox_token="tb-token",
            dmm_api_key="dmm-key",
        ),
    )
    config_path = tmp_path / "config.json"
    save_extension_config(config, config_path)

    client = TestClient(create_app(_settings(tmp_path), config_path=config_path))
    response = client.post("/api/config", json={"clear_secrets": True})
    assert response.status_code == 200

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    for section, fields in {
        "delivery": ("mediaflow_api_password",),
        "integrations": (
            "tmdb_api_key",
            "aiostreams_api_key",
            "trakt_client_id",
        ),
        "debrid": ("api_key",),
        "sources": (
            "realdebrid_token",
            "alldebrid_token",
            "torbox_token",
            "dmm_api_key",
        ),
    }.items():
        for field in fields:
            assert saved[section][field] == "", (section, field, saved[section])

    wastream = saved["engines"]["wastream"]
    assert wastream["url"] == "http://127.0.0.1:7000"
    assert wastream["debrid_api_key"] == ""
    assert wastream["tmdb_api_key"] == ""

    loostream = saved["engines"]["loostream"]
    assert loostream["tmdb_api_key"] == ""
    decoded = decode_loostream_url(loostream["url"])
    assert "tmdbKey" not in decoded
    assert "mfPass" not in decoded

    mediafusion = saved["engines"]["mediafusion"]
    assert mediafusion["url"] == "https://mf.example"
    assert mediafusion["enabled"] is False

    assert saved["integrations"]["aiostreams_url"] == "https://aio.example"

    local_sources = saved["engines"]["local_sources"]
    assert local_sources["torznab_url"] == "http://127.0.0.1:9696/1/api"
    indexer = local_sources["torznab_indexers"][0]
    assert indexer["url"] == "http://127.0.0.1:9696/1/api"
    assert indexer["api_key"] == ""

    serialized = json.dumps(saved)
    for secret in (
        "central-key",
        "wastream-debrid",
        "wastream-tmdb",
        "loo-tmdb",
        "loo-mf-pass",
        "delivery-mf-pass",
        "tmdb-key",
        "aiostreams-key",
        "trakt-key",
        "ai-secret",
        "indexer-secret",
        "legacy-secret",
        "mf-token",
        "rd-token",
        "ad-token",
        "tb-token",
        "dmm-key",
        "private-prefix",
    ):
        assert secret not in serialized


def test_clear_mediafusion_keeps_a_safe_path_and_drops_a_secret_prefix() -> None:
    from dowflow_extension.app import _mediafusion_public_url

    assert (
        _mediafusion_public_url("https://mf.example/addon/manifest.json?token=x")
        == "https://mf.example/addon/manifest.json"
    )
    assert (
        _mediafusion_public_url(
            "https://mf.example/private-prefix/manifest.json?token=x"
        )
        == "https://mf.example"
    )


def test_clear_loostream_drops_an_unparseable_secret_path() -> None:
    from dowflow_extension.engines.setup import strip_loostream_secrets

    assert (
        strip_loostream_secrets("http://127.0.0.1:7002/plain-secret-token")
        == "http://127.0.0.1:7002"
    )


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
    # The Source Manager is now reached from its own page; the central account
    # still arrives in its runtime configuration without being displayed here.
    assert 'href="/sources"' in page.text
    assert "fournie par le débrideur centralisé" not in page.text
    assert '<option value="alldebrid" selected>' in page.text
