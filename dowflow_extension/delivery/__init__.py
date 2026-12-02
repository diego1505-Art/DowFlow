"""DowFlow Delivery Engine.

Modules:
- Direct: the player reads the source.
- HTTP: bounded streaming proxy with Range and redirect validation.
- HLS: playlist rewriting plus segment/key proxying.
- MediaFlow: optional adapter, disabled by default.
"""

from .config import (
    DEFAULT_CONFIG_PATH,
    DeliveryConfig,
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    IntegrationsConfig,
    PreferencesConfig,
    SourcesConfig,
    load_extension_config,
    save_extension_config,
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
    "DEFAULT_CONFIG_PATH",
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
    "load_extension_config",
    "make_target_token",
    "parse_target_token",
    "save_extension_config",
]
