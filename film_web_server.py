"""Serve the prebuilt Stremio app, so the Movies / Series page opens at once.

The webpack dev server recompiles the whole app on every launch (30-40 s). The
production bundle is built once and served here instead, in about a second. The
two routes the dev server provided are kept, because the app resolves every
Streaming Server endpoint against its own origin:

    /streaming-server/...              -> 127.0.0.1:11470/...
    /hlsv2/..., /<infoHash>/<fileIdx>  -> 127.0.0.1:11470/...

Usage::

    python film_web_server.py --root films/stremio-web/build --port 8080

``film_service`` starts it when the bundle exists and is up to date; otherwise
the webpack dev server stays the fallback.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import film_ui

PROXY_PREFIX = "/streaming-server"
# The paths the app resolves against its own origin; the first segment of a
# torrent route is the info hash, which is what the dev server proxied too.
PROXY_PATHS = re.compile(
    r"^/(hlsv2|proxy|subtitles\.vtt|embedded-ass|stats\.json)(/|\?|$)|^/[a-f0-9]{40}(/|$)",
    re.IGNORECASE,
)
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade"}

# The bundle registers a Workbox worker that precaches the whole application,
# and that copy never follows a rebuild: the window keeps running the previous
# build until the worker is replaced, so a fix rebuilt on disk stayed invisible.
# The app no longer registers one; this stub cleans the machines that already
# have it - the next navigation updates to it, which drops every cache and
# unregisters, and the page then reads the files that are on disk.
SERVICE_WORKER_STUB = b"""// DowFlow: the application is served from a local bundle, no offline copy.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        for (const name of await caches.keys()) {
            await caches.delete(name);
        }
        await self.registration.unregister();
    })());
});
"""


class Handler(SimpleHTTPRequestHandler):
    server_version = "DowFlowFilmWeb"
    root = Path(".")
    upstream = "http://127.0.0.1:11470"
    upstream_timeout = 300.0
    themes_dir: Path | None = None
    theme_file: Path | None = None
    _cache_control: str | None = None
    _etag: str | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(self.root), **kwargs)

    # ── routing ─────────────────────────────────────────────────────────────

    def _static_file(self, path: str) -> bool:
        try:
            return os.path.isfile(self.translate_path(path))
        except (OSError, ValueError):
            return False

    def _is_proxy(self, path: str) -> bool:
        if path.startswith(PROXY_PREFIX):
            return True
        # The bundle lives under a 40 hex folder too, so an existing file always
        # wins over the torrent route.
        if self._static_file(path):
            return False
        return bool(PROXY_PATHS.match(path))

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def _service_worker(self, method: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(SERVICE_WORKER_STUB)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(SERVICE_WORKER_STUB)

    def _theme(self) -> str:
        return film_ui.read_theme(self.theme_file) if self.theme_file else film_ui.DEFAULT_THEME

    def _theme_css(self) -> bytes | None:
        if self.themes_dir is None:
            return None
        path = film_ui.theme_css_path(self._theme(), self.themes_dir)
        if path is None:
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def _serve_theme(self, method: str) -> None:
        stylesheet = self._theme_css()
        if stylesheet is None:
            self.send_error(404, "No DowFlow theme selected")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/css; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(stylesheet)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(stylesheet)

    def _serve_index(self, method: str) -> None:
        index = self.root / "index.html"
        try:
            html = index.read_text(encoding="utf-8")
        except OSError:
            self.send_error(404, "index.html not found")
            return
        html = film_ui.inject_theme(html, self._theme())
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def _handle(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/service-worker.js":
            self._service_worker(method)
            return
        if path == "/dowflow-theme.css":
            self._serve_theme(method)
            return
        if self._is_proxy(path):
            self._proxy(method)
            return

        # The bundle folder keeps the same name across builds, so nothing here
        # may be cached as immutable: a stale main.js would survive a rebuild.
        self._cache_control = "no-cache"
        self._etag = self._file_tag(self.translate_path(path))
        if self._etag is not None and self.headers.get("If-None-Match") == self._etag:
            self.send_response(304)
            self.end_headers()
            return
        if path in {"/", "/index.html"} or (
            not self._static_file(path) and "." not in path.rsplit("/", 1)[-1]
        ):
            # The application entry point is generated so the selected theme is
            # injected.  Hash routes use the same document.
            self._serve_index(method)
            return
        if method == "HEAD":
            stream = self.send_head()
            if stream is not None:
                stream.close()
        else:
            super().do_GET()

    def copyfile(self, source, outputfile) -> None:
        # A player that stops reading leaves the socket half closed; that is
        # normal, not a server error.
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ── streaming server proxy ──────────────────────────────────────────────

    def _proxy(self, method: str) -> None:
        target = self.path
        if target.startswith(PROXY_PREFIX):
            target = target[len(PROXY_PREFIX):] or "/"
        url = self.upstream.rstrip("/") + target
        headers = {}
        for name in ("Range", "Accept", "Content-Type", "If-Range"):
            value = self.headers.get(name)
            if value:
                headers[name] = value
        request = urllib.request.Request(url, headers=headers, method=method)
        try:
            # The HLS master playlist is answered only after the streaming
            # server has probed the file (ffprobe over the torrent, up to two
            # minutes on a cold source); keep the wait bounded, but report a
            # timeout as 504 rather than pretending the gateway is down.
            response = urllib.request.urlopen(request, timeout=self.upstream_timeout)
        except urllib.error.HTTPError as error:
            self.send_response(error.code)
            for name, value in error.headers.items():
                if name.lower() in HOP_HEADERS:
                    continue
                self.send_header(name, value)
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(error.read())
            return
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            reason = getattr(error, "reason", None)
            timed_out = isinstance(error, (TimeoutError, socket.timeout)) or isinstance(
                reason, (TimeoutError, socket.timeout)
            )
            if timed_out:
                self._proxy_error(
                    504,
                    "timeout",
                    f"délai dépassé après {self.upstream_timeout:g}s",
                )
            else:
                self._proxy_error(502, "upstream", str(error))
            return

        self.send_response(response.status)
        for name, value in response.headers.items():
            if name.lower() in HOP_HEADERS:
                continue
            self.send_header(name, value)
        self.end_headers()
        if method == "HEAD":
            return
        try:
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (TimeoutError, OSError) as error:
            # Headers are already sent, so the status cannot be changed here;
            # close the upstream and let the player's bounded retry policy act.
            sys.stderr.write(f"[film-web] upstream body failed: {error}\n")
        finally:
            # The player aborts segments and playlists when it seeks; closing
            # the upstream response releases the socket at once instead of
            # leaving it open until the garbage collector runs.
            response.close()

    def _proxy_error(self, status: int, reason: str, detail: str) -> None:
        body = json.dumps(
            {
                "error": "moteur local indisponible",
                "service": "streaming_server",
                "reason": reason,
                "detail": detail,
            }
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ── headers and logs ────────────────────────────────────────────────────

    @staticmethod
    def _file_tag(path: str) -> str | None:
        try:
            info = os.stat(path)
        except OSError:
            return None
        if not os.path.isfile(path):
            return None
        return f'"{info.st_mtime_ns:x}-{info.st_size:x}"'

    def end_headers(self) -> None:
        if self._cache_control is not None:
            self.send_header("Cache-Control", self._cache_control)
            self._cache_control = None
        if self._etag is not None:
            self.send_header("ETag", self._etag)
            self._etag = None
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:
        # DowFlow captures this stream: one line per request is enough, and the
        # player polls often enough that silence would hide a real failure.
        if args and str(args[0]).startswith(("4", "5")):
            sys.stderr.write("[film-web] %s\n" % (fmt % args))


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve the prebuilt Stremio app.")
    parser.add_argument("--root", required=True, help="folder of the built bundle")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--upstream", default="http://127.0.0.1:11470")
    parser.add_argument(
        "--theme-file",
        default="",
        help="JSON file holding the selected DowFlow theme",
    )
    parser.add_argument(
        "--themes-dir",
        default="",
        help="folder containing DowFlow's built-in theme CSS files",
    )
    arguments = parser.parse_args()

    root = Path(arguments.root)
    if not (root / "index.html").is_file():
        sys.stderr.write(f"[film-web] no bundle in {root}\n")
        return 1

    Handler.root = root
    Handler.upstream = arguments.upstream
    Handler.theme_file = Path(arguments.theme_file) if arguments.theme_file else None
    Handler.themes_dir = Path(arguments.themes_dir) if arguments.themes_dir else None
    server = ThreadingHTTPServer(("127.0.0.1", arguments.port), Handler)
    server.daemon_threads = True
    print(f"[film-web] serving {root} on http://127.0.0.1:{arguments.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
