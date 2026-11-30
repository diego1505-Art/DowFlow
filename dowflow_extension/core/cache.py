"""Small bounded caches used by the unified search.

The result cache refuses URL-only streams by default: a debrid URL can expire
between two searches. Stable torrent/YouTube identifiers can be reused; a caller
that explicitly allows temporary URLs gets a short TTL.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Iterable


def _stable_stream(stream: dict) -> bool:
    return bool(stream.get("infoHash") or stream.get("ytId"))


class TTLCache:
    def __init__(self, name: str, *, max_entries: int, ttl: int):
        self.name = name
        self.max_entries = max(1, int(max_entries))
        self.ttl = max(1, int(ttl))
        self._data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.expired = 0

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        item = self._data.get(key)
        if item is None:
            self.misses += 1
            return None
        expires_at, value = item
        if now >= expires_at:
            self._data.pop(key, None)
            self.expired += 1
            self.misses += 1
            return None
        self._data.move_to_end(key)
        self.hits += 1
        return value

    def set(self, key: str, value: Any, *, ttl: int | None = None) -> None:
        lifetime = max(1, int(ttl if ttl is not None else self.ttl))
        self._data[key] = (time.monotonic() + lifetime, value)
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)
            self.evictions += 1

    def clear(self) -> None:
        self._data.clear()

    def prune(self) -> None:
        now = time.monotonic()
        stale = [key for key, (expires_at, _value) in self._data.items() if now >= expires_at]
        for key in stale:
            self._data.pop(key, None)
            self.expired += 1

    def status(self) -> dict[str, Any]:
        self.prune()
        return {
            "name": self.name,
            "entries": len(self._data),
            "max_entries": self.max_entries,
            "ttl": self.ttl,
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "expired": self.expired,
        }


class ResultCache:
    """Cache only results that are safe to reuse.

    ``cache_stable_only`` is the safe default.  When it is disabled, a result
    containing a temporary URL gets ``cache_url_ttl`` seconds instead of the
    normal TTL, and the status reports the bypasses explicitly.
    """

    def __init__(self, *, max_entries: int, ttl: int):
        self.cache = TTLCache("results", max_entries=max_entries, ttl=ttl)
        self.bypassed_urls = 0
        self.stable_entries = 0

    def get(self, key: str) -> dict[str, Any] | None:
        return self.cache.get(key)

    def set(
        self,
        key: str,
        value: dict[str, Any],
        *,
        streams: Iterable[dict],
        stable_only: bool,
        url_ttl: int,
    ) -> bool:
        stream_list = list(streams)
        stable = all(_stable_stream(stream) for stream in stream_list)
        if stable_only and not stable:
            self.bypassed_urls += 1
            return False
        self.cache.set(key, value, ttl=self.cache.ttl if stable else max(5, int(url_ttl)))
        self.stable_entries += 1
        return True

    def clear(self) -> None:
        self.cache.clear()

    def status(self) -> dict[str, Any]:
        status = self.cache.status()
        status.update(
            {
                "stable_entries": self.stable_entries,
                "url_bypasses": self.bypassed_urls,
            }
        )
        return status
