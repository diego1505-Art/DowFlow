"""Settings for the local keyless core.

Every value comes from the environment so the service can be started from a
console, from ``start.bat`` or by the DowFlow service manager without an extra
configuration file.  Empty URLs disable their provider instead of failing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 7010
# torrents-api only answers when its container runs, so it stays empty by
# default: an unset brick must never show a connection error on every search.
# Start ``tools/local_stack`` and set KEYLESS_TORRENTS_API_URL to enable it.
DEFAULT_TORRENTS_API_URL = ""
# Public JSON mirror of The Pirate Bay: no key, no container, works alone.
DEFAULT_APIBay_URL = "https://apibay.org"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _text(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip()


def _number(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        parsed = float(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


@dataclass(frozen=True)
class Settings:
    """Runtime settings of the keyless core."""

    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    timeout: float = 8.0
    limit: int = 120
    cache_ttl: float = 600.0
    prowlarr_url: str = ""
    prowlarr_api_key: str = ""
    torrents_api_url: str = DEFAULT_TORRENTS_API_URL
    bitmagnet_url: str = ""
    apibay_url: str = DEFAULT_APIBay_URL

    def validated(self) -> "Settings":
        """Clamp values and guarantee a loopback bind.

        The core must never be reachable from another machine: the whole point
        of this stack is that it stays on the local PC.
        """
        host = (self.host or "127.0.0.1").strip().lower()
        if host not in LOOPBACK_HOSTS:
            host = "127.0.0.1"
        return replace(
            self,
            host=host,
            port=max(1, min(65535, int(self.port))),
            timeout=max(1.0, min(60.0, float(self.timeout))),
            limit=max(1, min(500, int(self.limit))),
            cache_ttl=max(0.0, min(3600.0, float(self.cache_ttl))),
            prowlarr_url=(self.prowlarr_url or "").strip().rstrip("/"),
            torrents_api_url=(self.torrents_api_url or "").strip().rstrip("/"),
            bitmagnet_url=(self.bitmagnet_url or "").strip().rstrip("/"),
            apibay_url=(self.apibay_url or "").strip().rstrip("/"),
        )

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            host=_text("KEYLESS_HOST", "127.0.0.1"),
            port=int(_number("KEYLESS_PORT", DEFAULT_PORT, minimum=1, maximum=65535)),
            timeout=_number("KEYLESS_TIMEOUT", 8.0, minimum=1.0, maximum=60.0),
            limit=int(_number("KEYLESS_LIMIT", 120, minimum=1, maximum=500)),
            cache_ttl=_number("KEYLESS_CACHE_TTL", 600.0, minimum=0.0, maximum=3600.0),
            prowlarr_url=_text("KEYLESS_PROWLARR_URL", ""),
            prowlarr_api_key=_text("KEYLESS_PROWLARR_API_KEY", ""),
            torrents_api_url=_text("KEYLESS_TORRENTS_API_URL", DEFAULT_TORRENTS_API_URL),
            bitmagnet_url=_text("KEYLESS_BITMAGNET_URL", ""),
            apibay_url=_text("KEYLESS_APIBay_URL", DEFAULT_APIBay_URL),
        ).validated()

    def public_dict(self) -> dict[str, object]:
        """Non-secret settings for ``/health``."""
        return {
            "host": self.host,
            "port": self.port,
            "timeout": self.timeout,
            "limit": self.limit,
            "cache_ttl": self.cache_ttl,
            "prowlarr_url": self.prowlarr_url,
            "prowlarr_configured": bool(self.prowlarr_url and self.prowlarr_api_key),
            "torrents_api_url": self.torrents_api_url,
            "bitmagnet_url": self.bitmagnet_url,
            "apibay_url": self.apibay_url,
        }
