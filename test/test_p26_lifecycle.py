"""P2.6: deterministic build id and bounded stream shutdown."""

from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import _bootstrap  # noqa: F401
import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

import config
import launcher
from dowflow_local_server.__main__ import configure_shutdown
from dowflow_local_server.app import create_local_server
from dowflow_local_server.proxy import ProxyClient


def _seed_build_tree(root: Path) -> None:
    (root / "dowflow_local_server").mkdir(parents=True)
    (root / "dowflow_extension").mkdir()
    (root / "templates").mkdir()
    (root / "static").mkdir()
    (root / "app.py").write_text("app = 1\n", encoding="utf-8")
    (root / "config.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "film_web_server.py").write_text("server = 1\n", encoding="utf-8")
    (root / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (root / "dowflow_local_server" / "proxy.py").write_text(
        "TIMEOUT = 1\n", encoding="utf-8"
    )
    (root / "dowflow_extension" / "app.py").write_text(
        "MANIFEST = 1\n", encoding="utf-8"
    )
    (root / "templates" / "index.html").write_text("<html></html>", encoding="utf-8")
    (root / "static" / "app.css").write_text("body {}\n", encoding="utf-8")


@pytest.fixture()
def build_tree(tmp_path, monkeypatch):
    root = tmp_path / "project"
    _seed_build_tree(root)
    monkeypatch.setattr(config, "SOURCE_DIR", root)
    monkeypatch.setattr(config, "IS_FROZEN", False)
    return root


def test_build_id_is_stable_and_content_based(build_tree: Path) -> None:
    first = config.get_runtime_build_id()
    assert first == config.get_runtime_build_id()
    assert len(first) == 16

    (build_tree / "dowflow_local_server" / "proxy.py").write_text(
        "TIMEOUT = 2\n", encoding="utf-8"
    )
    assert config.get_runtime_build_id() != first


def test_build_id_ignores_caches_data_and_user_configuration(build_tree: Path) -> None:
    first = config.get_runtime_build_id()
    (build_tree / "dowflow_local_server" / "__pycache__").mkdir()
    (build_tree / "dowflow_local_server" / "__pycache__" / "proxy.pyc").write_bytes(
        b"cache"
    )
    (build_tree / "logs").mkdir()
    (build_tree / "logs" / "dowflow.log").write_text("log\n", encoding="utf-8")
    for name in (
        "config.json",
        "dowflow.db",
        "film-library.json",
        ".env",
        "youtube.com_cookies.txt",
    ):
        (build_tree / name).write_text("secret or user data\n", encoding="utf-8")
    assert config.get_runtime_build_id() == first


def test_build_id_is_independent_of_file_creation_order(tmp_path, monkeypatch) -> None:
    left = tmp_path / "left"
    right = tmp_path / "right"
    _seed_build_tree(left)
    _seed_build_tree(right)
    # Rewrite one file in the opposite order; the content is identical.
    (right / "dowflow_local_server" / "proxy.py").write_text(
        "TIMEOUT = 1\n", encoding="utf-8"
    )
    monkeypatch.setattr(config, "IS_FROZEN", False)
    monkeypatch.setattr(config, "SOURCE_DIR", left)
    left_id = config.get_runtime_build_id()
    monkeypatch.setattr(config, "SOURCE_DIR", right)
    assert config.get_runtime_build_id() == left_id


class _FakeRegistry:
    def __init__(self) -> None:
        self.shutdown_called = threading.Event()

    async def status(self) -> dict:
        return {"services": {"local_server": {"running": True}}}

    async def control(self, name: str, action: str) -> dict:
        return {"ok": True, "service": name, "action": action}

    async def ensure_for_request(self, name: str, path: str = "") -> None:
        return None

    def touch(self, name: str) -> None:
        return None

    async def prune_idle(self, idle_minutes: float = 30.0) -> dict:
        return {"stopped": []}

    async def resources(self) -> dict:
        return {"available": False}

    async def shutdown(self) -> None:
        self.shutdown_called.set()


class _StreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    stopped = threading.Event()

    def log_message(self, *args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        if not self.path.startswith("/hlsv2/live.ts"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Content-Length", str(50 * 1024 * 1024))
        self.end_headers()
        try:
            while True:
                self.wfile.write(b"x" * 32768)
                self.wfile.flush()
                time.sleep(0.02)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            self.stopped.set()


class _SlowHandler(BaseHTTPRequestHandler):
    started = threading.Event()

    def log_message(self, *args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        if not self.path.startswith("/slow"):
            self.send_error(404)
            return
        self.started.set()
        time.sleep(5.0)
        try:
            body = b"late"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass


def _wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_test_server(tmp_path, upstream, *, timeout: float = 2.0):
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html></html>", encoding="utf-8")
    registry = _FakeRegistry()
    proxy = ProxyClient(timeout=timeout)
    app = create_local_server(
        registry=registry,
        proxy=proxy,
        flask_app=lambda environ, start_response: (
            start_response("200 OK", [("Content-Type", "text/plain")]),
            [b"ok"],
        ),
        extension_app=Starlette(),
        stremio_build_dir=build,
        streaming_upstream=f"http://127.0.0.1:{upstream.server_port}",
        engines={},
        allowed_hosts={"127.0.0.1"},
    )
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=4,
        )
    )
    configure_shutdown(app, server)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    assert _wait_until(lambda: server.started, 10.0)
    return registry, thread, f"http://127.0.0.1:{port}"


def test_shutdown_closes_an_active_hls_stream_within_the_deadline(tmp_path) -> None:
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _StreamHandler)
    upstream.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()

    registry, server_thread, base = _start_test_server(tmp_path, upstream)
    try:
        with httpx.Client(timeout=5.0) as client:
            with client.stream("GET", base + "/hlsv2/live.ts") as stream:
                assert stream.status_code == 200
                first_chunk = next(stream.iter_raw())
                assert first_chunk
                started = time.monotonic()
                with httpx.Client(timeout=5.0) as control:
                    response = control.post(base + "/api/server/shutdown")
                    assert response.status_code == 200
                assert server_thread.join(timeout=8.0) is None
                assert not server_thread.is_alive()
                assert time.monotonic() - started < 8.0
    finally:
        upstream.shutdown()
        upstream.server_close()

    assert registry.shutdown_called.wait(2.0)
    assert _StreamHandler.stopped.wait(5.0)
    with socket.socket() as probe:
        probe.settimeout(0.3)
        assert probe.connect_ex(("127.0.0.1", int(base.rsplit(":", 1)[1]))) != 0


def test_shutdown_without_active_requests(tmp_path) -> None:
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    upstream.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    registry, server_thread, base = _start_test_server(tmp_path, upstream)
    try:
        started = time.monotonic()
        with httpx.Client(timeout=5.0) as client:
            response = client.post(base + "/api/server/shutdown")
            assert response.status_code == 200
        assert server_thread.join(timeout=5.0) is None
        assert not server_thread.is_alive()
        assert time.monotonic() - started < 5.0
        assert registry.shutdown_called.wait(2.0)
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_shutdown_cancels_a_proxy_request_waiting_for_upstream(tmp_path) -> None:
    _SlowHandler.started.clear()
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    upstream.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    registry, server_thread, base = _start_test_server(tmp_path, upstream, timeout=30.0)
    result: dict[str, object] = {}

    def request() -> None:
        try:
            with httpx.Client(timeout=10.0) as client:
                result["status"] = client.get(base + "/streaming-server/slow").status_code
        except Exception as exc:  # the shutdown closes the client request
            result["error"] = type(exc).__name__

    try:
        thread = threading.Thread(target=request, daemon=True)
        thread.start()
        assert _SlowHandler.started.wait(5.0)
        started = time.monotonic()
        with httpx.Client(timeout=5.0) as client:
            response = client.post(base + "/api/server/shutdown")
            assert response.status_code == 200
        assert server_thread.join(timeout=8.0) is None
        assert not server_thread.is_alive()
        assert time.monotonic() - started < 8.0
        thread.join(timeout=2.0)
        assert result  # the request ended instead of keeping the server alive
        assert registry.shutdown_called.wait(2.0)
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_foreign_service_on_the_port_is_not_killed(tmp_path, monkeypatch) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            body = b'{"service":"Other","ready":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    foreign = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    foreign.daemon_threads = True
    thread = threading.Thread(target=foreign.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("DOWFLOW_HOST", "127.0.0.1")
        monkeypatch.setenv("DOWFLOW_LOCAL_SERVER", "1")
        monkeypatch.setenv("DOWFLOW_LOCAL_SERVER_PORT", str(foreign.server_port))
        monkeypatch.setattr(launcher, "contain_process_tree", lambda: False)
        code = launcher._run_console_session(Path.cwd(), False)
        assert code == 1
        with httpx.Client(timeout=2.0) as client:
            assert client.get(
                f"http://127.0.0.1:{foreign.server_port}/"
            ).status_code == 200
    finally:
        foreign.shutdown()
        foreign.server_close()