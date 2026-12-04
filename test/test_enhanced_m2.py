"""Tests for the safe parts of Stremio Enhanced reused by DowFlow."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import film_web_server
from dowflow_extension import external_players
from dowflow_extension.app import create_app
from dowflow_extension.settings import Settings


def test_film_web_server_proxy_distinguishes_timeouts_from_upstream_failures() -> None:
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/slow"):
                time.sleep(0.6)
                body = b"slow"
            elif self.path.startswith("/fail"):
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":"upstream failed"}')
                return
            elif self.path.startswith("/drop"):
                self.close_connection = True
                self.connection.close()
                return
            else:
                body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)

    class ProxyHandler(film_web_server.Handler):
        upstream_timeout = 0.2
        root = Path(".")

    ProxyHandler.upstream = f"http://127.0.0.1:{upstream.server_port}"
    server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    for item in (upstream, server):
        threading.Thread(target=item.serve_forever, daemon=True).start()

    def fetch(path: str) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}{path}", timeout=3
            ) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    try:
        status, body = fetch("/streaming-server/slow")
        assert status == 504
        assert json.loads(body)["reason"] == "timeout"

        status, body = fetch("/streaming-server/fail")
        assert status == 500
        assert json.loads(body) == {"error": "upstream failed"}

        status, body = fetch("/streaming-server/drop")
        assert status == 502
        assert json.loads(body)["reason"] == "upstream"
    finally:
        server.shutdown()
        upstream.shutdown()
        server.server_close()
        upstream.server_close()


def test_external_player_url_validation() -> None:
    assert external_players.validate_stream_url("https://cdn.example/movie.m3u8") == (
        "https://cdn.example/movie.m3u8"
    )
    for bad in (
        "ftp://cdn.example/movie",
        "javascript:alert(1)",
        "https://user:pass@cdn.example/movie",
        "https://cdn.example/\nnext",
        "",
    ):
        with pytest.raises(external_players.ExternalPlayerError):
            external_players.validate_stream_url(bad)


def test_external_player_launch_has_no_shell_and_only_the_url(monkeypatch) -> None:
    calls = []

    class FakeProcess:
        pass

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return FakeProcess()

    monkeypatch.setattr(external_players, "find_player", lambda _name: r"C:\VLC\vlc.exe")
    monkeypatch.setattr(external_players.subprocess, "Popen", fake_popen)

    result = external_players.launch_external_player(
        "vlc", "https://cdn.example/movie.mkv"
    )
    assert result == {"success": True, "player": "vlc"}
    args, kwargs = calls[0]
    assert args == [r"C:\VLC\vlc.exe", "https://cdn.example/movie.mkv"]
    assert "shell" not in kwargs
    assert kwargs["stdin"] is external_players.subprocess.DEVNULL


def test_player_api_requires_loopback_origin_and_validates_url() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(
            db_path=Path(tmp) / "dowflow.db",
            secret=b"test-secret",
            config_path=Path(tmp) / "config.json",
            sources_db_path=Path(tmp) / "sources.db",
            profile_path=Path(tmp) / "profile.json",
        )
        client = TestClient(create_app(settings))
        assert client.get("/api/player/status").status_code == 200
        assert (
            client.get(
                "/api/player/status",
                headers={"Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        response = client.post(
            "/api/player/launch",
            headers={"Origin": "http://127.0.0.1:8090"},
            json={"player": "vlc", "url": "ftp://evil.example/movie"},
        )
        assert response.status_code == 400
