"""Persistent configuration for the MediaFusion worker and its sources."""

from __future__ import annotations

from dowflow_extension.delivery.config import (
    EnginesConfig,
    ExtensionConfig,
    LocalSourcesConfig,
    load_extension_config,
    save_extension_config,
)


def test_defaults_start_nothing() -> None:
    config = LocalSourcesConfig()
    assert config.enabled is False
    assert config.any_source_enabled is False
    assert config.torrentio_enabled is False
    assert config.zilean_enabled is False
    assert config.torznab_enabled is False
    assert config.worker_path == ""
    assert config.idle_timeout >= 60


def test_mapping_roundtrip() -> None:
    raw = {
        "enabled": True,
        "worker_path": "C:/tools/mediafusion-worker.exe",
        "torrentio_enabled": True,
        "torrentio_url": "https://torrentio.example/",
        "zilean_enabled": True,
        "zilean_url": "https://zilean.example",
        "torznab_enabled": True,
        "torznab_url": "http://127.0.0.1:9696/1/api?apikey=secret",
        "torznab_name": "Prowlarr",
        "torznab_categories": [2000, "5030", 2000],
        "priority": 66,
        "timeout": 25,
        "source_timeout": 9,
        "max_results": 40,
        "idle_timeout": 120,
    }
    config = LocalSourcesConfig.from_mapping(raw)
    assert config.enabled is True
    assert config.worker_path.endswith("mediafusion-worker.exe")
    assert config.torrentio_url == "https://torrentio.example"
    assert config.torznab_categories == (2000, 5030)
    assert config.priority == 66
    assert config.source_timeout == 9
    assert config.idle_timeout == 120
    assert config.any_source_enabled is True

    public = config.public_dict()
    assert public["torznab_configured"] is True
    assert public["torznab_categories"] == [2000, 5030]
    assert public["any_source_enabled"] is True


def test_invalid_values_fall_back() -> None:
    base = LocalSourcesConfig(enabled=True, torrentio_enabled=True)
    config = LocalSourcesConfig.from_mapping(
        {
            "enabled": "peut-être",
            "torrentio_url": "javascript:alert(1)",
            "torznab_categories": ["x"],
            "timeout": "beaucoup",
            "idle_timeout": 1,
        },
        fallback=base,
    )
    assert config.enabled is True  # invalid boolean keeps the fallback
    # An invalid URL is rejected (same rule as the existing engine configs).
    assert config.torrentio_url == ""
    assert config.torznab_categories == base.torznab_categories
    assert config.timeout == base.timeout
    assert config.idle_timeout == 30


def test_engines_config_includes_local_sources() -> None:
    config = EnginesConfig.from_mapping(
        {"local_sources": {"enabled": True, "zilean_enabled": True}}
    )
    assert config.local_sources.enabled is True
    assert config.local_sources.zilean_enabled is True
    mapping = config.to_mapping()
    assert mapping["local_sources"]["zilean_enabled"] is True
    assert "local_sources" in config.public_dict()


def test_config_is_persisted_on_disk(tmp_path) -> None:
    path = tmp_path / "dowflow-extension.json"
    config = ExtensionConfig(
        engines=EnginesConfig(
            local_sources=LocalSourcesConfig(
                enabled=True,
                torrentio_enabled=True,
                torznab_enabled=True,
                torznab_url="http://127.0.0.1:9696/1/api",
            )
        )
    )
    save_extension_config(config, path)
    assert path.is_file()

    loaded = load_extension_config(path)
    assert loaded.engines.local_sources.enabled is True
    assert loaded.engines.local_sources.torrentio_enabled is True
    assert loaded.engines.local_sources.torznab_enabled is True
    assert loaded.engines.local_sources.torznab_url.endswith("/1/api")
    # Existing engines keep their defaults: A2 changes nothing for them.
    assert loaded.engines.comet.enabled is True
    assert loaded.engines.keyless.enabled is True


def test_missing_config_keeps_worker_disabled(tmp_path) -> None:
    loaded = load_extension_config(tmp_path / "absent.json")
    assert loaded.engines.local_sources.enabled is False
