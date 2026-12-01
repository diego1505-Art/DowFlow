"""Provider registry for the keyless core."""

from __future__ import annotations

from ..config import Settings
from .apibay import ApibayProvider
from .base import Provider, SearchQuery, http_transport
from .bitmagnet import BitmagnetProvider
from .prowlarr import ProwlarrProvider
from .torrents_api import TorrentsApiProvider

__all__ = [
    "ApibayProvider",
    "BitmagnetProvider",
    "Provider",
    "ProwlarrProvider",
    "SearchQuery",
    "TorrentsApiProvider",
    "build_providers",
]


def build_providers(settings: Settings, *, transport=None) -> list[Provider]:
    """Create the enabled bricks for these settings (order = plan order)."""
    transport = transport or http_transport(settings.timeout)
    return [
        # Keyless by design: the public JSON index needs no key and no
        # container, so the fourth engine answers even without Docker.
        ApibayProvider(
            settings.apibay_url,
            timeout=min(settings.timeout, 10.0),
            transport=transport,
        ),
        ProwlarrProvider(
            settings.prowlarr_url,
            api_key=settings.prowlarr_api_key,
            timeout=settings.timeout,
            transport=transport,
        ),
        TorrentsApiProvider(
            settings.torrents_api_url,
            timeout=settings.timeout,
            transport=transport,
        ),
        BitmagnetProvider(
            settings.bitmagnet_url,
            timeout=settings.timeout,
            transport=transport,
        ),
    ]
