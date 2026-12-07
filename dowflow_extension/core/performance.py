"""Automatic performance tuning for unified searches.

The configuration page deliberately exposes no performance knobs.  The
effective profile is derived from the host and from observations made during
previous searches:

* concurrency follows the available CPUs and the number of eligible engines,
  with a temporary reduction after repeated timeouts;
* retries are reserved for engines with a recent transient network/HTTP
  failure, never for a timeout or a healthy engine;
* the first-result grace follows an EWMA of observed first-result latency and
  is bounded so a slow network cannot stall the addon;
* the availability history has a bounded automatic size;
* engine timeouts always use the adaptive, engine-capped path.

Observations live in memory only.  They are intentionally not persisted and
never modify the user configuration.
"""

from __future__ import annotations

import os
from collections import deque
from typing import Any

_MIN_CONCURRENCY = 1
_MAX_CONCURRENCY = 8
_DEFAULT_GRACE = 1.75
_MIN_GRACE = 1.0
_MAX_GRACE = 4.0
_DEFAULT_HISTORY_SIZE = 128
_TIMEOUT_KINDS = frozenset({"timeout", "overall_timeout"})
_TRANSIENT_KINDS = frozenset({"network", "http_transient"})
_TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429})


def is_transient_http_status(status_code: int | None) -> bool:
    """Whether an HTTP response should be replayed at most once."""
    if status_code is None:
        return True
    return status_code in _TRANSIENT_HTTP_STATUS or 500 <= status_code < 600


def is_retryable_engine_failure(kind: str, status_code: int | None) -> bool:
    """Single retry policy shared by the controller and UnifiedSearch."""
    return kind == "network" or (
        kind == "http" and is_transient_http_status(status_code)
    )


def _available_cpus() -> int:
    """CPU count available to this process, including Linux affinity masks."""
    try:
        affinity = os.sched_getaffinity(0)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return max(1, int(os.cpu_count() or 1))
    return max(1, len(affinity))


