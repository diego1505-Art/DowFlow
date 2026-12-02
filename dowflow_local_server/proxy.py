"""Streaming HTTP/WebSocket reverse proxy.

The proxy forwards method, query, body and the headers a player needs
(``Range``, ``If-Range``, ``Accept``) without buffering media.  Small JSON and
HLS responses are rewritten so a client can never discover an engine's private
port and bypass the central entry point.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from urllib.parse import urlsplit

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

LOGGER = logging.getLogger("dowflow.local-server.proxy")

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
JSON_TYPES = frozenset(
    {
        "application/json",
        "application/manifest+json",
        "application/problem+json",
        "text/json",
    }
)
HLS_TYPES = frozenset(
    {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
    }
)
REWRITE_LIMIT = 4 * 1024 * 1024
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")


def _loopback_origins(upstream: str) -> list[str]:
    parsed = urlsplit(upstream)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    origins: list[str] = []
    for scheme in (parsed.scheme, "http", "https"):
        for host in LOOPBACK_NAMES:
            authority = f"[{host}]" if ":" in host else host
            origins.append(f"{scheme}://{authority}:{port}")
    return list(dict.fromkeys(origins))


def rewrite_public_urls(
    text: str,
    *,
    upstream: str,
    public_base: str,
    public_prefix: str,
) -> str:
    """Replace private engine origins with the central public URL."""
    replacement = public_base.rstrip("/") + public_prefix
    for origin in _loopback_origins(upstream):
        text = text.replace(origin, replacement)

    # HLS playlists occasionally use root-relative segment paths.  They must
    # stay below the public prefix when the playlist is served through one.
    if public_prefix:
        lines: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if (
                stripped.startswith("/")
                and not stripped.startswith("//")
                and not stripped.startswith(("/addon/", "/stremio/", "/engines/"))
            ):
                line = line.replace(stripped, public_prefix.rstrip("/") + stripped, 1)
            lines.append(line)
        text = "\n".join(lines)
    return text


def _rewrite_location(
    value: str, *, upstream: str, public_base: str, public_prefix: str
) -> str:
    for origin in _loopback_origins(upstream):
        if value.startswith(origin):
            return public_base.rstrip("/") + public_prefix + value[len(origin) :]
    if public_prefix and value.startswith("/") and not value.startswith("//"):
        return public_prefix.rstrip("/") + value
    return value


def _response_headers(
    response: httpx.Response,
    *,
    upstream: str,
    public_base: str,
    public_prefix: str,
    drop_encoding: bool = False,
    body_length: int | None = None,
) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    for name, value in response.headers.multi_items():
        lower = name.lower()
        if lower in HOP_BY_HOP:
            continue
        if drop_encoding and lower in {"content-encoding", "content-length"}:
            continue
        if lower == "location":
            value = _rewrite_location(
                value,
                upstream=upstream,
                public_base=public_base,
                public_prefix=public_prefix,
            )
        headers.append((name, value))
    if body_length is not None:
        headers = [
            (name, value)
            for name, value in headers
            if name.lower() != "content-length"
        ]
        headers.append(("content-length", str(body_length)))
    return headers


class ProxyClient:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client
        self._lock = asyncio.Lock()

    async def client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        async with self._lock:
            if self._client is None:
                self._client = httpx.AsyncClient(
                    follow_redirects=False,
                    timeout=httpx.Timeout(300.0, connect=5.0),
                )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def forward(
        self,
        request: Request,
        upstream: str,
        *,
        strip_prefix: str = "",
        public_prefix: str = "",
        public_base: str,
        service: str = "",
        rewrite: bool = True,
    ) -> Response:
        path = request.url.path
        if strip_prefix and path.startswith(strip_prefix):
            path = path[len(strip_prefix) :] or "/"
        url = upstream.rstrip("/") + path
        if request.url.query:
            url += "?" + request.url.query

        headers = [
            (name, value)
            for name, value in request.headers.items()
            if name.lower() not in HOP_BY_HOP
            and name.lower() not in {"host", "content-length"}
        ]
        content = request.stream() if request.method in BODY_METHODS else None
        client = await self.client()
        try:
            outbound = client.build_request(
                request.method,
                url,
                headers=headers,
                content=content,
            )
            response = await client.send(outbound, stream=True)
        except httpx.HTTPError as exc:
            LOGGER.warning("Proxy to %s failed: %s", service or upstream, exc)
            return JSONResponse(
                {
                    "error": "moteur local indisponible",
                    "service": service or None,
                    "detail": str(exc),
                },
                status_code=502,
                headers={"Cache-Control": "no-store"},
            )

        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        is_hls = content_type in HLS_TYPES or path.lower().endswith(".m3u8")
        should_rewrite = (
            rewrite
            and request.method != "HEAD"
            and response.status_code not in {204, 304}
            and (content_type in JSON_TYPES or is_hls)
        )
        if should_rewrite:
            body = await response.aread()
            await response.aclose()
            if len(body) <= REWRITE_LIMIT:
                text = body.decode("utf-8", "replace")
                text = rewrite_public_urls(
                    text,
                    upstream=upstream,
                    public_base=public_base,
                    public_prefix=public_prefix,
                )
                body = text.encode("utf-8")
            headers = _response_headers(
                response,
                upstream=upstream,
                public_base=public_base,
                public_prefix=public_prefix,
                drop_encoding=True,
                body_length=len(body),
            )
            return Response(
                content=body,
                status_code=response.status_code,
                headers=dict(headers),
            )

        headers = _response_headers(
            response,
            upstream=upstream,
            public_base=public_base,
            public_prefix=public_prefix,
        )
        if request.method == "HEAD":
            await response.aclose()
            return Response(status_code=response.status_code, headers=dict(headers))
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            headers=dict(headers),
            background=BackgroundTask(response.aclose),
        )

    async def forward_websocket(
        self,
        websocket,
        upstream: str,
        *,
        strip_prefix: str = "",
        service: str = "",
    ) -> None:
        try:
            import websockets
        except Exception:
            LOGGER.warning("WebSocket proxy unavailable: websockets is not installed")
            await websocket.close(code=1011, reason="WebSocket proxy unavailable")
            return

        path = websocket.url.path
        if strip_prefix and path.startswith(strip_prefix):
            path = path[len(strip_prefix) :] or "/"
        target = upstream.rstrip("/") + path
        if websocket.url.query:
            target += "?" + websocket.url.query
        if target.startswith("http://"):
            target = "ws://" + target[len("http://") :]
        elif target.startswith("https://"):
            target = "wss://" + target[len("https://") :]

        protocols = [
            item.strip()
            for item in websocket.headers.get("sec-websocket-protocol", "").split(",")
            if item.strip()
        ]
        # The handshake headers are generated by the upstream client; copying
        # Sec-WebSocket-Key would send it twice and the upstream would reject
        # the connection.
        headers = {
            name: value
            for name, value in websocket.headers.items()
            if name.lower() not in HOP_BY_HOP
            and name.lower() != "host"
            and not name.lower().startswith("sec-websocket-")
        }
        parameters = inspect.signature(websockets.connect).parameters
        extra = (
            {"additional_headers": headers}
            if "additional_headers" in parameters
            else {"extra_headers": headers}
        )
        if protocols:
            extra["subprotocols"] = protocols
        try:
            async with websockets.connect(target, max_size=None, open_timeout=10, **extra) as remote:
                await websocket.accept(subprotocol=remote.subprotocol)

                async def client_to_remote() -> None:
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            break
                        if message.get("text") is not None:
                            await remote.send(message["text"])
                        elif message.get("bytes") is not None:
                            await remote.send(message["bytes"])

                async def remote_to_client() -> None:
                    async for message in remote:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                        else:
                            await websocket.send_text(message)

                tasks = {
                    asyncio.create_task(client_to_remote()),
                    asyncio.create_task(remote_to_client()),
                }
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                for task in done:
                    try:
                        task.result()
                    except Exception:
                        pass
                try:
                    await websocket.close()
                except Exception:
                    pass
        except Exception as exc:
            LOGGER.warning("WebSocket proxy to %s failed: %s", service or target, exc)
            try:
                await websocket.close(code=1011, reason="moteur local indisponible")
            except Exception:
                pass
