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
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from ..delivery.config import LocalSourcesConfig, TorznabIndexerConfig
from ..worker.broker import SourceBroker, SourceBrokerError, find_worker_binary, redact
from .base import EngineError
from .normalize import normalize_streams

_IMDB_ID = re.compile(r"^(tt\d{5,10})(?::(\d+):(\d+))?$")
_INFO_HASH = re.compile(r"^[0-9a-fA-F]{40}$")
_HASH_ITEM = re.compile(r"^hash:([0-9a-fA-F]{40})$")

SOURCE_LABELS = {
    "torrentio": "Torrentio",
    "zilean": "Zilean",
    "torznab": "Torznab",
    "dmm_hashlist": "DMM Hashlist",
}

# Every kind a source can report.  A valid search that found nothing is
# ``empty``; an error is never translated into ``ok`` or ``empty`` and an
# unavailable source is never presented as a successful zero-result search.
STATUS_KINDS = {
    "ok": "ok",
    "empty": "empty",
    "http_error": "http_error",
    "timeout": "timeout",
    "network_error": "network_error",
    "invalid_response": "invalid_response",
    "unsupported_id": "unsupported_id",
    "missing_config": "missing_config",
    # Brokers report transport/worker errors with their own names.
    "protocol": "invalid_response",
    "missing_payload": "invalid_response",
    "invalid_request": "invalid_response",
    "invalid_json": "invalid_response",
    "http_client": "network_error",
    "unknown_op": "invalid_response",
    "unknown_source": "invalid_response",
    "missing_base_url": "missing_config",
    "missing_endpoint": "missing_config",
    "unsupported_hash_lookup": "unsupported_id",
}


def _status_kind(kind: object) -> str:
    """Normalize a worker/broker error kind to a DowFlow status kind.

    Unknown broker kinds (for example ``unavailable`` or ``crash``) are kept
    verbatim: they are already distinct, actionable diagnostics and must not
    be flattened into a generic failure.
    """
    token = str(kind or "").strip().lower()
    if not token:
        return "invalid_response"
    return STATUS_KINDS.get(token, token)


def _describe_failure(entry: dict[str, Any]) -> str:
    """Human readable per-source failure used in the engine diagnostics."""
    source = str(entry.get("source") or "source")
    label = str(entry.get("label") or SOURCE_LABELS.get(source, source))
    kind = str(entry.get("kind") or "invalid_response")
    status = entry.get("http_status", entry.get("status"))
    if kind == "http_error":
        return f"{label} · HTTP {status}" if isinstance(status, int) else f"{label} · HTTP"
    if kind == "timeout":
        return f"{label} · délai dépassé"
    if kind == "network_error":
        return f"{label} · erreur réseau"
    if kind == "unsupported_id":
        return f"{label} · identifiant non pris en charge"
    if kind == "missing_config":
        return f"{label} · configuration incomplète"
    message = str(entry.get("message") or "").strip()
    return f"{label} · {message}" if message else f"{label} · {kind}"

MetadataResolver = Callable[[str, str], Awaitable[dict[str, Any]]]


