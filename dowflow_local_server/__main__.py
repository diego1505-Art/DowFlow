"""Run ``python -m dowflow_local_server`` on 127.0.0.1:8765."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time

import uvicorn

from .config import DEFAULT_HOST, DEFAULT_PORT, public_url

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
    )
    server = uvicorn.Server(config)
    # The Electron-owned server is stopped through an authenticated request so
    # uvicorn can run its lifespan shutdown and the ServiceRegistry can stop
    # only the engines it started.
    application.state.request_shutdown = lambda: setattr(server, "should_exit", True)
    server.run()


if __name__ == "__main__":
    run()
