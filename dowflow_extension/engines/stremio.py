"""Generic Stremio HTTP adapter.

Comet, WAStream and LooStream all expose the Stremio addon protocol.  Keeping a
single protocol adapter avoids copying their scrapers, proxy code or data
models while still allowing engine-specific labels and capabilities.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any
from urllib.parse import quote

import httpx

from ..delivery.config import EngineConfig
from .base import EngineError
from .normalize import normalize_streams


def _base_url(value: str) -> str:
    candidate = (value or "").strip().rstrip("/")
    if candidate.endswith("/manifest.json"):
        candidate = candidate[: -len("/manifest.json")]
    return candidate.rstrip("/")


class StremioEngine:
    engine_id = "stremio"
    label = "Stremio"

    def __init__(self, config: EngineConfig):
        self.config = config
        self.base_url = _base_url(config.url)
        self._manifest_cache: dict[str, Any] | None = None
        self._manifest_at = 0.0
        self._health_cache: dict[str, Any] | None = None
        self._health_at = 0.0
        self._latency_samples: deque[float] = deque(maxlen=20)
        # One pooled client per engine: a new client per request discarded the
        # TCP/TLS connection and added a handshake to every search.
        self._client_instance: httpx.AsyncClient | None = None
        self._client_loop: Any = None
        self.last_error = ""
        self.last_error_kind = ""
        self.last_latency_ms: int | None = None
        self.last_count: int | None = None
        self.last_at = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled and self.base_url)

    @property
    def configured(self) -> bool:
        """True when the engine has everything it needs to answer.

        A user may enable an optional engine without its credentials: it must
        then stay out of searches instead of failing on every request.
        """
        return bool(self.base_url)

    @property
    def configuration_hint(self) -> str:
        """What is missing, in user terms, when ``configured`` is false."""
        return "URL non configurée"

    @property
    def public_url(self) -> str:
        """URL safe to expose in status; overridden by URL-encoded engines."""
        return self.base_url

    @property
    def priority(self) -> int:
        return int(self.config.priority)

    @property
    def timeout(self) -> float:
        return float(self.config.timeout)

    @property
    def max_results(self) -> int:
        return int(self.config.max_results)

    def adaptive_timeout(self, configured: float) -> float:
        """Conservative timeout derived from recent successful latency.

        The configured value always remains the upper bound; no sample is used
        until at least three successful stream requests exist.
        """
        if len(self._latency_samples) < 3:
            return float(configured)
        ordered = sorted(self._latency_samples)
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        return min(float(configured), max(6.0, p95 * 2.5))

    def _client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        client = self._client_instance
        if client is not None and self._client_loop is not loop:
            # A pooled connection belongs to its event loop.  A new loop (test
            # client, reload, threaded server) must not reuse it.
            self._client_instance = None
            self._client_loop = None
            client = None
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=True,
                trust_env=False,
                limits=httpx.Limits(
                    max_connections=16,
                    max_keepalive_connections=8,
                    keepalive_expiry=30.0,
                ),
            )
            self._client_instance = client
            self._client_loop = loop
        return client

    async def aclose(self) -> None:
        client = self._client_instance
        loop = self._client_loop
        self._client_instance = None
        self._client_loop = None
        if client is None or client.is_closed:
            return
        if loop is not None and loop is not asyncio.get_running_loop():
            return  # its loop is gone; the socket is reclaimed by the runtime
        try:
            await client.aclose()
        except Exception:  # pragma: no cover - defensive
            pass

    def note_error(self, kind: str, message: str, latency_ms: int | None = None) -> None:
        self.last_error = message
        self.last_error_kind = kind
        if latency_ms is not None:
            self.last_latency_ms = int(latency_ms)
        self.last_at = time.time()
        self._health_cache = None

    def note_success(self, count: int, latency_ms: int) -> None:
        self.last_error = ""
        self.last_error_kind = ""
        self.last_latency_ms = int(latency_ms)
        self.last_count = int(count)
        self.last_at = time.time()
        # A real request just refreshed the numbers: the cached /health answer
        # would otherwise keep serving the pre-test values to the page.
        self._health_cache = None

    async def _request_json(self, path: str) -> Any:
        if not self.base_url:
            raise EngineError("URL du moteur non configurée", kind="config")
        url = f"{self.base_url}{path}"
        try:
            async with asyncio.timeout(self.timeout):
                response = await self._client().get(url)
        except TimeoutError as exc:
            await self.aclose()
            raise EngineError(
                f"{self.label}: délai dépassé ({self.timeout:g}s)",
                kind="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            await self.aclose()
            raise EngineError(f"{self.label}: injoignable ({exc})", kind="network") from exc
        if response.status_code != 200:
            raise EngineError(
                f"{self.label}: HTTP {response.status_code}",
                kind="http",
                status=response.status_code,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise EngineError(f"{self.label}: JSON invalide", kind="invalid") from exc

    async def manifest(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._manifest_cache is not None and now - self._manifest_at < 300:
            return self._manifest_cache
        payload = await self._request_json("/manifest.json")
        if not isinstance(payload, dict) or not payload.get("id"):
            raise EngineError(f"{self.label}: manifeste invalide", kind="invalid")
        self._manifest_cache = payload
        self._manifest_at = now
        return payload

    def capabilities_from_manifest(self, manifest: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(manifest, dict):
            return {"resources": [], "types": [], "id_prefixes": [], "catalogs": []}
        resources = []
        for resource in manifest.get("resources", []) or []:
            if isinstance(resource, str):
                resources.append({"name": resource, "types": []})
            elif isinstance(resource, dict) and resource.get("name"):
                resources.append(
                    {
                        "name": resource.get("name"),
                        "types": list(resource.get("types") or []),
                    }
                )
        return {
            "resources": resources,
            "types": list(manifest.get("types") or []),
            "id_prefixes": list(manifest.get("idPrefixes") or []),
            "catalogs": list(manifest.get("catalogs") or []),
        }

    async def capabilities(self) -> dict[str, Any]:
        try:
            return self.capabilities_from_manifest(await self.manifest())
        except EngineError:
            return self.capabilities_from_manifest(None)

    def supports(self, media_type: str) -> bool:
        if self._manifest_cache is None:
            return True
        capabilities = self.capabilities_from_manifest(self._manifest_cache)
        types = set(capabilities["types"])
        for resource in capabilities["resources"]:
            types.update(resource.get("types") or [])
        return not types or media_type in types

    async def fetch_streams(self, media_type: str, item_id: str) -> list[dict]:
        if not self.enabled:
            raise EngineError(f"{self.label}: désactivé", kind="disabled")
        if not self.configured:
            raise EngineError(
                f"{self.label}: non configuré ({self.configuration_hint})",
                kind="unconfigured",
            )
        started = time.perf_counter()
        path = (
            f"/stream/{quote(media_type, safe='')}/"
            f"{quote(item_id, safe=':')}.json"
        )
        payload = await self._request_json(path)
        if isinstance(payload, list):
            raw_streams = payload
        elif isinstance(payload, dict):
            raw_streams = payload.get("streams")
        else:
            raw_streams = None
        if raw_streams is None:
            raise EngineError(f"{self.label}: réponse sans liste de flux", kind="invalid")
        if not isinstance(raw_streams, list):
            raise EngineError(f"{self.label}: liste de flux invalide", kind="invalid")
        self._latency_samples.append(time.perf_counter() - started)
        streams = normalize_streams(
            raw_streams,
            engine=self.engine_id,
            label=self.label,
            max_streams=self.max_results,
        )
        self.note_success(len(streams), int((time.perf_counter() - started) * 1000))
        return streams

    async def probe(self, media_type: str = "movie", item_id: str = "tt0012349") -> dict[str, Any]:
        """Run one real stream request and report what the engine answered."""
        started = time.perf_counter()
        try:
            streams = await asyncio.wait_for(
                self.fetch_streams(media_type, item_id),
                timeout=max(1.0, self.timeout),
            )
        except asyncio.TimeoutError:
            elapsed = int((time.perf_counter() - started) * 1000)
            self.note_error("timeout", f"délai dépassé ({self.timeout:g}s)", elapsed)
            return {
                "id": self.engine_id,
                "label": self.label,
                "ok": False,
                "count": 0,
                "latency_ms": elapsed,
                "error": f"délai dépassé ({self.timeout:g}s)",
                "error_kind": "timeout",
            }
        except EngineError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            self.note_error(exc.kind, str(exc), elapsed)
            return {
                "id": self.engine_id,
                "label": self.label,
                "ok": False,
                "count": 0,
                "latency_ms": elapsed,
                "error": str(exc),
                "error_kind": exc.kind,
            }
        except Exception as exc:  # defensive: never break the diagnostic endpoint
            elapsed = int((time.perf_counter() - started) * 1000)
            self.note_error("unexpected", str(exc), elapsed)
            return {
                "id": self.engine_id,
                "label": self.label,
                "ok": False,
                "count": 0,
                "latency_ms": elapsed,
                "error": str(exc),
                "error_kind": "unexpected",
            }
        return {
            "id": self.engine_id,
            "label": self.label,
            "ok": True,
            "count": len(streams),
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": "" if streams else "aucun flux retourné",
            "error_kind": "" if streams else "empty",
            "sample": [
                {"name": stream.get("name"), "title": str(stream.get("title") or "")[:120]}
                for stream in streams[:3]
            ],
        }

    async def health(self, *, force: bool = False) -> dict[str, Any]:
        if not self.config.enabled:
            return self._status(
                online=False,
                status=None,
                message="désactivé",
                manifest=None,
            )
        if not self.base_url:
            return self._status(
                online=False,
                status=None,
                message="URL non configurée",
                manifest=None,
            )
        if not self.configured:
            return self._status(
                online=False,
                status=None,
                # The short reason fits one table cell; the missing pieces
                # stay in ``configuration_hint`` for the detail column.
                message="non configuré",
                manifest=None,
                error_kind="unconfigured",
            )
        now = time.monotonic()
        if not force and self._health_cache is not None and now - self._health_at < 10:
            return dict(self._health_cache)
        try:
            manifest = await self.manifest(force=force)
        except EngineError as exc:
            state = self._status(
                online=False,
                status=exc.status,
                message=str(exc),
                manifest=None,
                error_kind=exc.kind,
            )
        else:
            state = self._status(
                online=True,
                status=200,
                message="en ligne",
                manifest=manifest,
            )
        self._health_cache = state
        self._health_at = now
        return dict(state)

    def _status(
        self,
        *,
        online: bool,
        status: int | None,
        message: str,
        manifest: dict[str, Any] | None,
        error_kind: str = "",
    ) -> dict[str, Any]:
        return {
            "id": self.engine_id,
            "label": self.label,
            "enabled": bool(self.config.enabled),
            "configured": bool(self.configured),
            "url": self.public_url,
            "online": online,
            "status": status,
            "priority": self.priority,
            "timeout": self.timeout,
            "max_results": self.max_results,
            "message": message,
            "configuration_hint": self.configuration_hint if not self.configured else "",
            "error_kind": error_kind,
            "last_error": self.last_error,
            "last_error_kind": self.last_error_kind,
            "last_latency_ms": self.last_latency_ms,
            "last_count": self.last_count,
            "last_at": int(self.last_at) if self.last_at else None,
            "manifest": {
                "id": manifest.get("id"),
                "name": manifest.get("name"),
                "version": manifest.get("version"),
                "description": manifest.get("description"),
            }
            if isinstance(manifest, dict)
            else None,
            "capabilities": self.capabilities_from_manifest(manifest),
            "checked_at": int(time.time()),
        }

    async def status(self) -> dict[str, Any]:
        return await self.health()
