"""torrents-api provider.

`torrents-api` (joybiswas007) exposes a keyless ``/search`` endpoint that
scrapes public trackers.  It is a single small container with no database,
which is why it is the default brick of the light stack.

    GET http://127.0.0.1:3010/search?q=inception%202010&limit=100

The response shape varies between versions/forks, so the rows are read
tolerantly: ``results``/``torrents``/a bare list, with several spellings for
the hash, the name, the size and the seeders.
"""

from __future__ import annotations

from typing import Any

from ..streams import build_stream
from .base import Provider, SearchQuery, pick


def _rows(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("results", "torrents", "data", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
            if isinstance(value, dict):
                nested = _rows(value)
                if nested:
                    return nested
    return []


class TorrentsApiProvider(Provider):
    name = "torrents_api"
    label = "torrents-api"
    # Public trackers are title-keyed, so the same brick can feed both pools.
    pools = ("wa", "loo")

    def search(self, query: SearchQuery) -> list[dict]:
        if not self.enabled or not query.search_text:
            return []
        payload = self._request(
            self._search_url(
                "/search",
                {
                    "q": query.search_text,
                    "limit": 100,
                    "imdb": query.imdb_id,
                    "season": query.season,
                    "episode": query.episode,
                },
            )
        )
        streams: list[dict] = []
        for row in _rows(payload):
            stream = build_stream(
                provider=self.name,
                provider_label=self.label,
                title=str(pick(row, "name", "title", "filename") or ""),
                info_hash=str(pick(row, "infoHash", "info_hash", "hash") or ""),
                magnet=str(pick(row, "magnet", "magnetUrl", "magnet_uri", "link") or ""),
                size=pick(row, "size", "length", "bytes"),
                seeders=pick(row, "seeders", "seeds", "seed"),
            )
            if stream is not None:
                streams.append(stream)
        self.last_count = len(streams)
        return streams
