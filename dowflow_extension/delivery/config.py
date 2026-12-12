"""Persistent local configuration for DowFlow Extension.

Nothing in this module performs network I/O.  A missing, unreadable or invalid
configuration file falls back to safe local defaults so that an optional
integration can never prevent the addon from starting.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = ROOT / "data" / "dowflow-extension.json"
# Incremented when a stored value needs a one-time migration on load.  The
# version is written back so a later explicit choice is never migrated again.
CONFIG_SCHEMA_VERSION = 2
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


_TORZNAB_SECRET_PARAMS = {"apikey", "api_key", "passkey"}


def redact_url(value: Any) -> str:
    """Return a URL safe to expose in an API response or a log.

    Torznab indexers frequently carry their API key in the query string.  The
    key is removed from the stored URL by :func:`split_torznab_url`, but old
    configurations can still contain one; never echo it back.
    """
    candidate = str(value or "").strip()
    if not candidate:
        return ""
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return ""
    query = []
    for name, item in parse_qsl(parsed.query, keep_blank_values=True):
        query.append((name, "***" if name.lower() in _TORZNAB_SECRET_PARAMS else item))
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query, doseq=True), "")
    )


def split_torznab_url(value: Any) -> tuple[str, str]:
    """Separate a Torznab endpoint URL from an embedded API key.

    Prowlarr and Jackett hand out URLs such as
    ``http://127.0.0.1:9696/1/api?apikey=secret``.  The key is stored in its own
    field so it is never written to the URL, included in diagnostics, or
    accidentally logged.  Other query parameters are preserved.
    """
    candidate = _as_url(value)
    if not candidate:
        return "", ""
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return "", ""
    api_key = ""
    query: list[tuple[str, str]] = []
    for name, item in parse_qsl(parsed.query, keep_blank_values=True):
        if name.lower() in _TORZNAB_SECRET_PARAMS:
            api_key = api_key or item
        else:
            query.append((name, item))
    clean = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query, doseq=True), "")
    )
    return clean, api_key


def _as_categories(value: Any, default: tuple[int, ...]) -> tuple[int, ...]:
    if isinstance(value, str):
        raw: Any = value.replace(",", " ").split()
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = []
    categories: list[int] = []
    for item in raw:
        try:
            category = int(item)
        except (TypeError, ValueError):
            continue
        if 0 < category <= 100_000 and category not in categories:
            categories.append(category)
    return tuple(categories or default)


def _indexer_id(value: Any, fallback: str) -> str:
    import re

    token = re.sub(r"[^a-z0-9_-]+", "-", str(value or "").strip().lower())
    token = token.strip("-_")[:40]
    return token or fallback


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
        "complet": "complete",
        "full": "complete",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized if normalized in {"fast", "balanced", "complete"} else default


QUALITY_RESOLUTIONS: dict[str, int] = {
    "2160p": 2160,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}


def _as_quality(value: Any, default: str = "auto") -> str:
    normalized = str(value or "").strip().lower()
    aliases = {"4k": "2160p", "uhd": "2160p", "fullhd": "1080p", "fhd": "1080p"}
    normalized = aliases.get(normalized, normalized)
    if normalized == "auto" or normalized in QUALITY_RESOLUTIONS:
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
    # Optional DMM API key, used only to resolve imported hash-list hashes to
    # their IMDb id (`POST /api/torrents/identify`).  Importing and searching
    # the local list never needs it.
    dmm_api_key: str = ""
    dmm_api_url: str = "https://debridmediamanager.com"
    dmm_timeout: float = 12.0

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
        if provider not in SOURCE_DEBRID_PROVIDERS:
            provider = base.provider
        return cls(
            enabled=_as_bool(data.get("enabled"), base.enabled),
            provider=provider,
            realdebrid_token=secret("realdebrid_token"),
            alldebrid_token=secret("alldebrid_token"),
            torbox_token=secret("torbox_token"),
            timeout=_as_float(data.get("timeout"), base.timeout, 5.0, 120.0),
            dmm_api_key=secret("dmm_api_key"),
            dmm_api_url=_as_url(data.get("dmm_api_url", base.dmm_api_url))
            or base.dmm_api_url,
            dmm_timeout=_as_float(
                data.get("dmm_timeout"), base.dmm_timeout, 2.0, 60.0
            ),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            "realdebrid_configured": bool(self.realdebrid_token),
            "alldebrid_configured": bool(self.alldebrid_token),
            "torbox_configured": bool(self.torbox_token),
            "timeout": self.timeout,
            "dmm_configured": bool(self.dmm_api_key),
            "dmm_api_url": self.dmm_api_url,
            "dmm_timeout": self.dmm_timeout,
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
    max_results: int = 200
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
        # Engine URLs can carry per-user secrets (WAStream credentials,
        # MediaFusion manifest prefixes, LooStream's base64 configuration).
        # The configuration page no longer displays them, so never include
        # them in the public config payload.
        return {
            "enabled": self.enabled,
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
class TorznabIndexerConfig:
    """One user-configured Prowlarr, Jackett or generic Torznab indexer.

    ``api_key`` is kept out of ``url`` even when the user pastes a complete
    Prowlarr/Jackett URL.  It is never part of a public payload or diagnostic.
    """

    id: str = ""
    name: str = "Torznab"
    provider: str = "torznab"
    url: str = ""
    api_key: str = ""
    enabled: bool = False
    categories: tuple[int, ...] = (2000, 5000)
    timeout: float = 10.0

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "TorznabIndexerConfig | None" = None
    ) -> "TorznabIndexerConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base

        name = str(data.get("name", base.name) or "").strip()[:80] or base.name
        provider = str(data.get("provider", data.get("kind", base.provider)) or "").strip().lower()
        aliases = {"prowlarr": "prowlarr", "jackett": "jackett", "torznab": "torznab"}
        provider = aliases.get(provider, base.provider)
        raw_url = data.get("url", base.url)
        clean_url, embedded_key = split_torznab_url(raw_url)
        if not clean_url and raw_url not in (None, ""):
            clean_url = ""
        explicit_key = data.get("api_key")
        api_key = (
            str(explicit_key).strip()
            if explicit_key not in (None, "")
            else (embedded_key or ("" if "api_key" in data or "url" in data else base.api_key))
        )
        return cls(
            id=_indexer_id(data.get("id"), _indexer_id(name, "indexer")),
            name=name,
            provider=provider,
            url=clean_url,
            api_key=api_key,
            enabled=_as_bool(data.get("enabled"), base.enabled),
            categories=_as_categories(
                data.get("categories", base.categories), base.categories
            ),
            timeout=_as_float(data.get("timeout"), base.timeout, 1.0, 120.0),
        )

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def endpoint_url(self) -> str:
        """Build the real endpoint URL, including the API key in its query."""
        if not self.url:
            return ""
        parsed = urlsplit(self.url)
        query = [
            (name, value)
            for name, value in parse_qsl(parsed.query, keep_blank_values=True)
            if name.lower() not in _TORZNAB_SECRET_PARAMS
        ]
        if self.api_key:
            query.append(("apikey", self.api_key))
        return urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, urlencode(query, doseq=True), "")
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "url": redact_url(self.url),
            "enabled": self.enabled,
            "categories": list(self.categories),
            "timeout": self.timeout,
            "configured": self.configured,
            "api_key_configured": bool(self.api_key),
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LocalSourcesConfig:
    """MediaFusion worker and the sources it can scrape.

    Everything is opt-in: a default configuration starts no Rust process and
    changes nothing for the existing engines.  ``torznab_indexers`` is the
    canonical multi-indexer list; the legacy single-indexer fields are still
    read and exposed so existing configurations keep working unchanged.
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
    torznab_indexers: tuple[TorznabIndexerConfig, ...] = ()
    dmm_hashlist_enabled: bool = False
    dmm_hashlist_db: str = ""
    metadata_url: str = "https://v3-cinemeta.strem.io"
    priority: int = 65
    timeout: float = 20.0
    source_timeout: float = 10.0
    max_results: int = 200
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

        categories = _as_categories(
            data.get("torznab_categories", base.torznab_categories),
            base.torznab_categories,
        )
        indexers = list(base.torznab_indexers)
        raw_indexers = data.get("torznab_indexers")
        if isinstance(raw_indexers, (list, tuple)):
            parsed: list[TorznabIndexerConfig] = []
            seen: set[str] = set()
            for raw in raw_indexers:
                if not isinstance(raw, Mapping):
                    continue
                indexer = TorznabIndexerConfig.from_mapping(raw)
                if not indexer.id or indexer.id in seen:
                    suffix = 2
                    candidate = indexer.id or "indexer"
                    while f"{candidate}-{suffix}" in seen:
                        suffix += 1
                    indexer = replace(indexer, id=f"{candidate}-{suffix}")
                seen.add(indexer.id)
                parsed.append(indexer)
            indexers = parsed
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
            torznab_categories=categories,
            torznab_indexers=tuple(indexers),
            dmm_hashlist_enabled=_as_bool(
                data.get("dmm_hashlist_enabled"), base.dmm_hashlist_enabled
            ),
            dmm_hashlist_db=str(
                data.get("dmm_hashlist_db", base.dmm_hashlist_db) or ""
            ).strip()[:1000],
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
    def effective_torznab_indexers(self) -> tuple[TorznabIndexerConfig, ...]:
        """New list, or the legacy single indexer when no list was saved yet."""
        if self.torznab_indexers:
            return self.torznab_indexers
        if not self.torznab_url:
            return ()
        provider = "prowlarr" if ":9696" in self.torznab_url else (
            "jackett" if ":9117" in self.torznab_url else "torznab"
        )
        return (
            TorznabIndexerConfig(
                id="legacy",
                name=self.torznab_name or "Torznab",
                provider=provider,
                url=self.torznab_url,
                enabled=self.torznab_enabled,
                categories=self.torznab_categories,
                timeout=self.source_timeout,
            ),
        )

    @property
    def any_source_enabled(self) -> bool:
        return bool(
            self.torrentio_enabled
            or self.zilean_enabled
            or self.dmm_hashlist_enabled
            or any(
                indexer.enabled and indexer.configured
                for indexer in self.effective_torznab_indexers
            )
        )

    def public_dict(self) -> dict[str, Any]:
        indexers = [indexer.public_dict() for indexer in self.effective_torznab_indexers]
        return {
            "enabled": self.enabled,
            "worker_path": self.worker_path,
            "torrentio_enabled": self.torrentio_enabled,
            "torrentio_url": self.torrentio_url,
            "zilean_enabled": self.zilean_enabled,
            "zilean_url": self.zilean_url,
            "torznab_enabled": any(indexer["enabled"] for indexer in indexers),
            "torznab_url": redact_url(self.torznab_url),
            "torznab_name": self.torznab_name,
            "torznab_categories": list(self.torznab_categories),
            "torznab_configured": any(indexer["configured"] for indexer in indexers),
            "torznab_indexers": indexers,
            "dmm_hashlist_enabled": self.dmm_hashlist_enabled,
            "dmm_hashlist_configured": bool(self.dmm_hashlist_db),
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
            max_results=200,
        )
    )
    wastream: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=False,
            url="http://127.0.0.1:7000",
            priority=60,
            timeout=20.0,
            max_results=200,
            debrid_service="alldebrid",
        )
    )
    loostream: EngineConfig = field(
        default_factory=lambda: EngineConfig(
            enabled=False,
            url="http://127.0.0.1:7002",
            priority=50,
            timeout=20.0,
            max_results=200,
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
            max_results=200,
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
            max_results=200,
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
    """User preferences used by the native smart ranking.

    Search concurrency, retries, first-result grace, availability history and
    adaptive timeouts are tuned automatically by
    :class:`dowflow_extension.core.performance.AdaptivePerformance`.  They are
    deliberately not persisted or exposed as user settings.
    """

    search_profile: str = "balanced"
    preferred_quality: str = "auto"
    preferred_audio_languages: tuple[str, ...] = ()
    preferred_subtitles: tuple[str, ...] = ()
    prefer_hdr: bool = True
    prefer_dolby_vision: bool = True
    prefer_hevc: bool = False
    max_results: int = 200
    cache_enabled: bool = False
    cache_ttl: int = 60
    cache_max_entries: int = 64
    overall_timeout: float = 30.0
    min_resolution: str = "auto"
    excluded_qualities: tuple[str, ...] = ()
    max_size_gb: float = 0.0
    cache_stable_only: bool = True
    cache_url_ttl: int = 30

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
            min_resolution=_as_quality(
                data.get("min_resolution", base.min_resolution), base.min_resolution
            ),
            excluded_qualities=_as_text_tuple(
                data.get("excluded_qualities", base.excluded_qualities)
            ),
            max_size_gb=_as_float(
                data.get("max_size_gb", base.max_size_gb), base.max_size_gb, 0.0, 2000.0
            ),
            cache_stable_only=_as_bool(
                data.get("cache_stable_only"), base.cache_stable_only
            ),
            cache_url_ttl=_as_int(
                data.get("cache_url_ttl"), base.cache_url_ttl, 5, 300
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
            "min_resolution": self.min_resolution,
            "excluded_qualities": list(self.excluded_qualities),
            "max_size_gb": self.max_size_gb,
            "cache_stable_only": self.cache_stable_only,
            "cache_url_ttl": self.cache_url_ttl,
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


# Debrid accounts DowFlow can drive itself.  The source names mirror the
# providers each consumer implements: the Source Manager knows Real-Debrid,
# AllDebrid and TorBox; WAStream knows AllDebrid, TorBox, Premiumize, 1fichier
# and NZBDAV.  A single stored account can serve both when the provider exists
# in both lists.
_SOURCES_DEBRID_FIELDS = {
    "realdebrid": "realdebrid_token",
    "alldebrid": "alldebrid_token",
    "torbox": "torbox_token",
}
SOURCE_DEBRID_PROVIDERS: tuple[str, ...] = tuple(_SOURCES_DEBRID_FIELDS)
DEBRID_PROVIDERS: tuple[str, ...] = (
    *SOURCE_DEBRID_PROVIDERS,
    "premiumize",
    "onefichier",
    "nzbdav",
)

# WAStream spells 1fichier with a leading digit and has no Real-Debrid client.
_WASTREAM_DEBRID_NAMES = {
    "alldebrid": "alldebrid",
    "torbox": "torbox",
    "premiumize": "premiumize",
    "onefichier": "1fichier",
    "nzbdav": "nzbdav",
}


@dataclass(frozen=True)
class DebridConfig:
    """One debrid account shared by every local consumer.

    The key is stored once.  :func:`apply_central_credentials` derives the
    runtime view that fills an empty Source Manager token and an empty WAStream
    account, so the same key is no longer written four times.  Engines with
    their own remote configuration (Comet, MediaFusion) keep it: DowFlow
    never rewrites a third-party addon's settings.
    """

    enabled: bool = False
    provider: str = "realdebrid"
    api_key: str = ""

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, Any], *, fallback: "DebridConfig | None" = None
    ) -> "DebridConfig":
        base = fallback or cls()
        if not isinstance(data, Mapping):
            return base
        provider = str(data.get("provider", base.provider) or "").strip().lower()
        aliases = {
            "real-debrid": "realdebrid",
            "rd": "realdebrid",
            "all-debrid": "alldebrid",
            "ad": "alldebrid",
            "tor-box": "torbox",
            "tb": "torbox",
            "1fichier": "onefichier",
        }
        provider = aliases.get(provider, provider)
        if provider not in DEBRID_PROVIDERS:
            provider = base.provider
        if "api_key" not in data:
            # A different provider never inherits the previous provider's key:
            # sending a Real-Debrid token to AllDebrid would both fail and leak
            # the credential to the wrong service.
            api_key = "" if provider != base.provider else base.api_key
        else:
            value = data.get("api_key")
            api_key = "" if value is None else str(value).strip()
        return cls(
            enabled=_as_bool(data.get("enabled"), base.enabled),
            provider=provider,
            api_key=api_key,
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            "configured": bool(self.api_key),
        }

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExtensionConfig:
    delivery: DeliveryConfig = field(default_factory=DeliveryConfig)
    integrations: IntegrationsConfig = field(default_factory=IntegrationsConfig)
    debrid: DebridConfig = field(default_factory=DebridConfig)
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
        debrid_data = data.get("debrid", {})
        engines_data = data.get("engines", {})
        sources_data = data.get("sources", {})
        preferences_data = data.get("preferences", {})
        return cls(
            delivery=DeliveryConfig.from_mapping(delivery_data),
            integrations=IntegrationsConfig.from_mapping(integrations_data),
            debrid=DebridConfig.from_mapping(debrid_data),
            engines=EnginesConfig.from_mapping(engines_data),
            sources=SourcesConfig.from_mapping(sources_data),
            preferences=PreferencesConfig.from_mapping(preferences_data),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "delivery": self.delivery.public_dict(),
            "integrations": self.integrations.public_dict(),
            "debrid": self.debrid.public_dict(),
            "engines": self.engines.public_dict(),
            "sources": self.sources.public_dict(),
            "preferences": self.preferences.public_dict(),
        }

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "delivery": self.delivery.to_mapping(),
            "integrations": self.integrations.to_mapping(),
            "debrid": self.debrid.to_mapping(),
            "engines": self.engines.to_mapping(),
            "sources": self.sources.to_mapping(),
            "preferences": self.preferences.to_mapping(),
        }


