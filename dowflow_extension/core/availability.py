"""Bounded availability history.

This is deliberately not a playback claim: a stream is recorded as observed
when an engine returned it, and engine failures are recorded separately.  The
score is a reliability signal, not proof that a URL will play.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from typing import Any

from ..engines.normalize import dedup_key


class AvailabilityTracker:
    def __init__(self, max_entries: int = 64):
        self.max_entries = max(8, int(max_entries))
        self._entries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._engines: dict[str, dict[str, Any]] = {}

    def _touch(self, key: str) -> dict[str, Any]:
        entry = self._entries.get(key)
        if entry is None:
            entry = {
                "successes": 0,
                "failures": 0,
                "latency_ms": None,
                "last_seen": None,
                "history": deque(maxlen=12),
            }
            self._entries[key] = entry
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return entry

    def record_streams(self, engine: str, streams: list[dict], latency_ms: int) -> None:
        now = int(time.time())
        for stream in streams:
            key = f"{engine}|{dedup_key(stream)}"
            entry = self._touch(key)
            entry["successes"] += 1
            entry["latency_ms"] = int(latency_ms)
            entry["last_seen"] = now
            entry["history"].append(1)
        engine_entry = self._engines.setdefault(
            engine, {"successes": 0, "failures": 0, "last_seen": None}
        )
        engine_entry["successes"] += 1
        engine_entry["last_seen"] = now

    def record_failure(self, engine: str, kind: str) -> None:
        engine_entry = self._engines.setdefault(
            engine, {"successes": 0, "failures": 0, "last_seen": None}
        )
        engine_entry["failures"] += 1
        engine_entry["last_seen"] = int(time.time())
        engine_entry["last_failure"] = kind

    def score(self, engine: str, stream: dict) -> float:
        entry = self._entries.get(f"{engine}|{dedup_key(stream)}")
        if entry is None:
            return 0.5
        total = entry["successes"] + entry["failures"]
        if total == 0:
            return 0.5
        # A small prior avoids a single observation becoming certainty.
        return (entry["successes"] + 1.0) / (total + 2.0)

    def scores(self, stream_engine_pairs: list[tuple[str, dict]]) -> dict[str, float]:
        return {
            f"{engine}|{dedup_key(stream)}": self.score(engine, stream)
            for engine, stream in stream_engine_pairs
        }

    def status(self) -> dict[str, Any]:
        return {
            "entries": len(self._entries),
            "max_entries": self.max_entries,
            "engines": {
                engine: {
                    "successes": data.get("successes", 0),
                    "failures": data.get("failures", 0),
                    "last_seen": data.get("last_seen"),
                }
                for engine, data in self._engines.items()
            },
        }

    def clear(self) -> None:
        self._entries.clear()
        self._engines.clear()
