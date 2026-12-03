"""LocalSourceEngine: Torrentio, Zilean and Torznab through the Rust worker.

This engine is a normal ``UnifiedSearch`` participant: it returns the same
stream dictionaries as the Stremio engines, so normalization, cross-engine
deduplication and ranking stay exactly where they already are.  It never
orders results and never decides which source wins.

The worker is lazy: no process exists until this engine is enabled and a search
actually reaches it.  Per-source failures are collected and returned as data;
they never prevent the other engines (or the other sources) from answering.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from ..delivery.config import LocalSourcesConfig
from ..worker.broker import SourceBroker, SourceBrokerError, find_worker_binary
from .base import EngineError
from .normalize import normalize_streams

_IMDB_ID = re.compile(r"^(tt\d{5,10})(?::(\d+):(\d+))?$")
_INFO_HASH = re.compile(r"^[0-9a-fA-F]{40}$")

SOURCE_LABELS = {
    "torrentio": "Torrentio",
    "zilean": "Zilean",
    "torznab": "Torznab",
}

MetadataResolver = Callable[[str, str], Awaitable[dict[str, Any]]]


def _parse_item_id(item_id: str) -> tuple[str, int | None, int | None]:
    match = _IMDB_ID.match((item_id or "").strip())
    if match is None:
        return "", None, None
    season = int(match.group(2)) if match.group(2) else None
    episode = int(match.group(3)) if match.group(3) else None
    return match.group(1), season, episode


def _human_size(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    units = ("o", "Ko", "Mo", "Go", "To")
    index = 0
    while size >= 1024 and index < len(units) - 1:
        size /= 1024
        index += 1
    return f"{size:.1f} {units[index]}"


class LocalSourceEngine:
    engine_id = "local_sources"
    label = "MediaFusion Worker"

    def __init__(
        self,
        config: LocalSourcesConfig,
        *,
        broker: SourceBroker | None = None,
        metadata_resolver: MetadataResolver | None = None,
    ) -> None:
        self.config = config
        self._broker = broker
        self._metadata_resolver = metadata_resolver
        self._metadata_client: httpx.AsyncClient | None = None
        self._metadata_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.source_errors: list[dict[str, Any]] = []
        self.last_error = ""
        self.last_error_kind = ""
        self.last_latency_ms: int | None = None
        self.last_count: int | None = None
        self.last_at = 0.0
        self._latency_samples: list[float] = []

    # ── engine contract ────────────────────────────────────────────────
    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled and self.config.any_source_enabled)

    @property
    def configured(self) -> bool:
        # A missing binary is an engine failure reported at search time, not a
        # reason to silently drop the engine from the unified search.
        return self.enabled

    @property
    def base_url(self) -> str:
        """Worker location, shown by the engine diagnostics page."""
        if self._broker is not None and self._broker.binary is not None:
            return str(self._broker.binary)
        explicit = self.config.worker_path.strip()
        if explicit:
            return explicit
        found = find_worker_binary()
        return str(found) if found is not None else ""

    @property
    def configuration_hint(self) -> str:
        if not self.config.enabled:
            return "worker MediaFusion désactivé"
        if not self.config.any_source_enabled:
            return "aucune source MediaFusion activée"
        return ""

    @property
    def priority(self) -> int:
        return int(self.config.priority)

    @property
    def timeout(self) -> float:
        return float(self.config.timeout)

    @property
    def max_results(self) -> int:
        return int(self.config.max_results)

    def supports(self, media_type: str) -> bool:
        return media_type in {"movie", "series"} and self.enabled

    def adaptive_timeout(self, configured: float) -> float:
        if len(self._latency_samples) < 3:
            return float(configured)
        ordered = sorted(self._latency_samples)
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        return min(float(configured), max(8.0, p95 * 2.5))

    def note_error(self, kind: str, message: str, latency_ms: int | None = None) -> None:
        self.last_error = message
        self.last_error_kind = kind
        if latency_ms is not None:
            self.last_latency_ms = int(latency_ms)
        self.last_at = time.time()

    def note_success(self, count: int, latency_ms: int) -> None:
        self.last_error = ""
        self.last_error_kind = ""
        self.last_latency_ms = int(latency_ms)
        self.last_count = int(count)
        self.last_at = time.time()

    def worker(self) -> SourceBroker:
        if self._broker is None:
            binary = self.config.worker_path.strip() or find_worker_binary()
            self._broker = SourceBroker(
                binary=binary,
                idle_timeout=self.config.idle_timeout,
                request_timeout=self.config.source_timeout,
            )
        return self._broker

    async def aclose(self) -> None:
        if self._broker is not None:
            await self._broker.aclose()
        client, self._metadata_client = self._metadata_client, None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception:  # pragma: no cover - defensive
                pass

    # ── metadata ───────────────────────────────────────────────────────
    async def _metadata_client_instance(self) -> httpx.AsyncClient:
        client = self._metadata_client
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(6.0),
                follow_redirects=True,
                trust_env=False,
            )
            self._metadata_client = client
        return client

    async def _default_metadata(self, media_type: str, imdb_id: str) -> dict[str, Any]:
        base = self.config.metadata_url.rstrip("/")
        if not base:
            return {}
        url = f"{base}/meta/{quote(media_type, safe='')}/{quote(imdb_id, safe='')}.json"
        response = await (await self._metadata_client_instance()).get(url)
        if response.status_code != 200:
            return {}
        payload = response.json()
        meta = payload.get("meta") if isinstance(payload, dict) else None
        if not isinstance(meta, dict):
            return {}
        year = meta.get("year")
        if year is None:
            match = re.search(r"\d{4}", str(meta.get("releaseInfo") or ""))
            year = int(match.group(0)) if match else None
        else:
            try:
                year = int(str(year)[:4])
            except ValueError:
                year = None
        return {"title": str(meta.get("name") or "").strip(), "year": year}

    async def metadata(self, media_type: str, imdb_id: str) -> dict[str, Any]:
        cached = self._metadata_cache.get(f"{media_type}:{imdb_id}")
        if cached is not None and cached[0] > time.monotonic():
            return dict(cached[1])
        resolver = self._metadata_resolver or self._default_metadata
        try:
            resolved = await asyncio.wait_for(resolver(media_type, imdb_id), timeout=7.0)
        except Exception:
            resolved = {}
        if not isinstance(resolved, dict):
            resolved = {}
        meta = {
            "title": str(resolved.get("title") or "").strip(),
            "year": resolved.get("year"),
        }
        self._metadata_cache[f"{media_type}:{imdb_id}"] = (
            time.monotonic() + 600.0,
            meta,
        )
        return dict(meta)

    # ── request building ───────────────────────────────────────────────
    def enabled_sources(self) -> list[str]:
        sources: list[str] = []
        if self.config.torrentio_enabled:
            sources.append("torrentio")
        if self.config.zilean_enabled:
            sources.append("zilean")
        if self.config.torznab_enabled:
            sources.append("torznab")
        return sources

    def _payload(
        self,
        source: str,
        *,
        media_type: str,
        imdb_id: str,
        season: int | None,
        episode: int | None,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": "search",
            "source": source,
            "media_type": media_type,
            "imdb_id": imdb_id,
            "timeout_ms": int(min(self.config.source_timeout, self.config.timeout) * 1000),
        }
        title = str(meta.get("title") or "").strip()
        if title:
            payload["title"] = title
        year = meta.get("year")
        if isinstance(year, int):
            payload["year"] = year
        if media_type == "series" and season is not None and episode is not None:
            payload["season"] = season
            payload["episode"] = episode
        if source == "torrentio":
            payload["base_url"] = self.config.torrentio_url.rstrip("/")
        elif source == "zilean":
            # Zilean only exposes a title search; the hash is never presented
            # as a native lookup and no info_hash is sent.
            payload["base_url"] = self.config.zilean_url.rstrip("/")
        elif source == "torznab":
            payload["endpoint"] = {
                "id": "dowflow-local",
                "name": self.config.torznab_name or "Torznab",
                "url": self.config.torznab_url,
                "categories": list(self.config.torznab_categories),
            }
        return payload

    # ── conversion ─────────────────────────────────────────────────────
    def _file_index(
        self,
        item: dict[str, Any],
        season: int | None,
        episode: int | None,
    ) -> int:
        files = item.get("files")
        files = files if isinstance(files, list) else []
        if season is not None and episode is not None:
            for file in files:
                if not isinstance(file, dict):
                    continue
                if (
                    file.get("season_number") == season
                    and file.get("episode_number") == episode
                ):
                    try:
                        return int(file.get("file_index") or 0)
                    except (TypeError, ValueError):
                        return 0
        for file in files:
            if isinstance(file, dict):
                try:
                    return int(file.get("file_index") or 0)
                except (TypeError, ValueError):
                    return 0
        return 0

    def _to_stream(
        self,
        item: Any,
        *,
        source: str,
        season: int | None,
        episode: int | None,
    ) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        info_hash = str(item.get("info_hash") or "").strip()
        if not _INFO_HASH.match(info_hash):
            return None
        filename = str(item.get("name") or "").strip()
        quality = str(item.get("resolution") or item.get("quality") or "").strip()
        label = SOURCE_LABELS.get(source, source)
        lines = [filename] if filename else []
        details: list[str] = []
        if quality:
            details.append(quality)
        size = _human_size(item.get("size"))
        if size:
            details.append(size)
        seeders = item.get("seeders")
        if isinstance(seeders, int):
            details.append(f"{seeders} seeders")
        languages = item.get("languages")
        if isinstance(languages, list) and languages:
            details.append(" ".join(str(value) for value in languages[:4]))
        hdr = item.get("hdr")
        if isinstance(hdr, list) and hdr:
            details.append(" ".join(str(value) for value in hdr[:3]))
        if item.get("is_cached"):
            details.append("cache")
        if details:
            lines.append(" · ".join(details))
        stream: dict[str, Any] = {
            "name": f"{quality or 'vidéo'} · {label}",
            "title": "\n".join(lines),
            "infoHash": info_hash.lower(),
            "fileIdx": self._file_index(item, season, episode),
        }
        if filename:
            stream["behaviorHints"] = {"filename": filename}
        return stream

    # ── search ─────────────────────────────────────────────────────────
    async def fetch_streams(self, media_type: str, item_id: str) -> list[dict]:
        if not self.enabled:
            raise EngineError(f"{self.label}: désactivé", kind="disabled")
        imdb_id, season, episode = _parse_item_id(item_id)
        if not imdb_id:
            raise EngineError(
                f"{self.label}: identifiant IMDb requis ({item_id})",
                kind="unsupported_id",
            )
        sources = self.enabled_sources()
        if not sources:
            raise EngineError(
                f"{self.label}: aucune source activée", kind="unconfigured"
            )
        started = time.perf_counter()
        meta = await self.metadata(media_type, imdb_id)
        broker = self.worker()
        collected: list[dict] = []
        errors: list[dict[str, Any]] = []
        timeout = min(self.config.source_timeout, self.config.timeout)
        for source in sources:
            payload = self._payload(
                source,
                media_type=media_type,
                imdb_id=imdb_id,
                season=season,
                episode=episode,
                meta=meta,
            )
            try:
                answer = await broker.request(payload, timeout=timeout)
            except SourceBrokerError as exc:
                errors.append(
                    {
                        "source": source,
                        "kind": exc.kind,
                        "message": str(exc),
                    }
                )
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # defensive: one source must not break the rest
                errors.append(
                    {"source": source, "kind": "unexpected", "message": str(exc)}
                )
                continue
            items = answer.get("streams")
            items = items if isinstance(items, list) else []
            for item in items:
                stream = self._to_stream(
                    item, source=source, season=season, episode=episode
                )
                if stream is not None:
                    collected.append(stream)

        self.source_errors = errors
        normalized = normalize_streams(
            collected,
            engine=self.engine_id,
            label=self.label,
            max_streams=self.max_results,
        )
        elapsed = int((time.perf_counter() - started) * 1000)
        if not normalized and errors:
            detail = "; ".join(
                f"{entry['source']}: {entry['message']}" for entry in errors
            )
            self.note_error(errors[0]["kind"], detail, elapsed)
            raise EngineError(f"{self.label}: {detail}", kind=errors[0]["kind"])
        self._latency_samples.append(time.perf_counter() - started)
        self.note_success(len(normalized), elapsed)
        return normalized

    # ── diagnostics ────────────────────────────────────────────────────
    async def probe(
        self, media_type: str = "movie", item_id: str = "tt0012349"
    ) -> dict[str, Any]:
        """One real worker query, used by the configuration page tests."""
        started = time.perf_counter()
        try:
            streams = await asyncio.wait_for(
                self.fetch_streams(media_type, item_id), timeout=self.timeout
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
        del force
        broker = self.worker() if self.enabled else None
        error_kind = ""
        if not self.config.enabled:
            message, online = "désactivé", False
            error_kind = "disabled"
        elif not self.config.any_source_enabled:
            message, online = "aucune source activée", False
            error_kind = "disabled"
        else:
            online = bool(broker and broker.available)
            message = "worker prêt" if online else "worker introuvable"
            if not online:
                error_kind = "unavailable"
        return {
            "id": self.engine_id,
            "label": self.label,
            "enabled": bool(self.config.enabled),
            "configured": bool(self.configured),
            "online": online,
            "status": None,
            "priority": self.priority,
            "timeout": self.timeout,
            "max_results": self.max_results,
            "message": message,
            "configuration_hint": self.configuration_hint,
            "error_kind": error_kind,
            "last_error": self.last_error,
            "last_error_kind": self.last_error_kind,
            "last_latency_ms": self.last_latency_ms,
            "last_count": self.last_count,
            "last_at": int(self.last_at) if self.last_at else None,
            "manifest": None,
            "capabilities": {
                "resources": [{"name": "stream", "types": ["movie", "series"]}],
                "types": ["movie", "series"],
                "id_prefixes": ["tt"],
                "catalogs": [],
                "sources": {
                    "torrentio": self.config.torrentio_enabled,
                    "zilean": self.config.zilean_enabled,
                    "torznab": self.config.torznab_enabled,
                },
            },
            "worker": broker.status() if broker is not None else None,
            "sources": {
                "torrentio": {
                    "enabled": self.config.torrentio_enabled,
                    "url": self.config.torrentio_url,
                },
                "zilean": {
                    "enabled": self.config.zilean_enabled,
                    "url": self.config.zilean_url,
                },
                "torznab": {
                    "enabled": self.config.torznab_enabled,
                    "configured": bool(self.config.torznab_url),
                    "name": self.config.torznab_name,
                },
            },
            "source_errors": list(self.source_errors),
            "checked_at": int(time.time()),
        }

    async def status(self) -> dict[str, Any]:
        return await self.health()
