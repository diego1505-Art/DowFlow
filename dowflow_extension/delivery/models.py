"""Delivery Engine contracts.

The delivery layer never accepts a raw destination URL from a client.  A signed
token carries the destination, the mode and a small set of allowed request
headers.  This keeps the proxy closed while still allowing HLS playlists to
reference their variants and segments.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class DeliveryError(RuntimeError):
    """Base error for the delivery layer."""


class DeliveryUnavailable(DeliveryError):
    """No enabled delivery mode can serve the requested source."""


class DeliveryForbidden(DeliveryError):
    """The destination is not allowed by the delivery security policy."""


class DeliveryUpstreamError(DeliveryError):
    """The upstream server refused or failed the request."""


class DeliveryLimitError(DeliveryError):
    """A local delivery limit was reached."""


@dataclass(frozen=True)
class ProxyTarget:
    """A destination and the headers explicitly attached to its token."""

    url: str
    mode: str
    headers: tuple[tuple[str, str], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DeliveryPlan:
    """The selected way to deliver a source to a player."""

    mode: str
    url: str
    proxied: bool
    reason: str
    mediaflow: bool = False


@dataclass(frozen=True)
class ValidatedDestination:
    """A destination that passed scheme, port, allowlist and DNS checks."""

    url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]
