"""Run ``python -m dowflow_local_server`` on 127.0.0.1:8765."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from parent_watchdog import (
    contain_process_tree,
    install_console_shutdown,
    parent_ids,
    run_cleanup_with_fallback,
    wait_for_parent_exit,
)

from .config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    SHUTDOWN_GRACE_SECONDS,
    SHUTDOWN_TIMEOUT_SECONDS,
    public_url,
)

LOGGER = logging.getLogger("dowflow.local-server")
_CLEANUP_TIMEOUT_SECONDS = 5.0


def _a2wsgi_available() -> bool:
    try:
        import a2wsgi  # noqa: F401
    except ImportError:
        return False
    return True


def _ensure_wsgi_bridge() -> None:
    """Install the bridge when an older launcher updated around us.

    The launcher checks dependencies before applying a project update.  On the
    first launch after that update, the already-running old launcher therefore
    starts this new server with the previous environment; installing the
    current requirements here keeps that transition from becoming a crash.
    """
    if _a2wsgi_available():
        return
    if getattr(sys, "frozen", False):
        raise ImportError("a2wsgi is missing from the packaged application")
    requirements = Path(__file__).resolve().parent.parent / "requirements.txt"
    LOGGER.info("a2wsgi missing; installing the bridge package (requirements: %s)", requirements)
    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "-q",
                "a2wsgi>=1.10,<2",
            ],
            check=False,
            timeout=45,
        )
    except subprocess.TimeoutExpired as error:
        raise ImportError("Timed out installing a2wsgi") from error
    if not _a2wsgi_available():
        raise ImportError("a2wsgi is still missing after installation")


def _start_download_queue() -> None:
    """Start the download queue before a page can restore an old list.

    ``app.run_server`` starts the queue in the legacy entry point, but this
    server serves ``/video`` itself.  Without this call the lists left by a
    previous run were never closed, so the old playlist banner came back on
    every launch and the dispatcher never ran.  The call is safe when the
    queue already started: it only returns.
    """
    try:
        import download_core

        download_core.start()
    except Exception as exc:  # a broken queue must not stop the server
        LOGGER.warning("Download queue unavailable: %s", exc)


def _warm_film_engines() -> None:
    """Start the Movies / Series stack with the server, not with a page.

    Comet answers tens of seconds after it starts, while Stremio asks the
    addon for streams the moment a film page opens.  A cold engine makes the
    addon answer ``{"streams": []}`` and the DowFlow group silently
    disappears.  Warming the stack in the background gives the first film page
    a ready engine, and a failure is only logged.

    A Video-only or Music-only setup ships no Films page: starting Comet and
    the Streaming Server there downloads processes and writes a profile for a
    feature the user did not install.  Only the editions that serve Films warm
    their stack.
    """
    try:
        from config import get_app_scope

        if get_app_scope() not in {"all", "film"}:
            return
        import film_service

        errors = film_service.ensure_stack()
    except Exception as exc:
        LOGGER.warning("Film engines could not warm up: %s", exc)
        return
    if errors:
        LOGGER.warning("Film engines reported: %s", "; ".join(errors))


def _stop_owned_services(registry) -> None:
    """Stop the engines and film services this server started."""
    # Film services can be stale processes from an earlier launch.  Stop them
    # before the registry: a registry or manager step that blocks must not
    # skip the only cleanup that can reach those processes.
    try:
        import film_service

        film_service.stop_services(timeout=5.0)
    except Exception:
        pass
    try:
        asyncio.run(registry.shutdown())
    except Exception as exc:
        LOGGER.warning("Clean shutdown failed: %s", exc)
    # A lock created on the server loop cannot be reused from another thread;
    # the synchronous manager stop is the safety net that still closes every
    # engine this DowFlow owns.
    try:
        registry.manager.stop()
    except Exception as exc:
        LOGGER.warning("Engine cleanup failed: %s", exc)


def _watch_parent(registry) -> None:
    """Stop the engines this server owns when the launcher disappears."""
    parents = parent_ids()
    if not parents:
        return

    def watch() -> None:
        parent = wait_for_parent_exit(parents, 1.0)
        if parent is None:
            return
        LOGGER.info("Launcher %s exited; stopping local services", parent)
        # Never keep the port because one engine ignored its stop request.
        # A blocked cleanup is followed by a forced kill of this server's tree.
        run_cleanup_with_fallback(
            lambda: _stop_owned_services(registry),
            timeout=_CLEANUP_TIMEOUT_SECONDS,
        )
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


class _ClientDisconnectFilter(logging.Filter):
    """Drop asyncio's warning when a client closed its socket mid-response."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.getMessage() != "socket.send() raised exception."


def quiet_client_disconnects(loop) -> None:
    """Stop Windows from printing a traceback when a browser drops a stream.

    Seeking, switching video or closing the page aborts an HTTP body in
    flight.  asyncio's Proactor loop then reports WinError 10054 as an error,
    and keeps logging "socket.send() raised exception." while a response is
    still written to the dead socket.  Both are a normal client disconnect and
    not a DowFlow failure.  Any other error keeps the default handler.
    """
    previous = loop.get_exception_handler()

    def handler(active_loop, context):
        error = context.get("exception")
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError)):
            return
        (previous or active_loop.default_exception_handler)(context)

    loop.set_exception_handler(handler)
    asyncio_logger = logging.getLogger("asyncio")
    if not any(
        isinstance(item, _ClientDisconnectFilter) for item in asyncio_logger.filters
    ):
        asyncio_logger.addFilter(_ClientDisconnectFilter())


def run(host: str | None = None, port: int | None = None) -> None:
    # Windows kills the engines with this server if it ever stops abruptly.
    contain_process_tree()
    _ensure_wsgi_bridge()
    # Close the lists of the previous run and start the dispatcher before any
    # page is served: a relaunch must open on a clean queue.
    _start_download_queue()
    # A frozen central server is the process that serves /video and reports
    # /api/dependencies/progress.  Start the verifier here, before the UI
    # opens: doing it only in the legacy Flask entry point left the video
    # edition without FFmpeg/Node/Chromium on a fresh install.
    if getattr(sys, "frozen", False):
        try:
            from bootstrap import start_dependency_setup

            start_dependency_setup()
        except Exception as exc:  # a failed setup is reported by the page
            LOGGER.warning("External dependency setup unavailable: %s", exc)
    # uvicorn itself imports a2wsgi for its WSGI middleware; load it only after
    # the bridge above is guaranteed to exist.
    import uvicorn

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
    # Closing the console window (start.bat) kills this process before the
    # parent watchdog can run; stop the detached engines from this handler.
    install_console_shutdown(
        lambda: _stop_owned_services(application.state.registry)
    )
    threading.Thread(
        target=_warm_film_engines, name="film-engine-warmup", daemon=True
    ).start()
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
    class LocalServer(uvicorn.Server):
        """uvicorn server with a console free of client-disconnect traces."""

        async def serve(self, sockets=None):
            quiet_client_disconnects(asyncio.get_running_loop())
            await super().serve(sockets=sockets)

    server = LocalServer(config)
    # The Electron-owned server is stopped through an authenticated request so
    # uvicorn can run its lifespan shutdown and the ServiceRegistry can stop
    # only the engines it started.
    configure_shutdown(application, server)
    server.run()


if __name__ == "__main__":
    run()
