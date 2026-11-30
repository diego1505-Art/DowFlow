"""Security boundary for the Delivery Engine.

Every proxied destination is checked before a request is opened:

* only HTTP(S) is accepted;
* credentials in the URL are rejected;
* the host must match the configured allowlist (or an explicit test loopback);
* the port must be allowed;
* DNS is resolved and private, loopback, link-local, reserved and multicast
  addresses are rejected;
* every redirect is checked again by the caller.

DNS rebinding cannot be fully fixed with a normal HTTP client because the
client resolves the name a second time.  The resolved-address check still
blocks direct private targets and is deliberately documented rather than
hidden.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import Iterable, Mapping
from urllib.parse import urlsplit

from .config import DeliveryConfig
from .models import DeliveryForbidden, ValidatedDestination

SAFE_REQUEST_HEADERS = {
    "range",
    "if-range",
    "if-none-match",
    "if-modified-since",
    "accept",
    "accept-language",
}
SAFE_TARGET_HEADERS = {"referer", "origin", "user-agent"}
FORWARDED_RESPONSE_HEADERS = {
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "last-modified",
    "cache-control",
    "content-disposition",
}


def _clean_header_value(value: object) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.replace("\r", "").replace("\n", "").strip()
    return cleaned[:4096]


def sanitize_headers(headers: Iterable[tuple[str, str]] | Mapping[str, str]) -> dict[str, str]:
    """Keep only explicitly allowed target headers, with safe names/values."""
    items = headers.items() if isinstance(headers, Mapping) else headers
    result: dict[str, str] = {}
    for name, value in items:
        key = str(name).strip().lower()
        if key not in SAFE_TARGET_HEADERS:
            continue
        cleaned = _clean_header_value(value)
        if cleaned:
            result[key] = cleaned
    return result


def sanitize_request_headers(headers: Iterable[tuple[str, str]] | Mapping[str, str]) -> dict[str, str]:
    """Forward only playback-relevant client headers to the upstream server."""
    items = headers.items() if isinstance(headers, Mapping) else headers
    result: dict[str, str] = {}
    for name, value in items:
        key = str(name).strip().lower()
        if key not in SAFE_REQUEST_HEADERS:
            continue
        cleaned = _clean_header_value(value)
        if cleaned:
            result[key] = cleaned
    return result


def filter_response_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Strip upstream headers that could confuse a player or leak state."""
    result: dict[str, str] = {}
    for name, value in headers.items():
        key = str(name).strip().lower()
        if key in FORWARDED_RESPONSE_HEADERS:
            result[key] = _clean_header_value(value)
    return result


def _normalize_host(hostname: str) -> str:
    value = hostname.strip().lower().rstrip(".")
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return value


def is_playlist_url(url: str) -> bool:
    try:
        path = urlsplit(url).path.lower()
    except ValueError:
        return False
    return path.endswith(".m3u8")


def _ip_is_public(value: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(getattr(value, "is_global", False))


def _is_loopback_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_matches(host: str, allowed: str) -> bool:
    allowed = allowed.strip().lower().lstrip("*.").lstrip(".")
    if not allowed:
        return False
    return host == allowed or host.endswith("." + allowed)


@dataclass
class DestinationGuard:
    """Validate destinations against a live DeliveryConfig."""

    config: DeliveryConfig

    def update(self, config: DeliveryConfig) -> None:
        self.config = config

    def _validate_structure(self, url: str) -> tuple[str, str, int]:
        if not isinstance(url, str) or not url.strip():
            raise DeliveryForbidden("URL vide")
        if len(url) > 8192:
            raise DeliveryForbidden("URL trop longue")
        if any(ord(char) < 0x20 for char in url):
            raise DeliveryForbidden("URL contient des caractères de contrôle")
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise DeliveryForbidden("URL invalide") from exc
        if parsed.scheme.lower() not in {"http", "https"}:
            raise DeliveryForbidden("seuls HTTP et HTTPS sont autorisés")
        if parsed.username or parsed.password:
            raise DeliveryForbidden("les identifiants dans l'URL sont interdits")
        host = _normalize_host(parsed.hostname or "")
        if not host:
            raise DeliveryForbidden("hôte invalide")
        try:
            port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        except ValueError as exc:
            raise DeliveryForbidden("port invalide") from exc
        if port not in self.config.allowed_ports:
            raise DeliveryForbidden(f"port {port} non autorisé")
        return url, host, port

    async def _resolve(self, host: str, port: int) -> tuple[str, ...]:
        try:
            ipaddress.ip_address(host)
            return (host,)
        except ValueError:
            pass
        try:
            loop = asyncio.get_running_loop()
            infos = await loop.run_in_executor(
                None,
                lambda: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM),
            )
        except (socket.gaierror, OSError) as exc:
            raise DeliveryForbidden(f"résolution DNS impossible pour {host}") from exc
        addresses: list[str] = []
        for info in infos:
            address = info[4][0]
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            raise DeliveryForbidden(f"aucune adresse trouvée pour {host}")
        return tuple(addresses)

    def _check_addresses(self, host: str, addresses: tuple[str, ...]) -> None:
        loopback_host = _is_loopback_host(host)
        for raw in addresses:
            try:
                address = ipaddress.ip_address(raw)
            except ValueError as exc:
                raise DeliveryForbidden("adresse IP invalide") from exc
            if address.is_loopback:
                if self.config.allow_loopback and loopback_host:
                    continue
                raise DeliveryForbidden("adresse loopback interdite")
            if not _ip_is_public(address):
                raise DeliveryForbidden(f"adresse privée ou réservée interdite : {address}")

    async def validate_proxy_url(self, url: str) -> ValidatedDestination:
        url, host, port = self._validate_structure(url)
        allowed = any(_host_matches(host, entry) for entry in self.config.allowed_domains)
        if not allowed:
            if not (self.config.allow_loopback and _is_loopback_host(host)):
                raise DeliveryForbidden(f"domaine non autorisé : {host}")
        addresses = await self._resolve(host, port)
        self._check_addresses(host, addresses)
        return ValidatedDestination(url=url, hostname=host, port=port, addresses=addresses)

    async def validate_direct_url(self, url: str) -> ValidatedDestination:
        """Direct URLs do not need the domain allowlist but still need safe IPs."""
        url, host, port = self._validate_structure(url)
        addresses = await self._resolve(host, port)
        self._check_addresses(host, addresses)
        return ValidatedDestination(url=url, hostname=host, port=port, addresses=addresses)
