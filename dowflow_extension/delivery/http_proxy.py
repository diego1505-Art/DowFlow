"""HTTP and HLS-segment proxying with streaming backpressure."""

from __future__ import annotations

import logging
from typing import Iterable, Mapping
from urllib.parse import urljoin

import httpx
from fastapi.responses import Response, StreamingResponse

from .limits import ConnectionLimiter, Metrics
from .models import (
    DeliveryLimitError,
    DeliveryPlan,
    DeliveryUnavailable,
    DeliveryUpstreamError,
    ProxyTarget,
)
from .security import (
    DestinationGuard,
    filter_response_headers,
    sanitize_headers,
    sanitize_request_headers,
)

LOGGER = logging.getLogger("dowflow_extension.delivery")


class HttpProxy:
    def __init__(
        self,
        secret: bytes,
        token_ttl: int,
        guard: DestinationGuard,
        limiter: ConnectionLimiter,
        metrics: Metrics,
    ) -> None:
        self.secret = secret
        self.token_ttl = token_ttl
        self.guard = guard
        self.limiter = limiter
        self.metrics = metrics

    @property
    def config(self):
        return self.guard.config

    def _headers(
        self,
        target: ProxyTarget,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
    ) -> dict[str, str]:
        headers = {
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "User-Agent": self.config.user_agent,
        }
        headers.update(sanitize_headers(target.headers))
        headers.update(sanitize_request_headers(request_headers))
        return headers

    def _client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(
            connect=self.config.connect_timeout,
            read=self.config.read_timeout,
            write=self.config.read_timeout,
            pool=self.config.connect_timeout,
        )
        return httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        )

    async def _follow(
        self,
        target: ProxyTarget,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
        method: str,
    ) -> tuple[httpx.Response, httpx.AsyncClient, str]:
        current = target.url
        for attempt in range(self.config.max_redirects + 1):
            await self.guard.validate_proxy_url(current)
            client = self._client()
            request = client.build_request(
                method,
                current,
                headers=self._headers(target, request_headers),
            )
            try:
                response = await client.send(request, stream=True)
            except (httpx.HTTPError, OSError) as exc:
                await client.aclose()
                raise DeliveryUpstreamError(f"connexion amont impossible : {exc}") from exc

            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location", "")
                await response.aclose()
                await client.aclose()
                if not location:
                    raise DeliveryUpstreamError("redirection sans Location")
                if attempt >= self.config.max_redirects:
                    raise DeliveryUpstreamError("trop de redirections")
                current = urljoin(current, location)
                continue
            return response, client, current

        raise DeliveryUpstreamError("trop de redirections")

    def _response_headers(self, response: httpx.Response, cache_control: str) -> dict[str, str]:
        headers = filter_response_headers(response.headers)
        headers.setdefault("content-type", "application/octet-stream")
        headers["access-control-allow-origin"] = "*"
        headers["access-control-expose-headers"] = (
            "Content-Range, Accept-Ranges, Content-Length, Content-Type"
        )
        headers["cache-control"] = cache_control
        headers["x-dowflow-mode"] = "http"
        if self.config.max_stream_bytes:
            headers.pop("content-length", None)
        return headers

    async def open(
        self,
        target: ProxyTarget,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
        mode: str,
        method: str = "GET",
    ) -> Response:
        if target.mode != mode:
            raise DeliveryUnavailable("jeton incompatible avec cette route")
        if method not in {"GET", "HEAD"}:
            raise DeliveryUnavailable("méthode non autorisée")
        if mode == "http" and not self.config.http_enabled:
            raise DeliveryUnavailable("le proxy HTTP est désactivé")
        if mode == "segment" and not self.config.hls_enabled:
            raise DeliveryUnavailable("le proxy HLS est désactivé")

        # Validate before taking a connection slot.
        await self.guard.validate_proxy_url(target.url)
        if not await self.limiter.acquire():
            raise DeliveryLimitError("limite de connexions de livraison atteinte")
        self.metrics.start(mode)

        try:
            response, client, _ = await self._follow(target, request_headers, method)
        except Exception as exc:
            self.limiter.release()
            self.metrics.finish(mode, str(exc))
            raise

        headers = self._response_headers(response, "private, max-age=0")
        status = response.status_code

        if status >= 400:
            await response.aclose()
            await client.aclose()
            self.limiter.release()
            self.metrics.finish(mode, f"amont {status}")
            raise DeliveryUpstreamError(f"le serveur amont a répondu {status}")

        if method == "HEAD" or status in {204, 304}:
            await response.aclose()
            await client.aclose()
            self.limiter.release()
            self.metrics.finish(mode)
            return Response(status_code=status, headers=headers)

        async def body():
            total = 0
            error = ""
            try:
                async for chunk in response.aiter_raw():
                    if not chunk:
                        continue
                    total += len(chunk)
                    self.metrics.add_bytes(mode, len(chunk))
                    yield chunk
                    if self.config.max_stream_bytes and total >= self.config.max_stream_bytes:
                        break
            except Exception as exc:  # client disconnect or upstream reset
                error = str(exc)
                LOGGER.debug("delivery stream ended: %s", exc)
            finally:
                await response.aclose()
                await client.aclose()
                self.limiter.release()
                self.metrics.finish(mode, error)

        return StreamingResponse(
            body(),
            status_code=status,
            headers=headers,
            media_type=None,
        )

    async def fetch_text(
        self,
        target: ProxyTarget,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
        max_bytes: int,
    ) -> str:
        """Fetch a playlist without ever buffering an unbounded response."""
        await self.guard.validate_proxy_url(target.url)
        if not await self.limiter.acquire():
            raise DeliveryLimitError("limite de connexions de livraison atteinte")
        self.metrics.start("hls")

        response = None
        client = None
        total = 0
        try:
            response, client, _ = await self._follow(target, request_headers, "GET")
            if response.status_code >= 400:
                raise DeliveryUpstreamError(f"le serveur amont a répondu {response.status_code}")
            if response.status_code not in {200, 206}:
                raise DeliveryUpstreamError(f"réponse amont inattendue : {response.status_code}")

            chunks: list[bytes] = []
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise DeliveryLimitError("playlist HLS trop volumineuse")
                chunks.append(chunk)
            raw = b"".join(chunks)
            return raw.decode("utf-8", errors="replace")
        except Exception as exc:
            self.metrics.finish("hls", str(exc))
            raise
        else:
            self.metrics.finish("hls")
        finally:
            if response is not None:
                await response.aclose()
            if client is not None:
                await client.aclose()
            self.limiter.release()
