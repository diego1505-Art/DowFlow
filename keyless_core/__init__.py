"""DowFlow keyless core — a local, key-free Stremio source aggregator.

It turns the keyless torrent/DHT bricks running on 127.0.0.1 (Prowlarr,
torrents-api, optionally Bitmagnet) into one Stremio addon endpoint:

    GET /stream/{type}/{id}.json?pool=wa|loo&limit=120

Nothing is downloaded here and no credential is required.  A brick that is
absent, slow or broken only removes its own results: the other providers and
the endpoint keep answering.
"""

from .config import Settings
from .service import KeylessCore

__all__ = ["KeylessCore", "Settings"]
