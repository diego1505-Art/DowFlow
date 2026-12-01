"""Prowlarr provider (Torznab over its JSON API).

    GET http://127.0.0.1:9696/api/v1/search?query=inception&type=movie
    X-Api-Key: <local Prowlarr key>

Only the local Prowlarr key is accepted: Prowlarr itself holds the public
indexer definitions, so this adapter needs no other credential.
"""

from __future__ import annotations

from typing import Any

from ..streams import build_stream
from .base import Provider, SearchQuery, pick


def _rows(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("results", "releases", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


class ProwlarrProvider(Provider):
    name = "prowlarr"
    label = "Prowlarr"
    pools = ("wa",)

    def __init__(self, base_url: str = "", *, api_key: str = "", **kwargs: Any):
        super().__init__(base_url, **kwargs)
        self.api_key = (api_key or "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.api_key)

    def search(self, query: SearchQuery) -> list[dict]:
        if not self.enabled or not (query.search_text or query.imdb_id):
            return []
        search_type = "tvsearch" if query.media_type == "series" else "movie"
        payload = self._request(
            self._search_url(
                "/api/v1/search",
                {
                    "query": query.search_text,
                    "type": search_type,
                    "imdbId": query.imdb_id,
                    "seasonNumber": query.season if search_type == "tvsearch" else None,
                    "episodeNumber": query.episode if search_type == "tvsearch" else None,
                    "limit": 100,
                },
            ),
            headers={"X-Api-Key": self.api_key},
        )
        streams: list[dict] = []
        for row in _rows(payload):
            magnet = str(pick(row, "magnetUrl", "magnet", "guid", "downloadUrl") or "")
            stream = build_stream(
                provider=self.name,
                provider_label=self.label,
                title=str(pick(row, "title", "name", "releaseTitle") or ""),
                info_hash=str(pick(row, "infoHash") or ""),
                magnet=magnet,
                size=pick(row, "size", "sizeBytes", "length"),
                seeders=pick(row, "seeders", "seeds", "grabs"),
            )
            if stream is not None:
                streams.append(stream)
        self.last_count = len(streams)
        return streams
