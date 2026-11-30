"""Connection limits and in-memory delivery metrics."""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any


class ConnectionLimiter:
    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._lock = asyncio.Lock()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        return self._active

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, int(limit))

    async def acquire(self) -> bool:
        async with self._lock:
            if self._active >= self._limit:
                return False
            self._active += 1
            return True

    def release(self) -> None:
        if self._active > 0:
            self._active -= 1


@dataclass
class _ModeStats:
    requests: int = 0
    errors: int = 0
    bytes: int = 0
    active: int = 0
    last_error: str = ""


@dataclass
class Metrics:
    started_at: float = field(default_factory=time.time)
    _stats: dict[str, _ModeStats] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, mode: str) -> None:
        with self._lock:
            stats = self._stats.setdefault(mode, _ModeStats())
            stats.requests += 1
            stats.active += 1

    def add_bytes(self, mode: str, count: int) -> None:
        if count <= 0:
            return
        with self._lock:
            self._stats.setdefault(mode, _ModeStats()).bytes += int(count)

    def finish(self, mode: str, error: str = "") -> None:
        with self._lock:
            stats = self._stats.setdefault(mode, _ModeStats())
            stats.active = max(0, stats.active - 1)
            if error:
                stats.errors += 1
                stats.last_error = error[:300]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            modes = {
                name: {
                    "requests": stats.requests,
                    "errors": stats.errors,
                    "bytes": stats.bytes,
                    "active": stats.active,
                    "last_error": stats.last_error,
                }
                for name, stats in sorted(self._stats.items())
            }
        return {
            "started_at": int(self.started_at),
            "uptime_seconds": int(time.time() - self.started_at),
            "modes": modes,
        }
