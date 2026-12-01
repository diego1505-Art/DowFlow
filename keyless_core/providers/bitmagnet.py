"""Bitmagnet provider (DHT + local index).

Bitmagnet is the heavy brick of the plan (Postgres, growing disk usage), so it
stays **disabled** unless ``KEYLESS_BITMAGNET_URL`` is set.  The GraphQL schema
differs between versions, so the answer is walked for anything that carries an
info hash instead of depending on one exact shape.
"""

from __future__ import annotations

from typing import Any, Iterator

from ..streams import build_stream
from .base import Provider, SearchQuery, pick

SEARCH_QUERY = """
query DowFlowSearch($search: String!) {
  torrentContent(search: $search, limit: 100) {
    items {
      infoHash
      name
      size
      seeders
    }
  }
}
"""


def _walk(payload: Any) -> Iterator[dict]:
    if isinstance(payload, dict):
        if pick(payload, "infoHash", "info_hash", "hash"):
            yield payload
        for value in payload.values():
            yield from _walk(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from _walk(item)


class BitmagnetProvider(Provider):
    name = "bitmagnet"
    label = "Bitmagnet"
    pools = ("wa",)

    def search(self, query: SearchQuery) -> list[dict]:
        if not self.enabled or not query.search_text:
            return []
        payload = self._request(
            f"{self.base_url}/graphql",
            method="POST",
            payload={"query": SEARCH_QUERY, "variables": {"search": query.search_text}},
        )
        streams: list[dict] = []
        for row in _walk(payload):
            stream = build_stream(
                provider=self.name,
                provider_label=self.label,
                title=str(pick(row, "name", "title") or ""),
                info_hash=str(pick(row, "infoHash", "info_hash", "hash") or ""),
                magnet=str(pick(row, "magnet", "magnetUrl") or ""),
                size=pick(row, "size", "length"),
                seeders=pick(row, "seeders", "seeds"),
            )
            if stream is not None:
                streams.append(stream)
        self.last_count = len(streams)
        return streams

    def status(self) -> dict[str, Any]:
        state = super().status()
        state["message"] = "" if self.enabled else "désactivé (brique lourde, optionnelle)"
        return state