def wastream_debrid_service(provider: str) -> str:
    """The WAStream service name for a central provider, or ``""``.

    WAStream has no Real-Debrid client, so a central Real-Debrid account is
    used by the Source Manager only and never sent to WAStream.
    """
    name = str(provider or "").strip().lower()
    if name == "1fichier":
        name = "onefichier"
    return _WASTREAM_DEBRID_NAMES.get(name, "")


def _wastream_url_has_user(url: str) -> bool:
    """Whether a WAStream URL contains its per-user prefix."""
    try:
        segments = [part for part in urlsplit(url or "").path.split("/") if part]
    except ValueError:
        return False
    if segments and segments[-1] == "manifest.json":
        segments.pop()
    return len(segments) >= 2


def apply_central_credentials(config: ExtensionConfig) -> ExtensionConfig:
    """Return the runtime view completed from the central credentials.

    The configuration page no longer exposes engine fields: a debrid account
    fills the Source Manager and WAStream, while the TMDB key fills the engines
    that need metadata.  Only empty fields are completed, so a key explicitly
    stored by an engine always wins.  The returned configuration lives in
    memory; the saved file keeps one copy of each central key.
    """
    sources = config.sources
    engines = config.engines
    central_debrid_applied = False
    central_tmdb_applied = False

    debrid = config.debrid
    if debrid.enabled and debrid.api_key:
        source_field = _SOURCES_DEBRID_FIELDS.get(debrid.provider)
        if source_field:
            # The Source Manager debrides through one selected provider.  When
            # that provider has no key, the central account becomes the
            # selected one: filling a token the manager never reads would
            # change nothing.  A central account also makes the manager usable
            # without the removed engine panel's activation checkbox.
            current_field = _SOURCES_DEBRID_FIELDS.get(sources.provider)
            if not current_field or not getattr(sources, current_field):
                sources = replace(sources, provider=debrid.provider)
            if sources.provider == debrid.provider:
                changes: dict[str, object] = {}
                if not getattr(sources, source_field):
                    changes[source_field] = debrid.api_key
                if not sources.enabled:
                    changes["enabled"] = True
                if changes:
                    sources = replace(sources, **changes)

        wastream = engines.wastream
        wastream_service = wastream_debrid_service(debrid.provider)
        if wastream_service and not wastream.debrid_api_key:
            wastream = replace(
                wastream,
                debrid_service=wastream_service,
                debrid_api_key=debrid.api_key,
            )
            engines = replace(engines, wastream=wastream)
            central_debrid_applied = True

    # TMDB is configured once under Integrations.  LooStream and WAStream used
    # to require the same token again in their own collapsed panels; the
    # automatic view keeps those engines working after the panels are gone.
    # The integration switch still decides whether the stored key may be used.
    tmdb_key = str(config.integrations.tmdb_api_key or "").strip()
    if config.integrations.tmdb_enabled and tmdb_key:
        if not engines.loostream.tmdb_api_key:
            engines = replace(
                engines,
                loostream=replace(engines.loostream, tmdb_api_key=tmdb_key),
            )
        if not engines.wastream.tmdb_api_key:
            engines = replace(
                engines,
                wastream=replace(engines.wastream, tmdb_api_key=tmdb_key),
            )
        central_tmdb_applied = True

    # The engine panels are gone, so a central credential that completes an
    # engine must also make that engine usable.  LooStream works with its
    # default local URL; WAStream is only enabled when its URL already carries
    # a per-user prefix (creating that account still needs its password).
    loostream = engines.loostream
    if central_tmdb_applied and loostream.url and not loostream.enabled:
        engines = replace(
            engines, loostream=replace(loostream, enabled=True)
        )
    wastream = engines.wastream
    if (
        central_debrid_applied
        and wastream.url
        and wastream.debrid_api_key
        and wastream.tmdb_api_key
        and _wastream_url_has_user(wastream.url)
        and not wastream.enabled
    ):
        engines = replace(engines, wastream=replace(wastream, enabled=True))

    if sources is config.sources and engines is config.engines:
        return config
    return replace(config, sources=sources, engines=engines)


