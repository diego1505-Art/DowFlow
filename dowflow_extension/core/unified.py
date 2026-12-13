"""Parallel unified search across independent Stremio engines.

Each engine has its own timeout. A failing engine never blocks the others; the
result contains partial streams plus per-engine latency/error diagnostics.
Temporary URL results are not cached by default (see ``ResultCache``).
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from typing import Any

from ..delivery.config import PreferencesConfig
from ..engines.base import EngineError
from ..engines.registry import EngineRegistry
from .availability import AvailabilityTracker
from .cache import ResultCache
from .performance import AdaptivePerformance, is_retryable_engine_failure
from .ranking import extract_features, filter_streams, rank_streams
from .reliability import ReliabilityStore


class UnifiedSearch:
    def __init__(
        self,
        registry: EngineRegistry,
        preferences: PreferencesConfig,
        reliability: ReliabilityStore | None = None,
        performance: AdaptivePerformance | None = None,
    ):
        self.registry = registry
        self.preferences = preferences
        self._reliability = reliability
        self._performance = performance or AdaptivePerformance()
        self._cache = ResultCache(
            max_entries=preferences.cache_max_entries,
            ttl=preferences.cache_ttl,
        )
        self._availability = AvailabilityTracker(self._performance.availability_history_size)
        self._inflight: dict[str, asyncio.Task] = {}
        self._active_searches = 0
        self._search_condition = asyncio.Condition()
        self._last_meta: dict[str, Any] = {}

    def update(
        self,
        registry: EngineRegistry,
        preferences: PreferencesConfig,
    ) -> None:
        self.registry = registry
        self.preferences = preferences
        self._cache = ResultCache(
            max_entries=preferences.cache_max_entries,
            ttl=preferences.cache_ttl,
        )
        self._availability = AvailabilityTracker(self._performance.availability_history_size)
        self._last_meta = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    def last_search(self) -> dict[str, Any]:
        return dict(self._last_meta)

    def reset_history(self) -> None:
        self._availability.clear()
        self._performance.reset()
        if self._reliability is not None:
            self._reliability.clear()

    def cache_status(self) -> dict[str, Any]:
        result_status = self._cache.status()
        return {
            **result_status,
            "enabled": self.preferences.cache_enabled,
            "stable_only": self.preferences.cache_stable_only,
            "url_ttl": self.preferences.cache_url_ttl,
            "result": result_status,
            "availability": self._availability.status(),
            "persistent": self._reliability.status() if self._reliability else None,
        }

    def resolved_profile(self) -> dict[str, float | str]:
        """Map a profile to effective search behavior.

        The grace is automatic and observed from previous searches.  The
        selected profile remains authoritative for the early-cancel ceiling:
        fast caps it, complete disables it, and balanced lets it adapt.  The
        complete profile also extends the global deadline enough to let every
        enabled engine reach its own timeout.
        """
        profile = self.preferences.search_profile
        grace = self._performance.first_result_grace(profile)
        overall = max(1.0, float(self.preferences.overall_timeout))
        if profile == "complete":
            engine_timeouts = [
                max(1.0, float(getattr(engine, "timeout", 20.0)))
                for engine in self.registry
                if engine.enabled and getattr(engine, "configured", True)
            ]
            overall = max(overall, max(engine_timeouts, default=0.0) + 2.0)
        return {
            "profile": profile,
            "first_result_grace": grace,
            "overall_timeout": overall,
        }

    def _cache_key(self, media_type: str, item_id: str) -> str:
        engines = ",".join(
            sorted(
                engine.engine_id
                for engine in self.registry
                if engine.enabled and getattr(engine, "configured", True)
            )
        )
        resolved = self.resolved_profile()
        digest = hashlib.sha1(
            (
                f"{media_type}|{item_id}|{engines}|"
                f"{resolved['profile']}|{resolved['first_result_grace']}|{resolved['overall_timeout']}|"
                f"{self.preferences.preferred_quality}|"
                f"{self.preferences.preferred_audio_languages}|"
                f"{self.preferences.preferred_subtitles}|"
                f"{self.preferences.max_results}"
            ).encode("utf-8")
        ).hexdigest()
        return digest

    async def search(
        self,
        media_type: str,
        item_id: str,
        *,
        bypass_cache: bool = False,
    ) -> dict[str, Any]:
        key = self._cache_key(media_type, item_id)
        if self.preferences.cache_enabled and not bypass_cache:
            cached = self._cache.get(key)
            if cached is not None:
                result = dict(cached)
                result["meta"] = dict(result.get("meta") or {})
                result["meta"]["cache_hit"] = True
                result["meta"]["elapsed_ms"] = 0
                return result

        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._run(media_type, item_id))
            self._inflight[key] = task

            def _cleanup(completed: asyncio.Task, *, cache_key: str = key) -> None:
                if self._inflight.get(cache_key) is completed:
                    self._inflight.pop(cache_key, None)

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)

    def _eligible_engines(self, media_type: str) -> list[Any]:
        return [
            engine
            for engine in self.registry
            if engine.enabled and getattr(engine, "configured", True) and engine.supports(media_type)
        ]

    @asynccontextmanager
    async def _search_slot(self, engine_count: int):
        """Adaptive counterpart of a semaphore.

        The limit is consulted at admission time, not captured when a caller
        starts waiting.  A timeout can therefore reduce concurrency before a
        queued search is admitted, without recreating UnifiedSearch.
        """
        async with self._search_condition:
            await self._search_condition.wait_for(
                lambda: self._active_searches
                < max(1, self._performance.concurrency(engine_count))
            )
            self._active_searches += 1
        try:
            yield
        finally:
            async with self._search_condition:
                self._active_searches -= 1
                self._search_condition.notify_all()

    async def _run(self, media_type: str, item_id: str) -> dict[str, Any]:
        engines = self._eligible_engines(media_type)
        async with self._search_slot(len(engines)):
            return await self._run_locked(media_type, item_id)

    async def _run_locked(self, media_type: str, item_id: str) -> dict[str, Any]:
        started = time.perf_counter()
        engines = self._eligible_engines(media_type)
        tasks = [
            asyncio.create_task(self._call_engine(engine, media_type, item_id))
            for engine in engines
        ]
        engine_by_task = {task: engine for task, engine in zip(tasks, engines)}
        pending: set[asyncio.Task] = set(tasks)
        streams: list[dict] = []
        statuses: dict[str, dict[str, Any]] = {}
        source_statuses: dict[str, dict[str, Any]] = {}
        errors: list[dict[str, Any]] = []
        latencies: dict[str, int] = {}
        pairs: list[tuple[str, dict]] = []
        first_result_ms: int | None = None
        soft_deadline: float | None = None
        timeout_kind = "overall_timeout"
        resolved = self.resolved_profile()
        grace = float(resolved["first_result_grace"])
        deadline = time.perf_counter() + float(resolved["overall_timeout"])

        while pending:
            now = time.perf_counter()
            remaining = min(deadline, soft_deadline) - now if soft_deadline is not None else deadline - now
            if remaining <= 0:
                timeout_kind = (
                    "first_result_grace"
                    if soft_deadline is not None and soft_deadline <= deadline
                    else "overall_timeout"
                )
                break
            done, pending = await asyncio.wait(
                pending,
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                timeout_kind = (
                    "first_result_grace"
                    if soft_deadline is not None and soft_deadline <= deadline
                    else "overall_timeout"
                )
                break
            for task in done:
                if task.cancelled():
                    continue
                try:
                    engine_id, engine_streams, engine_status, error, engine_pairs = task.result()
                except Exception as exc:  # defensive: an adapter bug must not break the addon
                    errors.append(
                        {"engine": "unknown", "kind": "unexpected", "message": str(exc)}
                    )
                    continue
                if first_result_ms is None and engine_streams:
                    first_result_ms = int((time.perf_counter() - started) * 1000)
                statuses[engine_id] = engine_status
                engine_sources = engine_status.get("sources")
                if isinstance(engine_sources, dict):
                    source_statuses.update(engine_sources)
                latencies[engine_id] = int(engine_status.get("latency_ms", 0))
                if error:
                    errors.append(error)
                streams.extend(engine_streams)
                pairs.extend(engine_pairs)
                if engine_streams and soft_deadline is None and grace > 0:
                    soft_deadline = time.perf_counter() + grace

        for task in pending:
            task.cancel()
            engine = engine_by_task.get(task)
            errors.append(
                {
                    "engine": engine.engine_id if engine else "unknown",
                    "label": engine.label if engine else "",
                    "kind": timeout_kind,
                    "message": (
                        "délai après le premier résultat dépassé"
                        if timeout_kind == "first_result_grace"
                        else "délai global dépassé"
                    ),
                }
            )
            enabled_sources = getattr(engine, "enabled_sources", None)
            names = enabled_sources() if callable(enabled_sources) else []
            for name in names:
                source_statuses.setdefault(
                    name,
                    {
                        "source": name,
                        "kind": timeout_kind,
                        "http_status": None,
                        "count": 0,
                        "latency_ms": 0,
                        "message": "délai dépassé avant la réponse",
                    },
                )
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        # Feature extraction is the only CPU-heavy local stage: compute it once
        # per stream and reuse it for filtering and ranking instead of running
        # the same regexes twice.
        features: dict[int, Any] = {}

        def _features(stream: dict):
            key = id(stream)
            cached = features.get(key)
            if cached is None:
                cached = extract_features(stream)
                features[key] = cached
            return cached

        filtered = filter_streams(streams, self.preferences, features_map=features)
        reliability = self._availability.scores(pairs)
        if self._reliability is not None:
            persistent = self._reliability.scores(pairs)
            reliability = {
                key: max(value, persistent.get(key, 0.5))
                for key, value in reliability.items()
            }
        ranked = rank_streams(
            filtered,
            self.preferences,
            engine_priorities=self.registry.priorities(),
            latency_ms=latencies,
            reliability=reliability,
            features_map=features,
        )
        max_results = max(1, int(self.preferences.max_results))
        ranked = ranked[:max_results]
        source_failed = any(
            status.get("kind") not in {"ok", "empty", "disabled"}
            for status in source_statuses.values()
        )
        meta = {
            "media_type": media_type,
            "item_id": item_id,
            "engines": statuses,
            "sources": source_statuses,
            "errors": errors,
            "counts": {
                "raw": len(streams),
                "filtered": len(filtered),
                "returned": len(ranked),
                "engines_attempted": len(engines),
                "engines_answered": len(statuses),
            },
            "partial": bool(errors) or bool(pending) or source_failed,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "first_result_ms": first_result_ms,
            "cache_hit": False,
            "profile": resolved,
        }
        self._last_meta = dict(meta)
        self._performance.record(meta)
        result = {"streams": ranked, "meta": meta}
        # A partial answer is missing an engine that is still starting or that
        # timed out.  Caching it would hide those sources for the whole TTL,
        # which is exactly what happens when the sources start with the page.
        if self.preferences.cache_enabled and ranked and not meta["partial"]:
            self._cache.set(
                self._cache_key(media_type, item_id),
                result,
                streams=ranked,
                stable_only=self.preferences.cache_stable_only,
                url_ttl=self.preferences.cache_url_ttl,
            )
        return result

    async def _call_engine(
        self,
        engine,
        media_type: str,
        item_id: str,
    ) -> tuple[str, list[dict], dict[str, Any], dict[str, Any] | None, list[tuple[str, dict]]]:
        started = time.perf_counter()
        status: dict[str, Any] = {
            "id": engine.engine_id,
            "label": engine.label,
            "online": True,
            "enabled": True,
            "message": "ok",
        }
        attempts = 1 + self._performance.retries_for(engine.engine_id)
        last_error: Exception | None = None
        for attempt in range(attempts):
            timeout = float(getattr(engine, "timeout", 30.0) or 30.0)
            adaptive = getattr(engine, "adaptive_timeout", None)
            if callable(adaptive):
                timeout = min(timeout, float(adaptive(timeout)))
            try:
                streams = await asyncio.wait_for(
                    engine.fetch_streams(media_type, item_id),
                    timeout=max(1.0, timeout),
                )
            except asyncio.TimeoutError:
                last_error = EngineError(
                    f"{engine.label}: délai dépassé ({timeout:g}s)",
                    kind="timeout",
                )
                if hasattr(engine, "note_error"):
                    engine.note_error(
                        "timeout",
                        str(last_error),
                        int((time.perf_counter() - started) * 1000),
                    )
                break
            except EngineError as exc:
                last_error = exc
                if attempt + 1 < attempts and is_retryable_engine_failure(
                    exc.kind, exc.status
                ):
                    await asyncio.sleep(0.15)
                    continue
                break
            except Exception as exc:
                last_error = exc
                break
            else:
                elapsed = int((time.perf_counter() - started) * 1000)
                status.update(
                    {
                        "online": True,
                        "message": "ok" if streams else "aucun flux",
                        "latency_ms": elapsed,
                        "count": len(streams),
                        "sources": dict(
                            getattr(engine, "source_statuses", {}) or {}
                        ),
                    }
                )
                self._availability.record_streams(engine.engine_id, streams, elapsed)
                if self._reliability is not None:
                    self._reliability.record_streams(engine.engine_id, streams, elapsed)
                return (
                    engine.engine_id,
                    streams,
                    status,
                    None,
                    [(engine.engine_id, stream) for stream in streams],
                )

        elapsed = int((time.perf_counter() - started) * 1000)
        if isinstance(last_error, EngineError):
            kind = last_error.kind
            status_code = last_error.status
            message = str(last_error)
        else:
            kind = "unexpected"
            status_code = None
            message = str(last_error) if last_error else "erreur inconnue"
        status.update(
            {
                "online": False,
                "message": message,
                "status": status_code,
                "error_kind": kind,
                "latency_ms": elapsed,
                "last_error": message,
                "last_error_kind": kind,
                "last_latency_ms": elapsed,
                "sources": dict(getattr(engine, "source_statuses", {}) or {}),
            }
        )
        if hasattr(engine, "note_error"):
            engine.note_error(kind, message, elapsed)
        self._availability.record_failure(engine.engine_id, kind)
        if self._reliability is not None:
            self._reliability.record_failure(engine.engine_id, kind)
        return (
            engine.engine_id,
            [],
            status,
            {
                "engine": engine.engine_id,
                "label": engine.label,
                "kind": kind,
                "status": status_code,
                "message": message,
            },
            [],
        )

    def performance_status(self) -> dict[str, Any]:
        engine_count = sum(
            1
            for engine in self.registry
            if engine.enabled and getattr(engine, "configured", True)
        )
        return self._performance.snapshot(engine_count, self.preferences.search_profile)

    async def status(self) -> dict[str, Any]:
        statuses = await self.registry.status_all()
        return {
            "engines": statuses,
            "cache": self.cache_status(),
            "reliability": self._reliability.status() if self._reliability else None,
            "preferences": self.preferences.public_dict(),
            "performance": self.performance_status(),
            "last_search": self._last_meta,
        }