class AdaptivePerformance:
    """Derive a bounded performance profile from the host and observations.

    The optional constructor values are intended for deterministic tests and
    benchmarks.  Production construction must leave them unset so the
    controller remains automatic.
    """

    def __init__(
        self,
        *,
        max_concurrent_searches: int | None = None,
        engine_retries: int | None = None,
        first_result_grace: float | None = None,
        availability_history_size: int | None = None,
    ) -> None:
        self._fixed_concurrency = (
            max(1, int(max_concurrent_searches))
            if max_concurrent_searches is not None
            else None
        )
        self._fixed_retries = (
            max(0, int(engine_retries)) if engine_retries is not None else None
        )
        self._fixed_grace = (
            max(0.0, float(first_result_grace))
            if first_result_grace is not None
            else None
        )
        self._fixed_history_size = (
            max(8, int(availability_history_size))
            if availability_history_size is not None
            else None
        )
        self._first_result_ms: float | None = None
        self._timeout_pressure = 0
        self._engine_outcomes: dict[str, deque[str]] = {}

    @property
    def adaptive_timeouts(self) -> bool:
        """Adaptive engine timeouts are part of the automatic system."""
        return True

    @property
    def availability_history_size(self) -> int:
        return self._fixed_history_size or _DEFAULT_HISTORY_SIZE

    def concurrency(self, engine_count: int = 1) -> int:
        """How many searches may run at once for the current engine set.

        Half of the available CPUs is a conservative starting point.  At least
        two independent searches are allowed when the CPU budget permits, even
        with a single engine, because one engine can serve several player
        requests.  Recent timeouts temporarily remove one or two slots instead
        of leaving the user with a permanently slow configuration.
        """
        if self._fixed_concurrency is not None:
            return self._fixed_concurrency
        # Independent searches are not bounded by the number of engines: one
        # engine can still serve several player requests concurrently.  The
        # CPU budget is the real constraint; engine_count remains part of the
        # interface for callers that want a profile snapshot.
        engines = max(1, int(engine_count))
        cpu_budget = max(1, min(_MAX_CONCURRENCY, (_available_cpus() + 1) // 2))
        base = max(_MIN_CONCURRENCY, min(cpu_budget, max(2, engines)))
        return max(_MIN_CONCURRENCY, base - self._timeout_pressure)

    def first_result_grace(self, profile: str = "balanced") -> float:
        """Effective wait after the first result, in seconds.

        ``complete`` waits for every engine, ``fast`` keeps its historical
        0.75 s ceiling, and ``balanced`` follows the observed latency.  Its
        bounds are deliberately wide enough to let a slower indexer add its
        sources to the first answer instead of being cancelled at once.
        """
        if profile == "complete":
            return 0.0
        if self._fixed_grace is not None:
            grace = self._fixed_grace
        elif self._first_result_ms is None:
            grace = _DEFAULT_GRACE
        else:
            seconds = self._first_result_ms / 1000.0
            grace = min(_MAX_GRACE, max(_MIN_GRACE, 0.6 + seconds * 0.9))
        if profile == "fast":
            grace = min(grace, 0.75)
        return round(max(0.0, grace), 2)

    def retries_for(self, engine_id: str) -> int:
        """Retry budget for one engine, based on its recent outcome."""
        if self._fixed_retries is not None:
            return self._fixed_retries
        outcomes = self._engine_outcomes.get(engine_id)
        if not outcomes:
            # No observation yet: do not duplicate an unproven request.  After
            # a transient failure, the next search gets one bounded retry.
            return 0
        if outcomes[-1] == "ok":
            return 0
        recent = list(outcomes)[-3:]
        return 1 if any(kind in _TRANSIENT_KINDS for kind in recent) else 0

    def record(self, meta: dict[str, Any]) -> None:
        """Learn from one completed search without growing memory unbounded."""
        first_result = meta.get("first_result_ms")
        if isinstance(first_result, (int, float)) and first_result >= 0:
            value = float(first_result)
            if self._first_result_ms is None:
                self._first_result_ms = value
            else:
                # A short EWMA reacts to a changed network without letting one
                # outlier permanently define the grace period.
                self._first_result_ms = self._first_result_ms * 0.7 + value * 0.3

        engines = meta.get("engines")
        if isinstance(engines, dict):
            for engine_id, status in engines.items():
                if not isinstance(engine_id, str) or not isinstance(status, dict):
                    continue
                kind = self._classify_outcome(status)
                outcomes = self._engine_outcomes.setdefault(
                    engine_id, deque(maxlen=8)
                )
                outcomes.append(kind)

        timeout_seen = False
        errors = meta.get("errors")
        if isinstance(errors, list):
            timeout_seen = any(
                isinstance(error, dict) and error.get("kind") in _TIMEOUT_KINDS
                for error in errors
            )
        if isinstance(engines, dict):
            timeout_seen = timeout_seen or any(
                isinstance(status, dict)
                and status.get("error_kind") in _TIMEOUT_KINDS
                for status in engines.values()
            )
        if timeout_seen:
            self._timeout_pressure = min(2, self._timeout_pressure + 1)
        else:
            self._timeout_pressure = max(0, self._timeout_pressure - 1)

    def reset(self) -> None:
        """Forget observations, for example when the user resets history."""
        self._first_result_ms = None
        self._timeout_pressure = 0
        self._engine_outcomes.clear()

    @staticmethod
    def _classify_outcome(status: dict[str, Any]) -> str:
        if status.get("online"):
            return "ok"
        kind = str(status.get("error_kind") or "error")
        if kind != "http":
            return kind
        raw_status = status.get("status")
        try:
            status_code = int(raw_status) if raw_status is not None else None
        except (TypeError, ValueError):
            status_code = None
        if is_transient_http_status(status_code):
            return "http_transient"
        return "http_deterministic"

    def snapshot(self, engine_count: int = 1, profile: str = "balanced") -> dict[str, Any]:
        """Effective values, exposed by the application status endpoint."""
        return {
            "max_concurrent_searches": self.concurrency(engine_count),
            "first_result_grace": self.first_result_grace(profile),
            "availability_history_size": self.availability_history_size,
            "adaptive_timeouts": self.adaptive_timeouts,
            "retry_policy": "réseau / HTTP transitoire uniquement",
            "observed_first_result_ms": (
                round(self._first_result_ms, 1)
                if self._first_result_ms is not None
                else None
            ),
        }