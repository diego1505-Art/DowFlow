"""Small TTL cache for aggregated stream lists."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable


class TTLCache:
    def __init__(self, ttl: float = 600.0, *, clock: Callable[[], float] = time.monotonic, max_entries: int = 256):
        self.ttl = max(0.0, float(ttl))
        self._clock = clock
        self._max_entries = max(1, int(max_entries))
        self._items: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Any:
        if self.ttl <= 0:
            return None
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, value = entry
            if expires_at <= self._clock():
                self._items.pop(key, None)
                self.misses += 1
                return None
            self.hits += 1
            return value

    def set(self, key: str, value: Any) -> None:
        if self.ttl <= 0:
            return
        with self._lock:
            if len(self._items) >= self._max_entries:
                oldest = min(self._items, key=lambda item: self._items[item][0])
                self._items.pop(oldest, None)
            self._items[key] = (self._clock() + self.ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "entries": len(self._items),
                "hits": self.hits,
                "misses": self.misses,
                "ttl": self.ttl,
            }
