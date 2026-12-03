"""Run ``python -m dowflow_local_server`` on 127.0.0.1:8765."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time

import uvicorn

from .config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    SHUTDOWN_GRACE_SECONDS,
    SHUTDOWN_TIMEOUT_SECONDS,
    public_url,
)

LOGGER = logging.getLogger("dowflow.local-server")


def _watch_parent(registry) -> None:
    """Stop the engines this server owns when the launcher disappears."""
    raw = os.environ.get("DOWFLOW_PARENT_PID", "").strip()
    if not raw.isdigit():
        return
    parent = int(raw)

    def watch() -> None:
        try:
            import psutil  # type: ignore
        except Exception:
            return
        while True:
            time.sleep(2.0)
            if psutil.pid_exists(parent):
                continue
            LOGGER.info("Launcher %s exited; stopping local services", parent)
            try:
                asyncio.run(registry.shutdown())
            except Exception as exc:
                LOGGER.warning("Shutdown after launcher exit failed: %s", exc)
            try:
                import film_service

                film_service.stop_services()
            except Exception:
                pass
            os._exit(0)

    threading.Thread(target=watch, name="dowflow-local-watchdog", daemon=True).start()


def configure_shutdown(application, server) -> None:
    """Wire the authenticated shutdown route to a bounded, stream-aware stop."""
    requested = False

    def close_connections() -> int:
        """Close uvicorn's remaining client transports after the drain grace."""
        state = getattr(server, "server_state", None)
        connections = list(getattr(state, "connections", None) or ())
        closed = 0
        for connection in connections:
            transport = getattr(connection, "transport", None)
            if transport is None:
                continue
            try:
                # abort() (not close()) is required for a slow client that
                # has filled the socket buffer: close() would wait for that
                # buffer to drain and would keep the ASGI task in flow.drain.
                transport.abort()
                closed += 1
            except Exception:
                pass
        return closed

    async def close_streams() -> None:
        proxy = getattr(application.state, "proxy", None)
        try:
            if proxy is not None:
                drain = asyncio.create_task(
                    proxy.close_active(
                        grace=SHUTDOWN_GRACE_SECONDS,
                        abort_clients=close_connections,
                    )
                )
                # Bound this wait even if a library suppresses cancellation.
                # The transport close below is the hard local fallback.
                await asyncio.wait({drain}, timeout=3.0)
                if not drain.done():
                    LOGGER.warning("Proxy drain exceeded its shutdown budget")
        except Exception as exc:
            LOGGER.warning("Active stream shutdown failed: %s", exc)
        finally:
            # A browser can keep its socket open while it drains a buffered
            # segment.  Closing the transport is the final local action; the
            # child services are still stopped by the lifespan below.
            closed = close_connections()
            if closed:
                LOGGER.info("Closed %d client connection(s) at shutdown", closed)

    def request_shutdown() -> None:
        nonlocal requested
        if requested:
            return
        requested = True
        # Stop accepting new work immediately; the active responses are closed
        # by the task below while uvicorn observes its graceful deadline.
        server.should_exit = True
        try:
            asyncio.get_running_loop().create_task(close_streams())
        except RuntimeError:
            pass

    application.state.request_shutdown = request_shutdown


def run(host: str | None = None, port: int | None = None) -> None:
    host = host or os.environ.get("DOWFLOW_LOCAL_SERVER_HOST", DEFAULT_HOST)
    if host not in {"127.0.0.1", "localhost", "::1"}:
        host = DEFAULT_HOST
    port = int(port or os.environ.get("DOWFLOW_LOCAL_SERVER_PORT", DEFAULT_PORT))
    os.environ.setdefault("DOWFLOW_CENTRAL_MODE", "1")
    os.environ.setdefault(
        "DOWFLOW_STREMIO_PUBLIC_URL", f"{public_url(host, port)}/stremio"
    )

    # Network detection is shared with the legacy Flask entry point; the
    # parent watchdog is reimplemented below so it can stop the central
    # registry instead of the legacy process list.
    try:
        import app as legacy_app

        legacy_app._start_network_detection()
    except Exception as exc:
        LOGGER.warning("Network detection unavailable: %s", exc)

    from .app import create_local_server

    application = create_local_server(host=host, port=port)
    _watch_parent(application.state.registry)
    config = uvicorn.Config(
        application,
        host=host,
        port=port,
        log_level="info",
        access_log=False,
        server_header=False,
        date_header=False,
        proxy_headers=False,
        timeout_keep_alive=10,
        # A client can keep an HLS socket open forever.  This is the explicit
        # hard bound; the proxy normally closes the upstream reader earlier.
        timeout_graceful_shutdown=max(1, int(SHUTDOWN_TIMEOUT_SECONDS)),
    )
    server = uvicorn.Server(config)
    # The Electron-owned server is stopped through an authenticated request so
    # uvicorn can run its lifespan shutdown and the ServiceRegistry can stop
    # only the engines it started.
    configure_shutdown(application, server)
    server.run()


if __name__ == "__main__":
    run()