def apply_central_debrid(config: ExtensionConfig) -> ExtensionConfig:
    """Backward-compatible name for :func:`apply_central_credentials`."""
    return apply_central_credentials(config)


def _migrate_legacy_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Apply one-time upgrades to a config written before ``schema_version``.

    120 was the default result cap before the player stopped hiding streams
    past 40.  Both the aggregate preference and every engine were capped, so a
    single engine could never return 150 results.  Only the exact legacy
    default is raised; a config that already has a schema version keeps an
    explicit 120 forever.
    """
    version = raw.get("schema_version")
    if isinstance(version, int) and version >= CONFIG_SCHEMA_VERSION:
        return raw

    migrated = dict(raw)
    preferences = raw.get("preferences")
    if isinstance(preferences, Mapping) and preferences.get("max_results") == 120:
        preferences = {**preferences, "max_results": 200}
        migrated["preferences"] = preferences

    engines = raw.get("engines")
    if isinstance(engines, Mapping):
        engines = dict(engines)
        for name in ("comet", "wastream", "loostream", "keyless", "mediafusion"):
            section = engines.get(name)
            if isinstance(section, Mapping) and section.get("max_results") == 120:
                engines[name] = {**section, "max_results": 200}
        local = engines.get("local_sources")
        if isinstance(local, Mapping) and local.get("max_results") == 120:
            engines["local_sources"] = {**local, "max_results": 200}
        migrated["engines"] = engines

    migrated["schema_version"] = CONFIG_SCHEMA_VERSION
    return migrated


def load_extension_config(path: Path | str | None = None) -> ExtensionConfig:
    """Load config without ever raising for a missing or corrupt file."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    try:
        if not target.is_file():
            return ExtensionConfig()
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ExtensionConfig(load_error="la racine du fichier n'est pas un objet JSON")
        return ExtensionConfig.from_mapping(_migrate_legacy_config(raw))
    except (OSError, ValueError, TypeError) as exc:
        return ExtensionConfig(load_error=f"configuration illisible : {exc}")


def _restrict_secret_file(path: Path) -> None:
    """Best-effort owner-only permissions for a file containing API keys.

    ``chmod(0600)`` is enough on POSIX.  On Windows it only controls the
    read-only bit, so inherited ACLs are removed and the current account is
    granted full control explicitly.  Failure to change an ACL must not make
    the configuration unusable; the caller still keeps the atomic replace.
    """
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name != "nt":
        return
    identity = os.environ.get("USERNAME", "").strip()
    domain = os.environ.get("USERDOMAIN", "").strip()
    if not identity:
        return
    # ``icacls`` resolves a bare name relative to the current security
    # context and can choose a group with the same name; qualify the account.
    if domain:
        identity = f"{domain}\\{identity}"
    try:
        subprocess.run(
            [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant:r",
                f"{identity}:F",
            ],
            capture_output=True,
            check=False,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        pass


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
            _restrict_secret_file(backup)
        except OSError:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
            backup = None

    payload = json.dumps(config.to_mapping(), indent=2, ensure_ascii=False) + "\n"
    temporary = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    try:
        temporary.write_text(payload, encoding="utf-8")
        _restrict_secret_file(temporary)
        os.replace(temporary, target)
    finally:
        # A failed replace must not leave a second file containing the keys.
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return backup
