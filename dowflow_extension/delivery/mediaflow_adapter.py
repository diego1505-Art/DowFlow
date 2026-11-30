"""Optional MediaFlow Proxy adapter.

MediaFlow is never started, required or called while disabled.  The adapter
only builds documented URLs and performs an explicit health probe when the
page or a diagnostic asks for it.
"""

from __future__ import annotations

import time
from typing import Mapping
from urllib.parse import urlencode

import httpx

from .config import DeliveryConfig


class MediaFlowAdapter:
    def __init__(self) -> None:
        self._last_state: dict[str, object] | None = None
        self._last_check = 0.0

    def _state(
        self,
        *,
        enabled: bool,
        configured: bool,
        online: bool = False,
        message: str = "",
    ) -> dict[str, object]:
        return {
            "enabled": enabled,
            "configured": configured,
            "online": online,
            "message": message,
            "checked_at": int(time.time()) if configured else 0,
        }

    def build_url(
        self,
        config: DeliveryConfig,
        target_url: str,
        kind: str,
        headers: Mapping[str, str] | None = None,
    ) -> str | None:
        if not (config.mediaflow_enabled and config.mediaflow_url):
            return None
        endpoint = (
            "/proxy/hls/manifest.m3u8" if kind == "hls" else "/proxy/stream"
        )
        params: dict[str, str] = {"d": target_url}
        if config.mediaflow_api_password:
            params["api_password"] = config.mediaflow_api_password
        for name, value in (headers or {}).items():
            key = str(name).strip().lower()
            if key in {"referer", "origin", "user-agent"} and value:
                params[f"h_{key}"] = str(value)
        base = config.mediaflow_url.rstrip("/")
        return f"{base}{endpoint}?{urlencode(params)}"

    async def health(self, config: DeliveryConfig, *, force: bool = False) -> dict[str, object]:
        if not config.mediaflow_enabled:
            return self._state(enabled=False, configured=False, message="désactivé")
        if not config.mediaflow_url:
            return self._state(
                enabled=True,
                configured=False,
                message="URL MediaFlow non configurée",
            )

        now = time.monotonic()
        if not force and self._last_state is not None and now - self._last_check < 20:
            return dict(self._last_state)

        base = config.mediaflow_url.rstrip("/")
        params = {}
        if config.mediaflow_api_password:
            params["api_password"] = config.mediaflow_api_password
        timeout = httpx.Timeout(
            connect=min(config.mediaflow_timeout, 3.0),
            read=config.mediaflow_timeout,
            write=config.mediaflow_timeout,
            pool=config.mediaflow_timeout,
        )
        state = self._state(
            enabled=True,
            configured=True,
            online=False,
            message="MediaFlow indisponible",
        )
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                for suffix in ("/proxy/ip", "/health"):
                    try:
                        response = await client.get(f"{base}{suffix}", params=params)
                    except (httpx.HTTPError, OSError):
                        continue
                    if 200 <= response.status_code < 300:
                        state = self._state(
                            enabled=True,
                            configured=True,
                            online=True,
                            message="MediaFlow en ligne",
                        )
                        break
        except Exception:
            state = self._state(
                enabled=True,
                configured=True,
                online=False,
                message="MediaFlow indisponible",
            )

        self._last_state = state
        self._last_check = now
        return dict(state)

    def status_cached(self, config: DeliveryConfig) -> dict[str, object]:
        if not config.mediaflow_enabled:
            return self._state(enabled=False, configured=False, message="désactivé")
        if not config.mediaflow_url:
            return self._state(
                enabled=True,
                configured=False,
                message="URL MediaFlow non configurée",
            )
        return dict(
            self._last_state
            or self._state(
                enabled=True,
                configured=True,
                online=False,
                message="état non vérifié",
            )
        )
