"""HLS playlist rewriting.

The original playlist is fetched by the server, every HTTP(S) URI it contains
is resolved against the playlist URL and replaced with a signed DowFlow URL.
The player only ever calls DowFlow; the actual destination is never accepted
from a query parameter.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Iterable, Mapping
from urllib.parse import quote, urljoin, urlsplit

from fastapi.responses import Response

from .http_proxy import HttpProxy
from .models import DeliveryUnavailable, DeliveryUpstreamError, ProxyTarget
from .security import is_playlist_url, sanitize_headers
from .tokens import TargetTokenError, make_target_token

URI_RE = re.compile(r'URI="([^"]+)"')
MAX_PLAYLIST_LINES = 100_000


class HlsProxy:
    def __init__(
        self,
        http: HttpProxy,
        secret: bytes,
        token_ttl: int,
        base_url: str,
    ) -> None:
        self.http = http
        self.secret = secret
        self.token_ttl = token_ttl
        self.base_url = base_url.rstrip("/")

    @property
    def config(self):
        return self.http.config

    def _proxy_ref(self, ref: str, playlist_url: str, headers: dict[str, str]) -> str | None:
        raw = ref.strip()
        if not raw or raw.startswith("data:") or raw.startswith("skd:"):
            return None
        resolved = urljoin(playlist_url, raw)
        try:
            parsed = urlsplit(resolved)
        except ValueError:
            return None
        if parsed.scheme.lower() not in {"http", "https"}:
            return None
        mode = "hls" if is_playlist_url(resolved) else "segment"
        try:
            token = make_target_token(
                ProxyTarget(url=resolved, mode=mode, headers=tuple(sorted(headers.items()))),
                self.secret,
                self.token_ttl,
            )
        except (TargetTokenError, ValueError):
            return None
        route = "hls" if mode == "hls" else "segment"
        # Players and FFmpeg use the URL suffix to recognise segments.  Keep
        # the original basename after the signed token, never accept it as a
        # destination.
        filename = PurePosixPath(parsed.path).name
        suffix = f"/{quote(filename, safe='')}" if filename else ""
        return f"{self.base_url}/proxy/{route}/{token}{suffix}"

    def rewrite(
        self,
        playlist: str,
        playlist_url: str,
        headers: Iterable[tuple[str, str]] | Mapping[str, str],
    ) -> str:
        if "#EXTM3U" not in playlist:
            raise DeliveryUpstreamError("le contenu reçu n'est pas une playlist HLS")
        safe_headers = sanitize_headers(headers)
        lines = playlist.splitlines()
        if len(lines) > MAX_PLAYLIST_LINES:
            raise DeliveryUnavailable("playlist HLS trop longue")

        rewritten: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                rewritten.append(line)
                continue
            if stripped.startswith("#"):
                if 'URI="' not in line:
                    rewritten.append(line)
                    continue

                def replace(match: re.Match[str]) -> str:
                    proxied = self._proxy_ref(match.group(1), playlist_url, safe_headers)
                    return f'URI="{proxied}"' if proxied else match.group(0)

                rewritten.append(URI_RE.sub(replace, line))
                continue

            proxied = self._proxy_ref(stripped, playlist_url, safe_headers)
            rewritten.append(proxied or line)

        return "\n".join(rewritten) + "\n"

    async def open(
        self,
        target: ProxyTarget,
        request_headers: Iterable[tuple[str, str]] | Mapping[str, str],
    ) -> Response:
        if target.mode != "hls":
            raise DeliveryUnavailable("jeton incompatible avec cette route")
        if not self.config.hls_enabled:
            raise DeliveryUnavailable("le proxy HLS est désactivé")

        playlist = await self.http.fetch_text(
            target,
            request_headers,
            self.config.max_playlist_bytes,
        )
        rewritten = self.rewrite(playlist, target.url, target.headers)
        return Response(
            content=rewritten,
            media_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-store",
                "Access-Control-Allow-Origin": "*",
                "X-DowFlow-Mode": "hls",
            },
        )
