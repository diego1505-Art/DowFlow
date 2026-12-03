"""Persistent local configuration for DowFlow Extension.

Nothing in this module performs network I/O.  A missing, unreadable or invalid
configuration file falls back to safe local defaults so that an optional
integration can never prevent the addon from starting.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = ROOT / "data" / "dowflow-extension.json"
DEFAULT_DOMAINS: tuple[str, ...] = ()


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on", "oui"}:
            return True
        if lowered in {"0", "false", "no", "off", "non"}:
            return False
    return default


def _as_int(value: Any, default: int, minimum: int = 0, maximum: int = 1_000_000) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _as_float(value: Any, default: float, minimum: float = 1.0, maximum: float = 600.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _as_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    candidate = value.strip().rstrip("/")
    if not candidate:
        return ""
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    return candidate


def _normalize_domain(value: str) -> str:
    candidate = value.strip().lower().rstrip(".")
    if not candidate:
        return ""
    if "://" in candidate:
        try:
            candidate = urlsplit(candidate).hostname or ""
        except ValueError:
            return ""
    candidate = candidate.lstrip("*.").lstrip(".")
    if "/" in candidate or "\\" in candidate or ":" in candidate:
        return ""
    if not candidate or candidate == "localhost":
        return ""
    try:
        candidate = candidate.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return candidate


def _as_domains(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        raw = value.replace(",", "\n").splitlines()
    elif isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        raw = []
    domains: list[str] = []
    for item in raw:
        normalized = _normalize_domain(item)
        if normalized and normalized not in domains:
            domains.append(normalized)
    return tuple(domains)


def _as_text_tuple(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        raw = value.replace(",", "\n").splitlines()
    elif isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        raw = []
    result: list[str] = []
    for item in raw:
        normalized = item.strip().lower()
        if normalized and normalized not in result:
            result.append(normalized)
    return tuple(result)


def _as_profile(value: Any, default: str = "balanced") -> str:
    normalized = str(value or "").strip().lower()
    aliases = {
        "rapide": "fast",
        "rapid": "fast",
        "equilibre": "balanced",
        "équilibré": "balanced",
        "equilibre": "balanced",
        "complet": "complete",
        "full": "complete",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized if normalized in {"fast", "balanced", "complete"} else default


def _as_quality(value: Any, default: str = "auto") -> str:
    normalized = str(value or "").strip().lower()
    aliases = {"4k": "2160p", "uhd": "2160p", "fullhd": "1080p", "fhd": "1080p"}
    normalized = aliases.get(normalized, normalized)
    if normalized in {"auto", "2160p", "1440p", "1080p", "720p", "480p", "360p"}:
        return normalized
    return default


def _as_ports(value: Any) -> tuple[int, ...]:
    if isinstance(value, str):
        raw = value.replace(",", " ").split()
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = []
    ports: list[int] = []
    for item in raw:
        try:
            port = int(item)
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535 and port not in ports:
            ports.append(port)
    return tuple(sorted(ports))


@dataclass(frozen=True)
class DeliveryConfig:
    """Settings for the local delivery engine."""

    direct_enabled: bool = True
    http_enabled: bool = True
    hls_enabled: bool = True
    mediaflow_enabled: bool = False
    allowed_domains: tuple[str, ...] = DEFAULT_DOMAINS
    allowed_ports: tuple[int, ...] = (80, 443)
    max_connections: int = 8
    connect_timeout: float = 10.0
    read_timeout: float = 60.0
    max_redirects: int = 5
    max_playlist_bytes: int = 2_000_000
    max_stream_bytes: int = 0
    allow_loopback: bool = False
    mediaflow_url: str = ""
    mediaflow_api_password: str = ""
    mediaflow_timeout: float = 3.0
    user_agent: str = "DowFlowExtension/0.1"

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, fallback: "DeliveryConfig | None" = None) -> "DeliveryConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base
        mediaflow_password = data.get("mediaflow_api_password")
        return cls(
            direct_enabled=_as_bool(data.get("direct_enabled"), base.direct_enabled),
            http_enabled=_as_bool(data.get("http_enabled"), base.http_enabled),
            hls_enabled=_as_bool(data.get("hls_enabled"), base.hls_enabled),
            mediaflow_enabled=_as_bool(data.get("mediaflow_enabled"), base.mediaflow_enabled),
            allowed_domains=_as_domains(data.get("allowed_domains", base.allowed_domains)),
            allowed_ports=_as_ports(data.get("allowed_ports", base.allowed_ports)) or base.allowed_ports,
            max_connections=_as_int(data.get("max_connections"), base.max_connections, 1, 64),
            connect_timeout=_as_float(data.get("connect_timeout"), base.connect_timeout, 1.0, 120.0),
            read_timeout=_as_float(data.get("read_timeout"), base.read_timeout, 1.0, 600.0),
            max_redirects=_as_int(data.get("max_redirects"), base.max_redirects, 0, 10),
            max_playlist_bytes=_as_int(
                data.get("max_playlist_bytes"), base.max_playlist_bytes, 4096, 50_000_000
            ),
            max_stream_bytes=_as_int(
                data.get("max_stream_bytes"), base.max_stream_bytes, 0, 10_000_000_000
            ),
            allow_loopback=_as_bool(data.get("allow_loopback"), base.allow_loopback),
            mediaflow_url=_as_url(data.get("mediaflow_url", base.mediaflow_url)),
            mediaflow_api_password=(
                str(mediaflow_password)
                if mediaflow_password is not None
                else base.mediaflow_api_password
            ),
            mediaflow_timeout=_as_float(
                data.get("mediaflow_timeout"), base.mediaflow_timeout, 1.0, 30.0
            ),
            user_agent=str(data.get("user_agent") or base.user_agent)[:200],
        )

    def public_dict(self) -> dict[str, Any]:
        """Return non-secret settings for the UI/API."""
        return {
            "direct_enabled": self.direct_enabled,
            "http_enabled": self.http_enabled,
            "hls_enabled": self.hls_enabled,
            "mediaflow_enabled": self.mediaflow_enabled,
            "allowed_domains": list(self.allowed_domains),
            "allowed_ports": list(self.allowed_ports),
            "max_connections": self.max_connections,
            "connect_timeout": self.connect_timeout,
            "read_timeout": self.read_timeout,
            "max_redirects": self.max_redirects,
            "max_playlist_bytes": self.max_playlist_bytes,
            "max_stream_bytes": self.max_stream_bytes,
            "allow_loopback": self.allow_loopback,
            "mediaflow_url": self.mediaflow_url,
            "mediaflow_configured": bool(self.mediaflow_url and self.mediaflow_api_password),
            "mediaflow_timeout": self.mediaflow_timeout,
            "user_agent": self.user_agent,
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class IntegrationsConfig:
    """Optional integrations.  Every one is disabled by default."""

    tmdb_enabled: bool = False
    tmdb_api_key: str = ""
    aiostreams_enabled: bool = False
    aiostreams_url: str = ""
    aiostreams_api_key: str = ""
    trakt_enabled: bool = False
    trakt_client_id: str = ""

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "IntegrationsConfig | None" = None
    ) -> "IntegrationsConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base

        def secret(name: str) -> str:
            if name not in data:
                return getattr(base, name)
            value = data.get(name)
            return "" if value is None else str(value)

        return cls(
            tmdb_enabled=_as_bool(data.get("tmdb_enabled"), base.tmdb_enabled),
            tmdb_api_key=secret("tmdb_api_key"),
            aiostreams_enabled=_as_bool(data.get("aiostreams_enabled"), base.aiostreams_enabled),
            aiostreams_url=_as_url(data.get("aiostreams_url", base.aiostreams_url)),
            aiostreams_api_key=secret("aiostreams_api_key"),
            trakt_enabled=_as_bool(data.get("trakt_enabled"), base.trakt_enabled),
            trakt_client_id=secret("trakt_client_id"),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "tmdb_enabled": self.tmdb_enabled,
            "tmdb_configured": bool(self.tmdb_api_key),
            "aiostreams_enabled": self.aiostreams_enabled,
            "aiostreams_url": self.aiostreams_url,
            "aiostreams_configured": bool(self.aiostreams_url),
            "trakt_enabled": self.trakt_enabled,
            "trakt_configured": bool(self.trakt_client_id),
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourcesConfig:
    """Optional native Source Manager (DMM-compatible concepts).

    Tokens are stored in the local configuration file exactly like the existing
    WAStream/LooStream Debrid keys.  They are never returned by the public API.
    """

    enabled: bool = False
    provider: str = "realdebrid"
    realdebrid_token: str = ""
    alldebrid_token: str = ""
    torbox_token: str = ""
    timeout: float = 30.0

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "SourcesConfig | None" = None
    ) -> "SourcesConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base

        def secret(name: str) -> str:
            if name not in data:
                return getattr(base, name)
            value = data.get(name)
            return "" if value is None else str(value).strip()

        provider = str(data.get("provider", base.provider) or "").strip().lower()
        aliases = {
            "real-debrid": "realdebrid",
            "rd": "realdebrid",
            "all-debrid": "alldebrid",
            "ad": "alldebrid",
            "tor-box": "torbox",
            "tb": "torbox",
        }
        provider = aliases.get(provider, provider)
        if provider not in {"realdebrid", "alldebrid", "torbox"}:
            provider = base.provider
        return cls(
            enabled=_as_bool(data.get("enabled"), base.enabled),
            provider=provider,
            realdebrid_token=secret("realdebrid_token"),
            alldebrid_token=secret("alldebrid_token"),
            torbox_token=secret("torbox_token"),
            timeout=_as_float(data.get("timeout"), base.timeout, 5.0, 120.0),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            "realdebrid_configured": bool(self.realdebrid_token),
            "alldebrid_configured": bool(self.alldebrid_token),
            "torbox_configured": bool(self.torbox_token),
            "timeout": self.timeout,
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EngineConfig:
    """Connection settings for one independent Stremio engine.

    ``url`` always holds the exact addon endpoint DowFlow calls.  WAStream needs
    a per-user ``/<uuid>/<encrypted-password>`` prefix and LooStream encodes its
    settings in a base64 path segment, so the helper fields below describe how
    that URL is built and are used by the configuration page.
    """

    enabled: bool = False
    url: str = ""
    priority: int = 50
    timeout: float = 20.0
    max_results: int = 120
    # LooStream user configuration (encoded into the addon URL).
    pseudo: str = ""
    tmdb_api_key: str = ""
    proxy_mode: str = "direct"
    # WAStream user configuration (debrid account, optional source domain).
    source_url: str = ""
    debrid_service: str = ""
    debrid_api_key: str = ""

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "EngineConfig | None" = None
    ) -> "EngineConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base

        def secret(name: str) -> str:
            if name not in data:
                return getattr(base, name)
            value = data.get(name)
            return "" if value is None else str(value)

        proxy_mode = str(data.get("proxy_mode", base.proxy_mode) or "").strip().lower()
        if proxy_mode not in {"direct", "local", "mediaflow"}:
            proxy_mode = base.proxy_mode
        return cls(
            enabled=_as_bool(data.get("enabled"), base.enabled),
            url=_as_url(data.get("url", base.url)),
            priority=_as_int(data.get("priority"), base.priority, 0, 1000),
            timeout=_as_float(data.get("timeout"), base.timeout, 1.0, 120.0),
            max_results=_as_int(data.get("max_results"), base.max_results, 1, 200),
            pseudo=str(data.get("pseudo", base.pseudo) or "")[:60],
            tmdb_api_key=secret("tmdb_api_key"),
            proxy_mode=proxy_mode,
            source_url=_as_url(data.get("source_url", base.source_url)),
            debrid_service=str(data.get("debrid_service", base.debrid_service) or "")[:40],
            debrid_api_key=secret("debrid_api_key"),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "url": self.url,
            "priority": self.priority,
            "timeout": self.timeout,
            "max_results": self.max_results,
            "pseudo": self.pseudo,
            "tmdb_configured": bool(self.tmdb_api_key),
            "proxy_mode": self.proxy_mode,
            "source_url": self.source_url,
            "debrid_service": self.debrid_service,
            "debrid_configured": bool(self.debrid_api_key),
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LocalSourcesConfig:
    """MediaFusion worker and the three sources it can scrape.

    Everything is opt-in: a default configuration starts no Rust process and
    changes nothing for the existing engines.  ``worker_path`` is empty by
    default, which means "discover the release binary in tools/ or in the
    packaged resources".
    """

    enabled: bool = False
    worker_path: str = ""
    torrentio_enabled: bool = False
    torrentio_url: str = "https://torrentio.strem.fun"
    zilean_enabled: bool = False
    zilean_url: str = "https://zilean.elfhosted.com"
    torznab_enabled: bool = False
    torznab_url: str = ""
    torznab_name: str = "Torznab"
    torznab_categories: tuple[int, ...] = (2000, 5000)
    metadata_url: str = "https://v3-cinemeta.strem.io"
    priority: int = 65
    timeout: float = 20.0
    source_timeout: float = 10.0
    max_results: int = 120
    idle_timeout: float = 300.0

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "LocalSourcesConfig | None" = None
    ) -> "LocalSourcesConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base

        def url(name: str) -> str:
            if name not in data:
                return getattr(base, name)
            return _as_url(data.get(name))

        raw_categories = data.get("torznab_categories", base.torznab_categories)
        categories: list[int] = []
        if isinstance(raw_categories, (list, tuple, set, str)):
            values = (
                raw_categories.replace(",", " ").split()
                if isinstance(raw_categories, str)
                else raw_categories
            )
            for value in values:
                try:
                    category = int(value)
                except (TypeError, ValueError):
                    continue
                if 0 < category <= 100_000 and category not in categories:
                    categories.append(category)
        return cls(
            enabled=_as_bool(data.get("enabled"), base.enabled),
            worker_path=str(data.get("worker_path", base.worker_path) or "").strip()[:500],
            torrentio_enabled=_as_bool(
                data.get("torrentio_enabled"), base.torrentio_enabled
            ),
            torrentio_url=url("torrentio_url"),
            zilean_enabled=_as_bool(data.get("zilean_enabled"), base.zilean_enabled),
            zilean_url=url("zilean_url"),
            torznab_enabled=_as_bool(
                data.get("torznab_enabled"), base.torznab_enabled
            ),
            torznab_url=url("torznab_url"),
            torznab_name=str(data.get("torznab_name", base.torznab_name) or "")[:80]
            or base.torznab_name,
            torznab_categories=tuple(categories or base.torznab_categories),
            metadata_url=url("metadata_url"),
            priority=_as_int(data.get("priority"), base.priority, 0, 1000),
            timeout=_as_float(data.get("timeout"), base.timeout, 1.0, 120.0),
            source_timeout=_as_float(
                data.get("source_timeout"), base.source_timeout, 1.0, 120.0
            ),
            max_results=_as_int(data.get("max_results"), base.max_results, 1, 200),
            idle_timeout=_as_float(
                data.get("idle_timeout"), base.idle_timeout, 30.0, 3600.0
            ),
        )

    @property
    def any_source_enabled(self) -> bool:
        return bool(
            self.torrentio_enabled or self.zilean_enabled or self.torznab_enabled
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "worker_path": self.worker_path,
            "torrentio_enabled": self.torrentio_enabled,
            "torrentio_url": self.torrentio_url,
            "zilean_enabled": self.zilean_enabled,
            "zilean_url": self.zilean_url,
            "torznab_enabled": self.torznab_enabled,
            "torznab_url": self.torznab_url,
            "torznab_name": self.torznab_name,
            "torznab_categories": list(self.torznab_categories),
            "torznab_configured": bool(self.torznab_url),
            "metadata_url": self.metadata_url,
            "priority": self.priority,
            "timeout": self.timeout,
            "source_timeout": self.source_timeout,
            "max_results": self.max_results,
            "idle_timeout": self.idle_timeout,
            "any_source_enabled": self.any_source_enabled,
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EnginesConfig:
    """Independent engines. Only Comet and Keyless are enabled by default."""

    comet: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=True,
            # Empty means: use Settings.comet_url (environment/legacy default).
            url="",
            priority=100,
            timeout=25.0,
            max_results=120,
        )
    )
    wastream: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=False,
            url="http://127.0.0.1:7000",
            priority=60,
            timeout=20.0,
            max_results=120,
            debrid_service="alldebrid",
        )
    )
    loostream: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=False,
            url="http://127.0.0.1:7002",
            priority=50,
            timeout=20.0,
            max_results=120,
            pseudo="DowFlow",
            proxy_mode="direct",
        )
    )
    # Keyless core: DowFlow's own local aggregator (public keyless index,
    # Prowlarr/torrents-api/Bitmagnet opt-in). No credential needed.
    keyless: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=True,
            url="http://127.0.0.1:7010",
            priority=70,
            timeout=15.0,
            max_results=120,
        )
    )
    # MediaFusion is a full Rust addon (API + worker) with PostgreSQL and
    # Redis.  It stays opt-in and is reached over its Stremio addon URL.
    mediafusion: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=False,
            url="http://127.0.0.1:8010",
            priority=80,
            timeout=30.0,
            max_results=120,
        )
    )
    # MediaFusion Rust worker: a local, optional engine feeding Torrentio,
    # Zilean and Torznab into the same UnifiedSearch.  Disabled by default.
    local_sources: LocalSourcesConfig = field(default_factory=LocalSourcesConfig)

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "EnginesConfig | None" = None
    ) -> "EnginesConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base
        return cls(
            comet=EngineConfig.from_mapping(data.get("comet", {}), fallback=base.comet),
            wastream=EngineConfig.from_mapping(
                data.get("wastream", {}), fallback=base.wastream
            ),
            loostream=EngineConfig.from_mapping(
                data.get("loostream", {}), fallback=base.loostream
            ),
            keyless=EngineConfig.from_mapping(
                data.get("keyless", {}), fallback=base.keyless
            ),
            mediafusion=EngineConfig.from_mapping(
                data.get("mediafusion", {}), fallback=base.mediafusion
            ),
            local_sources=LocalSourcesConfig.from_mapping(
                data.get("local_sources", {}), fallback=base.local_sources
            ),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "comet": self.comet.public_dict(),
            "wastream": self.wastream.public_dict(),
            "loostream": self.loostream.public_dict(),
            "keyless": self.keyless.public_dict(),
            "mediafusion": self.mediafusion.public_dict(),
            "local_sources": self.local_sources.public_dict(),
        }

    def to_mapping(self) -> dict[str, Any]:
        return {
            "comet": self.comet.to_mapping(),
            "wastream": self.wastream.to_mapping(),
            "loostream": self.loostream.to_mapping(),
            "keyless": self.keyless.to_mapping(),
            "mediafusion": self.mediafusion.to_mapping(),
            "local_sources": self.local_sources.to_mapping(),
        }


@dataclass(frozen=True)
class PreferencesConfig:
    """User preferences used by the native smart ranking."""

    search_profile: str = "balanced"
    preferred_quality: str = "auto"
    preferred_audio_languages: tuple[str, ...] = ()
    preferred_subtitles: tuple[str, ...] = ()
    prefer_hdr: bool = True
    prefer_dolby_vision: bool = True
    prefer_hevc: bool = True
    max_results: int = 120
    cache_enabled: bool = False
    cache_ttl: int = 60
    cache_max_entries: int = 64
    overall_timeout: float = 30.0
    first_result_grace: float = 2.0
    min_resolution: str = "auto"
    excluded_qualities: tuple[str, ...] = ()
    max_size_gb: float = 0.0
    adaptive_timeouts: bool = True
    max_concurrent_searches: int = 3
    engine_retries: int = 1
    availability_history_size: int = 64
    cache_stable_only: bool = True
    cache_url_ttl: int = 30
    monitoring_enabled: bool = True

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "PreferencesConfig | None" = None
    ) -> "PreferencesConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base
        return cls(
            search_profile=_as_profile(
                data.get("search_profile", base.search_profile), base.search_profile
            ),
            preferred_quality=_as_quality(
                data.get("preferred_quality", base.preferred_quality),
                base.preferred_quality,
            ),
            preferred_audio_languages=_as_text_tuple(
                data.get("preferred_audio_languages", base.preferred_audio_languages)
            ),
            preferred_subtitles=_as_text_tuple(
                data.get("preferred_subtitles", base.preferred_subtitles)
            ),
            prefer_hdr=_as_bool(data.get("prefer_hdr"), base.prefer_hdr),
            prefer_dolby_vision=_as_bool(
                data.get("prefer_dolby_vision"), base.prefer_dolby_vision
            ),
            prefer_hevc=_as_bool(data.get("prefer_hevc"), base.prefer_hevc),
            max_results=_as_int(data.get("max_results"), base.max_results, 1, 200),
            cache_enabled=_as_bool(data.get("cache_enabled"), base.cache_enabled),
            cache_ttl=_as_int(data.get("cache_ttl"), base.cache_ttl, 5, 3600),
            cache_max_entries=_as_int(
                data.get("cache_max_entries"), base.cache_max_entries, 1, 256
            ),
            overall_timeout=_as_float(
                data.get("overall_timeout"), base.overall_timeout, 5.0, 120.0
            ),
            first_result_grace=_as_float(
                data.get("first_result_grace"), base.first_result_grace, 0.5, 15.0
            ),
            min_resolution=_as_quality(
                data.get("min_resolution", base.min_resolution), base.min_resolution
            ),
            excluded_qualities=_as_text_tuple(
                data.get("excluded_qualities", base.excluded_qualities)
            ),
            max_size_gb=_as_float(
                data.get("max_size_gb", base.max_size_gb), base.max_size_gb, 0.0, 2000.0
            ),
            adaptive_timeouts=_as_bool(
                data.get("adaptive_timeouts"), base.adaptive_timeouts
            ),
            max_concurrent_searches=_as_int(
                data.get("max_concurrent_searches"), base.max_concurrent_searches, 1, 12
            ),
            engine_retries=_as_int(data.get("engine_retries"), base.engine_retries, 0, 2),
            availability_history_size=_as_int(
                data.get("availability_history_size"),
                base.availability_history_size,
                8,
                512,
            ),
            cache_stable_only=_as_bool(
                data.get("cache_stable_only"), base.cache_stable_only
            ),
            cache_url_ttl=_as_int(
                data.get("cache_url_ttl"), base.cache_url_ttl, 5, 300
            ),
            monitoring_enabled=_as_bool(
                data.get("monitoring_enabled"), base.monitoring_enabled
            ),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "search_profile": self.search_profile,
            "preferred_quality": self.preferred_quality,
            "preferred_audio_languages": list(self.preferred_audio_languages),
            "preferred_subtitles": list(self.preferred_subtitles),
            "prefer_hdr": self.prefer_hdr,
            "prefer_dolby_vision": self.prefer_dolby_vision,
            "prefer_hevc": self.prefer_hevc,
            "max_results": self.max_results,
            "cache_enabled": self.cache_enabled,
            "cache_ttl": self.cache_ttl,
            "cache_max_entries": self.cache_max_entries,
            "overall_timeout": self.overall_timeout,
            "first_result_grace": self.first_result_grace,
            "min_resolution": self.min_resolution,
            "excluded_qualities": list(self.excluded_qualities),
            "max_size_gb": self.max_size_gb,
            "adaptive_timeouts": self.adaptive_timeouts,
            "max_concurrent_searches": self.max_concurrent_searches,
            "engine_retries": self.engine_retries,
            "availability_history_size": self.availability_history_size,
            "cache_stable_only": self.cache_stable_only,
            "cache_url_ttl": self.cache_url_ttl,
            "monitoring_enabled": self.monitoring_enabled,
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExtensionConfig:
    delivery: DeliveryConfig = field(default_factory=DeliveryConfig)
    integrations: IntegrationsConfig = field(default_factory=IntegrationsConfig)
    engines: EnginesConfig = field(default_factory=EnginesConfig)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    preferences: PreferencesConfig = field(default_factory=PreferencesConfig)
    load_error: str = ""

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "ExtensionConfig":
        if not isinstance(data, Mapping):
            return cls(load_error="configuration invalide")
        delivery_data = data.get("delivery", {})
        integrations_data = data.get("integrations", {})
        engines_data = data.get("engines", {})
        sources_data = data.get("sources", {})
        preferences_data = data.get("preferences", {})
        return cls(
            delivery=DeliveryConfig.from_mapping(delivery_data),
            integrations=IntegrationsConfig.from_mapping(integrations_data),
            engines=EnginesConfig.from_mapping(engines_data),
            sources=SourcesConfig.from_mapping(sources_data),
            preferences=PreferencesConfig.from_mapping(preferences_data),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "delivery": self.delivery.public_dict(),
            "integrations": self.integrations.public_dict(),
            "engines": self.engines.public_dict(),
            "sources": self.sources.public_dict(),
            "preferences": self.preferences.public_dict(),
        }

    def to_mapping(self) -> dict[str, Any]:
        return {
            "delivery": self.delivery.to_mapping(),
            "integrations": self.integrations.to_mapping(),
            "engines": self.engines.to_mapping(),
            "sources": self.sources.to_mapping(),
            "preferences": self.preferences.to_mapping(),
        }


def load_extension_config(path: Path | str | None = None) -> ExtensionConfig:
    """Load config without ever raising for a missing or corrupt file."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    try:
        if not target.is_file():
            return ExtensionConfig()
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ExtensionConfig(load_error="la racine du fichier n'est pas un objet JSON")
        return ExtensionConfig.from_mapping(raw)
    except (OSError, ValueError, TypeError) as exc:
        return ExtensionConfig(load_error=f"configuration illisible : {exc}")


def save_extension_config(config: ExtensionConfig, path: Path | str | None = None) -> Path | None:
    """Persist config atomically and keep one timestamped backup of the old file."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    if target.is_file():
        backup = target.with_name(
            f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        )
        try:
            shutil.copy2(target, backup)
        except OSError:
            backup = None

    payload = json.dumps(config.to_mapping(), indent=2, ensure_ascii=False) + "\n"
    temporary = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    temporary.write_text(payload, encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, target)
    return backup
