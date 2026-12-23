"""Configuration of the DowFlow local entry point.

Only the loopback address is ever published.  Engines keep their existing
processes and ports; the local server is the single HTTP surface in front of
them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _env_seconds(name: str, default: float, minimum: float) -> float:
    try:
        value = float(os.environ.get(name, "").strip() or default)
    except ValueError:
        value = default
    return max(minimum, value)


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        value = int(float(os.environ.get(name, "").strip() or default))
    except ValueError:
        value = default
    return max(minimum, value)


# Uvicorn stops accepting connections immediately, then gives active HTTP/HLS
# responses this long to finish.  The proxy closes its upstream readers at the
# same time; the timeout is the hard bound when a client keeps a socket open.
SHUTDOWN_TIMEOUT_SECONDS = _env_seconds(
    "DOWFLOW_SHUTDOWN_TIMEOUT", 8.0, 1.0
)
# How long the proxy lets a stream close naturally before its request task is
# cancelled.  This is deliberately shorter than the uvicorn deadline.
SHUTDOWN_GRACE_SECONDS = _env_seconds(
    "DOWFLOW_SHUTDOWN_GRACE", 2.0, 0.1
)

# The Stremio Streaming Server (11470) has no request timeout of its own: a
# request for a torrent with no peer can stay open indefinitely.  DowFlow's
# central server is therefore the only enforced bound.  It limits how long the
# upstream may stay silent before the first byte and between two chunks; the
# total duration of a stream is deliberately not limited, so a long film keeps
# playing.  The default must stay above the player's own 90 s HLS manifest
# timeout (see hlsConfig.manifestLoadingTimeOut in the fork), otherwise the
# proxy gives up on a cold torrent before the player does and the player shows
# MEDIA_ERR_SRC_NOT_SUPPORTED ("Video is not supported").  The legacy film
# proxy reads the same variable so both HTTP surfaces agree on one value.
PROXY_TIMEOUT_SECONDS = _env_seconds("DOWFLOW_PROXY_TIMEOUT", 120.0, 1.0)
PROXY_CONNECT_TIMEOUT_SECONDS = _env_seconds(
    "DOWFLOW_PROXY_CONNECT_TIMEOUT", 5.0, 0.5
)

# One shared connection pool lets a stuck upstream exhaust every connection.
# When the Streaming Server stops answering a cold torrent, every player retry
# holds a pooled connection for the full read timeout; once the pool is full,
# addons, Music and engines all fail with PoolTimeout (the "server error" in
# logs/dowflow.log).  The Streaming Server therefore gets its own pool, both
# pools are sized explicitly, and a request that waits for a free connection
# fails quickly instead of after the full read timeout.
PROXY_MAX_CONNECTIONS = _env_int("DOWFLOW_PROXY_MAX_CONNECTIONS", 64, 2)
PROXY_POOL_TIMEOUT_SECONDS = _env_seconds("DOWFLOW_PROXY_POOL_TIMEOUT", 15.0, 0.1)
STREAMING_PROXY_MAX_CONNECTIONS = _env_int(
    "DOWFLOW_STREAMING_PROXY_MAX_CONNECTIONS", 24, 2
)

ADDON_PREFIX = "/addon"
STREMIO_PREFIX = "/stremio"


def _stremio_build_dir() -> Path:
    """The Stremio bundle: the fork's build, or the copy bundled by PyInstaller.

    In a packaged build ``__file__`` lives in ``_internal/dowflow_local_server``
    and the spec stores the web app under ``_internal/stremio/build``, so the
    same relative lookup works for source and frozen runs.  An explicit
    ``DOWFLOW_STREMIO_BUILD_DIR`` keeps a custom checkout usable.
    """
    configured = os.environ.get("DOWFLOW_STREMIO_BUILD_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    candidates = (
        ROOT / "films" / "stremio-web" / "build",
        ROOT / "stremio" / "build",
    )
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return candidates[0]


STREMIO_BUILD_DIR = _stremio_build_dir()
STREAMING_SERVER_URL = "http://127.0.0.1:11470"


def public_url(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> str:
    return f"http://{host}:{port}"


@dataclass(frozen=True)
class EngineTarget:
    """One external engine reached through a stable public prefix."""

    name: str
    label: str
    upstream: str
    port: int
    prefix: str
    health_path: str = "/manifest.json"
    optional: bool = True
    auto_start: bool = True


# The order is the order shown by the central API and by the status page.
ENGINES: dict[str, EngineTarget] = {
    "comet": EngineTarget(
        name="comet",
        label="Comet",
        upstream="http://127.0.0.1:8000",
        port=8000,
        prefix="/engines/comet",
        health_path="/manifest.json",
        optional=False,
    ),
    "wastream": EngineTarget(
        name="wastream",
        label="WAStream",
        upstream="http://127.0.0.1:7000",
        port=7000,
        prefix="/engines/wastream",
        health_path="/health",
    ),
    "loostream": EngineTarget(
        name="loostream",
        label="LooStream",
        upstream="http://127.0.0.1:7002",
        port=7002,
        prefix="/engines/loostream",
        health_path="/manifest.json",
    ),
    "keyless": EngineTarget(
        name="keyless",
        label="DowFlow Keyless",
        upstream="http://127.0.0.1:7010",
        port=7010,
        prefix="/engines/keyless",
        health_path="/health",
    ),
    # MediaFusion owns a Docker Compose stack (API + worker + PostgreSQL +
    # Redis).  It is never started implicitly by a proxy request.
    "mediafusion": EngineTarget(
        name="mediafusion",
        label="MediaFusion",
        upstream="http://127.0.0.1:8010",
        port=8010,
        prefix="/engines/mediafusion",
        health_path="/health",
        auto_start=False,
    ),
}

STREAMING_TARGET = EngineTarget(
    name="streaming_server",
    label="Stremio Streaming Server",
    upstream=STREAMING_SERVER_URL,
    port=11470,
    prefix="/engines/streaming",
    health_path="/settings",
    optional=False,
)

# Stremio Web resolves its player calls against its own origin.  These root
# paths therefore belong to the Streaming Server even when the web app is
# served below /stremio.
STREAMING_ROOT_PATHS = (
    "/streaming-server",
    "/hlsv2",
    "/subtitles.vtt",
    "/embedded-ass",
    "/stats.json",
    # The player asks for the torrent hash and the embedded subtitle
    # signature on the origin root too: without these the calls fell through
    # to the web app and 404ed.
    "/opensubHash",
    "/subtitleSignature",
    # The app asks for these four on its own origin: Casting, the network
    # panel and the device info 404ed on the central port instead of reaching
    # the Streaming Server that answers them.
    "/settings",
    "/casting",
    "/network-info",
    "/device-info",
)

# Stremio protocol and extension pages that keep their historical root paths.
# They are rewritten to /addon/... before the router runs.
ADDON_ROOT_ALIASES: tuple[str, ...] = (
    "/manifest.json",
    "/catalog/",
    "/meta/",
    "/stream/",
    "/local/",
    "/proxy/http/",
    "/proxy/segment/",
    "/proxy/hls/",
    "/delivery/status",
    "/health",
    "/icon.png",
    "/favicon.ico",
    "/configure",
    "/sources",
    "/dowflow/",
    "/unified/",
    "/reliability/",
    "/system/",
    "/api/config",
    "/api/sources",
    "/api/collections",
    "/api/engines",
    "/api/indexers",
    "/api/player",
    "/api/addon",
)
