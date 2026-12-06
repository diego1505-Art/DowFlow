"""DowFlow Delivery Engine.

Modules:
- Direct: the player reads the source.
- HTTP: bounded streaming proxy with Range and redirect validation.
- HLS: playlist rewriting plus segment/key proxying.
- MediaFlow: optional adapter, disabled by default.
"""

from .config import (
    DEBRID_PROVIDERS,
    DEFAULT_CONFIG_PATH,
    QUALITY_RESOLUTIONS,
    SOURCE_DEBRID_PROVIDERS,
    DebridConfig,
    DeliveryConfig,
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    IntegrationsConfig,
    PreferencesConfig,
    SourcesConfig,
    TorznabIndexerConfig,
    apply_central_credentials,
    apply_central_debrid,
    load_extension_config,
    redact_url,
    save_extension_config,
    split_torznab_url,
    wastream_debrid_service,
)
from .manager import DeliveryManager
from .models import (
    DeliveryError,
    DeliveryForbidden,
    DeliveryLimitError,
    DeliveryPlan,
    DeliveryUnavailable,
    DeliveryUpstreamError,
    ProxyTarget,
)
from .tokens import TargetTokenError, make_target_token, parse_target_token

__all__ = [
    "DEBRID_PROVIDERS",
    "DEFAULT_CONFIG_PATH",
    "QUALITY_RESOLUTIONS",
    "SOURCE_DEBRID_PROVIDERS",
    "DebridConfig",
    "DeliveryConfig",
    "DeliveryError",
    "DeliveryForbidden",
    "DeliveryLimitError",
    "DeliveryManager",
    "DeliveryPlan",
    "DeliveryUnavailable",
    "DeliveryUpstreamError",
    "EngineConfig",
    "EnginesConfig",
    "ExtensionConfig",
    "IntegrationsConfig",
    "PreferencesConfig",
    "ProxyTarget",
    "SourcesConfig",
    "TargetTokenError",
    "TorznabIndexerConfig",
    "apply_central_credentials",
    "apply_central_debrid",
    "load_extension_config",
    "wastream_debrid_service",
    "make_target_token",
    "parse_target_token",
    "redact_url",
    "save_extension_config",
    "split_torznab_url",
]
