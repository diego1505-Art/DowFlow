"""Independent Stremio engine adapters.

DowFlow does not copy or rewrite Comet, WAStream or LooStream.  Each engine is
reached over its own HTTP endpoint; this package only normalizes and
orchestrates their Stremio streams.
"""

from .adapters import (
    CometEngine,
    KeylessEngine,
    LooStreamEngine,
    MediaFusionEngine,
    WAStreamEngine,
)
from .base import EngineError
from .normalize import normalize_stream, normalize_streams
from .registry import EngineRegistry, build_registry

__all__ = [
    "CometEngine",
    "EngineError",
    "EngineRegistry",
    "KeylessEngine",
    "LooStreamEngine",
    "MediaFusionEngine",
    "WAStreamEngine",
    "build_registry",
    "normalize_stream",
    "normalize_streams",
]
