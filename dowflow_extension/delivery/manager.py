"""Delivery mode selection and public status."""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable, Mapping

from fastapi.responses import Response

from .config import DeliveryConfig
from .direct import DirectDelivery
from .hls_proxy import HlsProxy
from .http_proxy import HttpProxy
from .limits import ConnectionLimiter, Metrics
from .mediaflow_adapter import MediaFlowAdapter
from .models import (
    DeliveryError,
    DeliveryPlan,
    DeliveryUnavailable,
    ProxyTarget,
)
from .security import DestinationGuard, is_playlist_url, sanitize_headers
from .tokens import TargetTokenError, make_target_token, parse_target_token

if TYPE_CHECKING:
    from ..core.reliability import ReliabilityStore


class DeliveryManager:
    def __init__(
        self,
        secret: bytes,
        token_ttl: int,
        base_url: str,
        config: DeliveryConfig,
        reliability: "ReliabilityStore | None" = None,
    ) -> None:
        self.secret = secret
        self.reliability = reliability
        self.token_ttl = token_ttl
        self.base_url = base_url.rstrip("/")
        self.config = config
        self.guard = DestinationGuard(config)
        self.limiter = ConnectionLimiter(config.max_connections)
        self.metrics = Metrics()
        self.http = HttpProxy(secret, token_ttl, self.guard, self.limiter, self.metrics)
        self.hls = HlsProxy(self.http, secret, token_ttl, self.base_url)
        self.mediaflow = MediaFlowAdapter()
        self.direct = DirectDelivery(self.guard)

    def update_config(self, config: DeliveryConfig) -> None:
        self.config = config
        self.guard.update(config)
        self.limiter.set_limit(config.max_connections)

    def proxy_url(self, url: str, mode: str, headers: Iterable[tuple[str, str]] = ()) -> str:
        safe_headers = sanitize_headers(headers)
        token = make_target_token(
            ProxyTarget(url=url, mode=mode, headers=tuple(sorted(safe_headers.items()))),
            self.secret,
            self.token_ttl,
        )
        route = {"hls": "hls", "segment": "segment"}.get(mode, "http")
        return f"{self.base_url}/proxy/{route}/{token}"

    async def plan(
        self,
        url: str,
        requested: str = "auto",
        headers: Iterable[tuple[str, str]] = (),
    ) -> DeliveryPlan:
        requested = (requested or "auto").strip().lower()
        if requested not in {"auto", "direct", "http", "hls", "mediaflow"}:
            raise DeliveryUnavailable("mode de livraison inconnu")

        if requested == "direct":
            if not self.config.direct_enabled:
                raise DeliveryUnavailable("le mode Direct est désactivé")
            return await self.direct.plan(url)

        if requested == "mediaflow":
            mediaflow_url = self.mediaflow.build_url(
                self.config,
                url,
                "hls" if is_playlist_url(url) else "http",
                dict(headers),
            )
            if not mediaflow_url:
                raise DeliveryUnavailable("MediaFlow n'est pas configuré")
            return DeliveryPlan(
                mode="mediaflow",
                url=mediaflow_url,
                proxied=True,
                reason="adaptateur MediaFlow facultatif",
                mediaflow=True,
            )

        if requested == "hls":
            if not self.config.hls_enabled:
                raise DeliveryUnavailable("le proxy HLS est désactivé")
            await self.guard.validate_proxy_url(url)
            return DeliveryPlan(
                mode="hls",
                url=self.proxy_url(url, "hls", headers),
                proxied=True,
                reason="playlist HLS réécrite localement",
            )

        if requested == "http":
            if not self.config.http_enabled:
                raise DeliveryUnavailable("le proxy HTTP est désactivé")
            await self.guard.validate_proxy_url(url)
            return DeliveryPlan(
                mode="http",
                url=self.proxy_url(url, "http", headers),
                proxied=True,
                reason="flux HTTP relayé localement",
            )

        # auto: preserve direct playback when possible, then local proxying.
        if self.config.direct_enabled:
            try:
                return await self.direct.plan(url)
            except DeliveryError:
                pass
        if self.config.hls_enabled and is_playlist_url(url):
            await self.guard.validate_proxy_url(url)
            return DeliveryPlan(
                mode="hls",
                url=self.proxy_url(url, "hls", headers),
                proxied=True,
                reason="playlist HLS réécrite localement",
            )
        if self.config.http_enabled:
            await self.guard.validate_proxy_url(url)
            return DeliveryPlan(
                mode="http",
                url=self.proxy_url(url, "http", headers),
                proxied=True,
                reason="flux HTTP relayé localement",
            )
        if self.config.mediaflow_enabled:
            mediaflow_url = self.mediaflow.build_url(self.config, url, "http", dict(headers))
            if mediaflow_url:
                return DeliveryPlan(
                    mode="mediaflow",
                    url=mediaflow_url,
                    proxied=True,
                    reason="adaptateur MediaFlow facultatif",
                    mediaflow=True,
                )
        raise DeliveryUnavailable("aucun mode de livraison disponible")

    async def open_http(
        self,
        token: str,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
        mode: str,
        method: str = "GET",
    ) -> Response:
        target = parse_target_token(token, self.secret)
        if target.mode != mode:
            raise TargetTokenError("jeton incompatible avec cette route")
        try:
            response = await self.http.open(target, request_headers, mode, method)
        except Exception:
            if self.reliability is not None:
                self.reliability.record_delivery(mode, False)
            raise
        if self.reliability is not None:
            self.reliability.record_delivery(mode, True)
        return response

    async def open_hls(
        self,
        token: str,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
    ) -> Response:
        target = parse_target_token(token, self.secret)
        if target.mode != "hls":
            raise TargetTokenError("jeton incompatible avec cette route")
        try:
            response = await self.hls.open(target, request_headers)
        except Exception:
            if self.reliability is not None:
                self.reliability.record_delivery("hls", False)
            raise
        if self.reliability is not None:
            self.reliability.record_delivery("hls", True)
        return response

    async def status(self, *, check_mediaflow: bool = True) -> dict[str, object]:
        mediaflow = (
            await self.mediaflow.health(self.config)
            if check_mediaflow
            else self.mediaflow.status_cached(self.config)
        )
        return {
            "enabled_modes": {
                "direct": self.config.direct_enabled,
                "http": self.config.http_enabled,
                "hls": self.config.hls_enabled,
                "mediaflow": self.config.mediaflow_enabled,
            },
            "connections": {
                "active": self.limiter.active,
                "limit": self.limiter.limit,
            },
            "allowed_domains": list(self.config.allowed_domains),
            "allowed_ports": list(self.config.allowed_ports),
            "allow_loopback": self.config.allow_loopback,
            "max_playlist_bytes": self.config.max_playlist_bytes,
            "max_stream_bytes": self.config.max_stream_bytes,
            "mediaflow": mediaflow,
            "metrics": self.metrics.snapshot(),
        }
