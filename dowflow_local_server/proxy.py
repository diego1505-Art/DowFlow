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
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from .config import (
    PROXY_MAX_CONNECTIONS,
    PROXY_POOL_TIMEOUT_SECONDS,
    SHUTDOWN_GRACE_SECONDS,
)

LOGGER = logging.getLogger("dowflow.local-server.proxy")

# Status of the HTTP 499 convention: the browser closed the request, so there
# is nobody left to answer.
CLIENT_CLOSED_STATUS = 499


class _ClientDisconnected(Exception):
    """The browser closed its request before the upstream answered."""


async def _wait_for_disconnect(receive) -> None:
    while True:
        message = await receive()
        if message.get("type") == "http.disconnect":
            return


def _consume_task_result(task: asyncio.Future) -> None:
    """Mark an abandoned task's exception as retrieved."""
    if not task.cancelled():
        task.exception()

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
# Request bodies up to this size are read before the upstream call so it can
# still be cancelled when the browser leaves (a magnet ``/create`` JSON body).
BODY_BUFFER_LIMIT = 1024 * 1024
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")


class ProxyStreamingResponse(StreamingResponse):
    """A proxy stream that ends as soon as either side closes.

    Starlette's compatibility path for ASGI 2.3 starts a second task that
    waits for ``http.disconnect``.  On an explicit server shutdown that task
    can keep uvicorn's graceful wait alive after the upstream reader has been
    closed.  Uvicorn does not cancel the request task when the browser closes
    its socket (its ``send`` silently drops the remaining chunks), so this
    response drives the stream itself: it watches ``http.disconnect`` and
    cancels the upstream reader at once.  Without that watch, a seek, an
    aborted segment or Back kept the pooled connection busy until the
    upstream ended or the read timeout fired.
    """

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await super().__call__(scope, receive, send)
            return
        scope = dict(scope)
        asgi = dict(scope.get("asgi") or {})
        asgi["spec_version"] = "2.4"
        scope["asgi"] = asgi

        stream_task = asyncio.ensure_future(self.stream_response(send))
        disconnect_task = asyncio.ensure_future(_wait_for_disconnect(receive))
        failure: BaseException | None = None
        try:
            done, _pending = await asyncio.wait(
                {stream_task, disconnect_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if stream_task in done:
                disconnect_task.cancel()
                if not stream_task.cancelled():
                    failure = stream_task.exception()
            else:
                # The browser closed its request: stop reading the upstream
                # now so the pool slot returns at once.
                stream_task.cancel()
        finally:
            if not stream_task.done():
                stream_task.cancel()
            if not disconnect_task.done():
                disconnect_task.cancel()
                disconnect_task.add_done_callback(_consume_task_result)
            await asyncio.gather(stream_task, disconnect_task, return_exceptions=True)
            close = getattr(self.body_iterator, "aclose", None)
            if close is not None:
                # Closing the generator runs the reader's ``finally``, which
                # closes the upstream response even when the stream task was
                # cancelled while waiting to send a chunk.
                await close()
            if self.background is not None:
                await self.background()
        if failure is not None:
            raise failure


def _large_body(request: Request) -> bool:
    length = request.headers.get("content-length")
    if length is None:
        return False
    try:
        return int(length) > BODY_BUFFER_LIMIT
    except ValueError:
        return True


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
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        timeout: float = 300.0,
        connect_timeout: float | None = None,
        pool_timeout: float | None = None,
        max_connections: int | None = None,
    ) -> None:
        self._client = client
        self._lock = asyncio.Lock()
        self._active_responses: set[httpx.Response] = set()
        self._active_tasks: set[asyncio.Task] = set()
        self._active_websockets: set[object] = set()
        self._closing = False
        # ``timeout`` is the per-read bound: how long the upstream may stay
        # silent before the first byte and between two chunks.  It is not a
        # total duration limit, so a long film keeps streaming.  The Streaming
        # Server itself has no timeout; this is the only enforced bound.
        self.timeout = max(0.05, float(timeout))
        self.connect_timeout = max(
            0.05,
            float(
                connect_timeout
                if connect_timeout is not None
                else min(5.0, self.timeout)
            ),
        )
        # Waiting for a free pool slot is bounded separately from the read
        # timeout: a saturated pool must answer 504 in seconds, not keep the
        # request queued for two minutes.
        self.pool_timeout = max(
            0.05,
            float(
                pool_timeout
                if pool_timeout is not None
                else min(PROXY_POOL_TIMEOUT_SECONDS, self.timeout)
            ),
        )
        self.max_connections = max(
            2,
            int(max_connections if max_connections is not None else PROXY_MAX_CONNECTIONS),
        )

    async def client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        async with self._lock:
            if self._client is None:
                self._client = httpx.AsyncClient(
                    follow_redirects=False,
                    limits=httpx.Limits(
                        max_connections=self.max_connections,
                        max_keepalive_connections=min(20, self.max_connections),
                    ),
                    timeout=httpx.Timeout(
                        self.timeout,
                        connect=self.connect_timeout,
                        pool=self.pool_timeout,
                    ),
                )
        return self._client

    async def aclose(self) -> None:
        await self.close_active()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def close_active(
        self,
        grace: float | None = None,
        abort_clients: Callable[[], None] | None = None,
    ) -> None:
        """Stop readers and tasks owned by this proxy.

        Closing the upstream response ends an HLS/segment stream even when the
        browser keeps its request socket open.  Remaining request tasks are
        cancelled after a short grace period, and the uvicorn graceful-shutdown
        deadline is the final hard bound.
        """
        self._closing = True
        responses = list(self._active_responses)
        LOGGER.info(
            "Proxy shutdown: %d active response(s), %d active task(s)",
            len(responses),
            len(self._active_tasks),
        )
        for response in responses:
            # A slow client can keep a response object readable long after the
            # upstream socket was closed.  Never let that abort the shutdown
            # drain before the active request tasks are cancelled.
            try:
                await asyncio.wait_for(
                    self._release_response(response), timeout=0.5
                )
            except asyncio.TimeoutError:
                LOGGER.warning("Timed out closing an active proxy response")

        websockets = list(self._active_websockets)
        for websocket in websockets:
            try:
                await websocket.close(code=1001, reason="serveur en cours d'arrêt")
            except Exception:
                pass

        current = asyncio.current_task()
        tasks = [
            task
            for task in self._active_tasks
            if task is not current and not task.done()
        ]
        if tasks:
            LOGGER.info("Proxy shutdown: cancelling %d request task(s)", len(tasks))
            await asyncio.sleep(
                max(0.0, SHUTDOWN_GRACE_SECONDS if grace is None else grace)
            )
            # A slow client can be blocked in the ASGI send.  Give the
            # transport owner a chance to abort it first, so the generator
            # observes ``_closing`` and completes without an ASGI traceback.
            if abort_clients is not None:
                try:
                    abort_clients()
                except Exception as exc:
                    LOGGER.warning("Client connection abort failed: %s", exc)
            _done, pending = await asyncio.wait(tasks, timeout=0.75)
            for task in pending:
                if not task.done():
                    task.cancel()
            if pending:
                try:
                    # Do not await the cancellation to completion: a task
                    # blocked in an ASGI send can swallow CancelledError until
                    # uvicorn's global deadline.  Uvicorn owns the client
                    # transport; the caller closes it next so drain can finish.
                    _, still_pending = await asyncio.wait(pending, timeout=1.0)
                    if still_pending:
                        LOGGER.warning(
                            "%d request task(s) still draining after cancellation",
                            len(still_pending),
                        )
                except Exception as exc:
                    LOGGER.warning("Request task drain failed: %s", exc)

    async def _release_response(self, response: httpx.Response) -> None:
        self._active_responses.discard(response)
        try:
            await response.aclose()
        except Exception:
            pass

    async def _stream_response(self, response: httpx.Response):
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            async for chunk in response.aiter_raw():
                if self._closing:
                    break
                yield chunk
        except httpx.TimeoutException:
            # Headers are already sent, so a 504 is impossible here.  Closing
            # the response is the correct answer: the player reconnects and
            # the stalled engine is not kept alive by a silent reader.
            LOGGER.warning(
                "Upstream stalled mid-stream after %.1fs; closing the reader",
                self.timeout,
            )
        except Exception as exc:
            # A seek, a player abort or a restarted server closes the upstream
            # socket in the middle of a segment.  The player reconnects on its
            # own; one debug line instead of a full ASGI traceback.
            LOGGER.debug("Upstream stream ended early: %s", exc)
        finally:
            if task is not None:
                self._active_tasks.discard(task)
            await self._release_response(response)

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
        if self._closing:
            return self._proxy_error(
                503, service, "shutdown", "serveur en cours d'arrêt"
            )
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            return await self._forward(
                request,
                upstream,
                strip_prefix=strip_prefix,
                public_prefix=public_prefix,
                public_base=public_base,
                service=service,
                rewrite=rewrite,
            )
        finally:
            if task is not None:
                self._active_tasks.discard(task)

    async def _forward(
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
        stream_body = False
        content: bytes | None = None
        if request.method in BODY_METHODS:
            if _large_body(request):
                # A large upload keeps streaming; it cannot be replayed.
                stream_body = True
            else:
                content = await request.body()
        client = await self.client()
        started = time.monotonic()
        try:
            outbound = client.build_request(
                request.method,
                url,
                headers=headers,
                content=request.stream() if stream_body else content,
            )
            try:
                if stream_body:
                    response = await client.send(outbound, stream=True)
                else:
                    # The request body is already known, so the call can be
                    # abandoned as soon as the browser goes away.
                    response = await self._send_or_disconnect(client, outbound, request)
            except _ClientDisconnected:
                return Response(status_code=CLIENT_CLOSED_STATUS)
            self._active_responses.add(response)
        except httpx.TimeoutException as exc:
            elapsed = time.monotonic() - started
            limit = (
                self.connect_timeout
                if isinstance(exc, httpx.ConnectTimeout)
                else self.pool_timeout
                if isinstance(exc, httpx.PoolTimeout)
                else self.timeout
            )
            LOGGER.warning(
                "Proxy to %s timed out after %.1fs: %s",
                service or upstream,
                elapsed,
                type(exc).__name__,
            )
            return self._proxy_error(
                504,
                service,
                "timeout",
                f"{type(exc).__name__} après {elapsed:.1f}s (limite {limit:g}s)",
            )
        except httpx.HTTPError as exc:
            LOGGER.warning("Proxy to %s failed: %s", service or upstream, exc)
            return self._proxy_error(502, service, "upstream", str(exc))

        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        is_hls = content_type in HLS_TYPES or path.lower().endswith(".m3u8")
        should_rewrite = (
            rewrite
            and request.method != "HEAD"
            and response.status_code not in {204, 304}
            and (content_type in JSON_TYPES or is_hls)
        )
        if should_rewrite:
            try:
                body = await response.aread()
            except httpx.TimeoutException as exc:
                await self._release_response(response)
                LOGGER.warning(
                    "Proxy to %s timed out while reading %s: %s",
                    service or upstream,
                    path,
                    type(exc).__name__,
                )
                return self._proxy_error(
                    504,
                    service,
                    "timeout",
                    f"{type(exc).__name__} pendant la lecture (limite {self.timeout:g}s)",
                )
            except httpx.HTTPError as exc:
                await self._release_response(response)
                LOGGER.warning("Proxy to %s failed while reading: %s", service or upstream, exc)
                return self._proxy_error(502, service, "upstream", str(exc))
            await self._release_response(response)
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
            await self._release_response(response)
            return Response(status_code=response.status_code, headers=dict(headers))
        return ProxyStreamingResponse(
            self._stream_response(response),
            status_code=response.status_code,
            headers=dict(headers),
            background=BackgroundTask(self._release_response, response),
        )

    async def _send_or_disconnect(
        self, client: httpx.AsyncClient, outbound: httpx.Request, request: Request
    ) -> httpx.Response:
        """Wait for the upstream answer, unless the browser gives up first.

        A cold or dead torrent keeps the Streaming Server silent for up to
        ``timeout`` seconds.  When the player aborts its request (seek, retry,
        Back), the slot must return to the pool at once: holding it for two
        minutes per abandoned request is how the pool fills up and every
        other proxied call starts failing with PoolTimeout.  Cancelling a
        pending httpx send closes its upstream connection and frees the slot.
        """
        send_task = asyncio.ensure_future(client.send(outbound, stream=True))
        watch_task = asyncio.ensure_future(_wait_for_disconnect(request.receive))
        try:
            done, _pending = await asyncio.wait(
                {send_task, watch_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if send_task in done:
                return send_task.result()
            send_task.cancel()
            try:
                await send_task
            except (asyncio.CancelledError, httpx.HTTPError):
                pass
            raise _ClientDisconnected
        finally:
            watch_task.cancel()
            if not send_task.done():
                send_task.cancel()
                send_task.add_done_callback(_consume_task_result)

    @staticmethod
    def _proxy_error(
        status_code: int,
        service: str,
        reason: str,
        detail: str,
    ) -> JSONResponse:
        return JSONResponse(
            {
                "error": "moteur local indisponible",
                "service": service or None,
                "reason": reason,
                "detail": detail,
            },
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )

    async def forward_websocket(
        self,
        websocket,
        upstream: str,
        *,
        strip_prefix: str = "",
        service: str = "",
    ) -> None:
        if self._closing:
            await websocket.close(code=1001, reason="serveur en cours d'arrêt")
            return
        task = asyncio.current_task()
        self._active_websockets.add(websocket)
        if task is not None:
            self._active_tasks.add(task)
        try:
            await self._forward_websocket(
                websocket,
                upstream,
                strip_prefix=strip_prefix,
                service=service,
            )
        finally:
            self._active_websockets.discard(websocket)
            if task is not None:
                self._active_tasks.discard(task)

    async def _forward_websocket(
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