def _parse_item_id(item_id: str) -> tuple[str, int | None, int | None, str]:
    value = (item_id or "").strip()
    info_hash = _HASH_ITEM.match(value)
    if info_hash is not None:
        return "", None, None, info_hash.group(1).lower()
    match = _IMDB_ID.match(value)
    if match is None:
        return "", None, None, ""
    season = int(match.group(2)) if match.group(2) else None
    episode = int(match.group(3)) if match.group(3) else None
    return match.group(1), season, episode, ""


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
        dmm_db_path: str | Path | None = None,
    ) -> None:
        self.config = config
        self._broker = broker
        self._metadata_resolver = metadata_resolver
        self._dmm_db_path = str(config.dmm_hashlist_db or dmm_db_path or "")
        self._metadata_client: httpx.AsyncClient | None = None
        self._metadata_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.source_errors: list[dict[str, Any]] = []
        self.source_statuses: dict[str, dict[str, Any]] = {}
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

    @property
    def dmm_db_path(self) -> str:
        return self._dmm_db_path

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
        if self.config.dmm_hashlist_enabled:
            sources.append("dmm_hashlist")
        indexers = self.enabled_indexers()
        if indexers:
            sources.append("torznab")
        return sources

    def enabled_indexers(self) -> list[TorznabIndexerConfig]:
        return [
            indexer
            for indexer in self.config.effective_torznab_indexers
            if indexer.enabled and indexer.url
        ]

    @staticmethod
    def _endpoint_payload(indexer: TorznabIndexerConfig) -> dict[str, Any]:
        return {
            "id": indexer.id,
            "name": indexer.name or "Torznab",
            "url": indexer.endpoint_url(),
            "categories": list(indexer.categories),
            "timeout_ms": int(indexer.timeout * 1000),
        }

    def _payload(
        self,
        source: str,
        *,
        media_type: str,
        imdb_id: str,
        season: int | None,
        episode: int | None,
        meta: dict[str, Any],
        indexers: list[TorznabIndexerConfig] | None = None,
        info_hash: str = "",
    ) -> dict[str, Any]:
        selected = indexers if indexers is not None else self.enabled_indexers()
        overall = min(self.config.source_timeout, self.config.timeout)
        if selected:
            overall = min(
                self.config.timeout,
                max(overall, max(indexer.timeout for indexer in selected) + 1.0),
            )
        payload: dict[str, Any] = {
            "op": "search",
            "source": source,
            "media_type": media_type,
            "imdb_id": imdb_id,
            "timeout_ms": int(overall * 1000),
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
        elif source == "torznab" and selected:
            endpoints = [self._endpoint_payload(indexer) for indexer in selected]
            # ``endpoint`` keeps compatibility with an older worker binary;
            # ``endpoints`` is what the multi-indexer worker scrapes in parallel.
            payload["endpoint"] = endpoints[0]
            payload["endpoints"] = endpoints
        elif source == "dmm_hashlist":
            payload["db_path"] = self.dmm_db_path
            if info_hash:
                payload["info_hash"] = info_hash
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
        if source == "torznab":
            # The Rust worker tags each stream with the endpoint name, so a
            # Prowlarr/Jackett result stays identifiable after aggregation.
            reported = str(item.get("source") or "").strip()[:80]
            if reported and reported.lower() != "torznab":
                label = reported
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
    async def resolve_metadata(
        self,
        info_hash: str,
        *,
        season: int | None = None,
        episode: int | None = None,
        filename: str = "",
        file_index: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Ask the existing worker for BEP-9 metadata for one infohash.

        This is deliberately separate from ``fetch_streams``: it does not use a
        scraper, Torrentio, Zilean, Torznab or DMM.  The answer is returned as
        data so the Source Manager can validate it before touching SQLite.
        """
        normalized = (info_hash or "").strip().lower()
        if not _INFO_HASH.match(normalized):
            return {
                "ok": False,
                "error": {
                    "code": "invalid_info_hash",
                    "message": "infohash SHA-1 de 40 caractères hexadécimaux attendu",
                },
            }
        budget = float(timeout if timeout is not None else self.config.timeout)
        budget = max(1.0, min(budget, 60.0))
        payload: dict[str, Any] = {
            "op": "metadata",
            "info_hash": normalized,
            "timeout_ms": int(budget * 1000),
        }
        if season is not None:
            payload["season"] = int(season)
        if episode is not None:
            payload["episode"] = int(episode)
        if filename.strip():
            payload["filename"] = filename.strip()[:500]
        if file_index is not None:
            payload["file_index"] = int(file_index)
        try:
            return await self.worker().request(payload, timeout=budget + 2.0)
        except SourceBrokerError as exc:
            return {
                "ok": False,
                "error": {
                    "code": str(getattr(exc, "code", "") or exc.kind or "metadata_error"),
                    "message": redact(str(exc)),
                },
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # defensive: a metadata failure stays local
            return {
                "ok": False,
                "error": {
                    "code": "metadata_error",
                    "message": redact(str(exc)),
                },
            }

    @staticmethod
    def _base_status(source: str, label: str | None = None) -> dict[str, Any]:
        return {
            "source": source,
            "label": label or SOURCE_LABELS.get(source, source),
            "kind": "invalid_response",
            "http_status": None,
            "count": 0,
            "latency_ms": 0,
            "message": "",
        }

    async def _query_source(
        self,
        broker: SourceBroker,
        payload: dict[str, Any],
        *,
        source: str,
        season: int | None,
        episode: int | None,
        timeout: float,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
        """Run one worker query and keep a failure confined to its status."""
        status = self._base_status(source)
        source_started = time.perf_counter()
        try:
            answer = await broker.request(payload, timeout=timeout)
        except SourceBrokerError as exc:
            broker_kind = str(getattr(exc, "kind", "") or "")
            # The broker wraps a worker ``ok=false`` answer; its ``code`` is the
            # real source failure (http_error, network_error...).
            if broker_kind == "worker_error":
                broker_kind = str(getattr(exc, "code", "") or "invalid_response")
            status.update(
                kind=_status_kind(broker_kind),
                http_status=getattr(exc, "status", None),
                latency_ms=int((time.perf_counter() - source_started) * 1000),
                message=redact(str(exc)),
            )
            return status, [], None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # defensive: one source must not break the rest
            status.update(
                kind="invalid_response",
                latency_ms=int((time.perf_counter() - source_started) * 1000),
                message=redact(str(exc)),
            )
            return status, [], None

        outcome = answer.get("outcome")
        outcome = outcome if isinstance(outcome, dict) else {}
        items = answer.get("streams")
        items = items if isinstance(items, list) else []
        status["latency_ms"] = int((time.perf_counter() - source_started) * 1000)
        http_status = outcome.get("http_status")
        if isinstance(http_status, int):
            status["http_status"] = http_status
        if answer.get("ok") is False:
            error = answer.get("error")
            error = error if isinstance(error, dict) else {}
            status.update(
                kind=_status_kind(outcome.get("kind") or error.get("code")),
                message=redact(
                    str(
                        outcome.get("message")
                        or error.get("message")
                        or "source indisponible"
                    )
                ),
            )
            return status, [], answer

        streams: list[dict] = []
        for item in items:
            stream = self._to_stream(
                item, source=source, season=season, episode=episode
            )
            if stream is not None:
                streams.append(stream)
        status.update(
            kind="ok" if streams else "empty",
            count=len(streams),
            message=redact(str(outcome.get("message") or "")) if streams else "aucun flux",
        )
        return status, streams, answer

    def _apply_indexer_reports(
        self,
        answer: dict[str, Any] | None,
        *,
        indexers: list[TorznabIndexerConfig],
        aggregate: dict[str, Any],
        statuses: dict[str, dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> None:
        """Attach the worker's per-indexer outcomes to the Torznab source."""
        reports = (answer or {}).get("indexers")
        reports = reports if isinstance(reports, list) else []
        by_id: dict[str, dict[str, Any]] = {
            str(report.get("id") or ""): report
            for report in reports
            if isinstance(report, dict)
        }
        if not reports:
            # Older worker binary: the aggregate answer is the only signal.
            for indexer in indexers:
                statuses[f"torznab:{indexer.id}"] = {
                    **aggregate,
                    "source": f"torznab:{indexer.id}",
                    "label": indexer.name,
                    "message": aggregate["message"] or aggregate["kind"],
                }
            if aggregate["kind"] not in {"ok", "empty"}:
                errors.append(
                    {
                        "source": "torznab",
                        "kind": aggregate["kind"],
                        "message": aggregate["message"],
                    }
                )
            return

        per_indexer: list[dict[str, Any]] = []
        for indexer in indexers:
            report = by_id.get(indexer.id)
            if report is None:
                status = {
                    **self._base_status(f"torznab:{indexer.id}", indexer.name),
                    "kind": "invalid_response",
                    "latency_ms": aggregate["latency_ms"],
                    "message": "aucun diagnostic retourné par le worker",
                }
            else:
                raw_kind = str(report.get("kind") or "").strip().lower()
                count = report.get("streams", report.get("count", 0))
                try:
                    count = int(count)
                except (TypeError, ValueError):
                    count = 0
                if raw_kind in {"", "ok", "empty"}:
                    kind = "ok" if count > 0 else "empty"
                    http_status = None
                    message = "" if count > 0 else "aucun flux"
                else:
                    kind = _status_kind(raw_kind)
                    http_status = report.get("http_status")
                    message = redact(str(report.get("message") or kind))
                status = {
                    "source": f"torznab:{indexer.id}",
                    "label": indexer.name,
                    "kind": kind,
                    "http_status": http_status if isinstance(http_status, int) else None,
                    "count": max(0, count) if kind == "ok" else 0,
                    "latency_ms": aggregate["latency_ms"],
                    "message": message,
                }
            statuses[status["source"]] = status
            per_indexer.append(status)
            if status["kind"] not in {"ok", "empty"}:
                errors.append(
                    {
                        "source": status["source"],
                        "kind": status["kind"],
                        "message": status["message"],
                    }
                )

        good = [status for status in per_indexer if status["kind"] == "ok"]
        empty = [status for status in per_indexer if status["kind"] == "empty"]
        failed = [status for status in per_indexer if status["kind"] not in {"ok", "empty"}]
        if good:
            aggregate.update(
                kind="ok",
                count=sum(status["count"] for status in good),
                message="",
                http_status=None,
            )
        elif empty:
            aggregate.update(kind="empty", count=0, message="aucun flux", http_status=None)
        elif failed:
            first = failed[0]
            aggregate.update(
                kind=first["kind"],
                count=0,
                message=first["message"],
                http_status=first.get("http_status"),
            )

    async def fetch_streams(self, media_type: str, item_id: str) -> list[dict]:
        if not self.enabled:
            raise EngineError(f"{self.label}: désactivé", kind="disabled")
        imdb_id, season, episode, info_hash = _parse_item_id(item_id)
        if not imdb_id and not info_hash:
            raise EngineError(
                f"{self.label}: identifiant IMDb ou hash: requis ({item_id})",
                kind="unsupported_id",
            )
        sources = self.enabled_sources()
        if info_hash:
            if not self.config.dmm_hashlist_enabled:
                raise EngineError(
                    f"{self.label}: source DMM Hashlist désactivée",
                    kind="disabled",
                )
            sources = ["dmm_hashlist"]
        if not sources:
            raise EngineError(
                f"{self.label}: aucune source activée", kind="unconfigured"
            )
        started = time.perf_counter()
        meta = {} if info_hash else await self.metadata(media_type, imdb_id)
        broker = self.worker()
        indexers = self.enabled_indexers()
        timeout = min(self.config.source_timeout, self.config.timeout)
        if indexers:
            timeout = min(
                self.config.timeout,
                max(timeout, max(indexer.timeout for indexer in indexers) + 1.0),
            )

        jobs: list[tuple[str, dict[str, Any]]] = []
        for source in sources:
            jobs.append(
                (
                    source,
                    self._payload(
                        source,
                        media_type=media_type,
                        imdb_id=imdb_id,
                        season=season,
                        episode=episode,
                        meta=meta,
                        indexers=indexers if source == "torznab" else None,
                        info_hash=info_hash,
                    ),
                )
            )

        # Torrentio, Zilean and the Torznab source are launched together.  The
        # worker itself queries every Torznab endpoint concurrently; all
        # failures stay confined to the source/indexer that produced them.
        results = await asyncio.gather(
            *(
                self._query_source(
                    broker,
                    payload,
                    source=source,
                    season=season,
                    episode=episode,
                    timeout=timeout,
                )
                for source, payload in jobs
            ),
            return_exceptions=True,
        )

        collected: list[dict] = []
        errors: list[dict[str, Any]] = []
        statuses: dict[str, dict[str, Any]] = {}
        for (source, _payload), result in zip(jobs, results):
            if isinstance(result, BaseException):
                status = {
                    **self._base_status(source),
                    "kind": "invalid_response",
                    "message": redact(str(result)),
                }
                answer: dict[str, Any] | None = None
                streams: list[dict] = []
            else:
                status, streams, answer = result
            statuses[source] = status
            collected.extend(streams)
            if source != "torznab" or not indexers:
                if status["kind"] not in {"ok", "empty"}:
                    errors.append(
                        {
                            "source": source,
                            "kind": status["kind"],
                            "message": status["message"],
                        }
                    )
            if source == "torznab" and indexers:
                self._apply_indexer_reports(
                    answer,
                    indexers=indexers,
                    aggregate=status,
                    statuses=statuses,
                    errors=errors,
                )

        # A configured but disabled indexer keeps a visible diagnostic.
        for indexer in self.config.effective_torznab_indexers:
            key = f"torznab:{indexer.id}"
            if key not in statuses:
                statuses[key] = {
                    "source": key,
                    "label": indexer.name,
                    "kind": "disabled" if not indexer.enabled else "missing_config",
                    "http_status": None,
                    "count": 0,
                    "latency_ms": 0,
                    "message": (
                        "indexeur désactivé"
                        if not indexer.enabled
                        else "URL d'indexeur absente"
                    ),
                }

        # Disabled sources keep a visible status instead of disappearing from
        # the diagnostics.
        for name, label in SOURCE_LABELS.items():
            if name == "dmm_hashlist" and not self.config.dmm_hashlist_enabled:
                # DMM is optional: a disabled additive source must not change
                # the diagnostics of an existing search.
                continue
            if name in statuses:
                continue
            statuses[name] = {
                "source": name,
                "label": label,
                "kind": "disabled",
                "http_status": None,
                "count": 0,
                "latency_ms": 0,
                "message": "source désactivée",
            }

        self.source_errors = errors
        self.source_statuses = statuses
        normalized = normalize_streams(
            collected,
            engine=self.engine_id,
            label=self.label,
            max_streams=self.max_results,
        )
        elapsed = int((time.perf_counter() - started) * 1000)
        answered = any(
            status["kind"] in {"ok", "empty"} and not status["source"].startswith("torznab:")
            for status in statuses.values()
        ) or any(
            status["kind"] in {"ok", "empty"}
            for key, status in statuses.items()
            if key.startswith("torznab:")
        )
        if not normalized and errors and not answered:
            detail = "; ".join(
                _describe_failure(status)
                for key, status in statuses.items()
                if key in SOURCE_LABELS
                and status["kind"] not in {"ok", "empty", "disabled"}
            ) or "; ".join(
                _describe_failure(status)
                for status in statuses.values()
                if status["kind"] not in {"ok", "empty", "disabled"}
            )
            self.note_error(errors[0]["kind"], detail, elapsed)
            raise EngineError(
                f"{self.label}: {detail}",
                kind=errors[0]["kind"],
                status=statuses.get(errors[0]["source"], {}).get("http_status"),
            )
        self._latency_samples.append(time.perf_counter() - started)
        self.note_success(len(normalized), elapsed)
        return normalized

    async def probe_indexer(
        self,
        indexer: TorznabIndexerConfig,
        media_type: str = "movie",
        item_id: str = "tt0012349",
    ) -> dict[str, Any]:
        """Test one indexer directly, even when the source is disabled."""
        imdb_id, season, episode, _info_hash = _parse_item_id(item_id)
        if not imdb_id:
            return {
                "id": indexer.id,
                "label": indexer.name,
                "ok": False,
                "kind": "unsupported_id",
                "count": 0,
                "latency_ms": 0,
                "message": "identifiant IMDb requis",
            }
        if not indexer.url:
            return {
                "id": indexer.id,
                "label": indexer.name,
                "ok": False,
                "kind": "missing_config",
                "count": 0,
                "latency_ms": 0,
                "message": "URL d'indexeur absente",
            }
        meta = await self.metadata(media_type, imdb_id)
        timeout = min(self.config.timeout, indexer.timeout + 1.0)
        payload = self._payload(
            "torznab",
            media_type=media_type,
            imdb_id=imdb_id,
            season=season,
            episode=episode,
            meta=meta,
            indexers=[indexer],
        )
        payload["timeout_ms"] = int(timeout * 1000)
        status, streams, answer = await self._query_source(
            self.worker(),
            payload,
            source="torznab",
            season=season,
            episode=episode,
            timeout=timeout,
        )
        probe_statuses: dict[str, dict[str, Any]] = {"torznab": status}
        probe_errors: list[dict[str, Any]] = []
        self._apply_indexer_reports(
            answer,
            indexers=[indexer],
            aggregate=status,
            statuses=probe_statuses,
            errors=probe_errors,
        )
        final = probe_statuses.get(f"torznab:{indexer.id}", status)
        self.source_statuses[f"torznab:{indexer.id}"] = final
        self.source_statuses["torznab"] = status
        self.source_errors = probe_errors
        return {
            "id": indexer.id,
            "label": indexer.name,
            "ok": final["kind"] in {"ok", "empty"},
            "kind": final["kind"],
            "http_status": final.get("http_status"),
            "count": final.get("count", 0),
            "latency_ms": status.get("latency_ms", 0),
            "message": final.get("message", ""),
            "sample": [
                {"name": stream.get("name"), "title": str(stream.get("title") or "")[:120]}
                for stream in streams[:3]
            ],
        }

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
        worker_status = None
        if broker is not None:
            raw_status = broker.status()
            worker_status = {
                **raw_status,
                "last_error": redact(str(raw_status.get("last_error") or "")),
                "stderr_tail": [
                    redact(line) for line in raw_status.get("stderr_tail", [])
                ],
            }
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
                "id_prefixes": ["tt", "hash"] if self.config.dmm_hashlist_enabled else ["tt"],
                "catalogs": [],
                "sources": {
                    "torrentio": self.config.torrentio_enabled,
                    "zilean": self.config.zilean_enabled,
                    "dmm_hashlist": self.config.dmm_hashlist_enabled,
                    "torznab": any(
                        indexer.enabled
                        for indexer in self.config.effective_torznab_indexers
                    ),
                },
            },
            "worker": worker_status,
            "sources": {
                "torrentio": {
                    "enabled": self.config.torrentio_enabled,
                    "url": self.config.torrentio_url,
                },
                "zilean": {
                    "enabled": self.config.zilean_enabled,
                    "url": self.config.zilean_url,
                },
                "dmm_hashlist": {
                    "enabled": self.config.dmm_hashlist_enabled,
                    "configured": bool(self.dmm_db_path),
                    "database": self.dmm_db_path,
                },
                "torznab": {
                    "enabled": any(
                        indexer.enabled
                        for indexer in self.config.effective_torznab_indexers
                    ),
                    "configured": any(
                        indexer.configured
                        for indexer in self.config.effective_torznab_indexers
                    ),
                    "name": self.config.torznab_name,
                    "count": len(self.config.effective_torznab_indexers),
                },
            },
            "indexers": [
                {
                    **indexer.public_dict(),
                    "status": dict(
                        self.source_statuses.get(f"torznab:{indexer.id}") or {}
                    ),
                }
                for indexer in self.config.effective_torznab_indexers
            ],
            "source_errors": list(self.source_errors),
            "source_statuses": {
                name: dict(status) for name, status in self.source_statuses.items()
            },
            "checked_at": int(time.time()),
        }

    async def status(self) -> dict[str, Any]:
        return await self.health()
