"""Regression tests for the single central entry point (P2.2)."""

from __future__ import annotations

from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
from fastapi.testclient import TestClient

import film_service
import launcher
from dowflow_extension.app import create_app
from dowflow_extension.service_manager import ServiceManager
from dowflow_extension.settings import Settings
from dowflow_local_server.services import ServiceRegistry


def test_launcher_defaults_to_the_central_server(monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_LOCAL_SERVER", raising=False)
    assert launcher._local_server_enabled() is True
    monkeypatch.setenv("DOWFLOW_LOCAL_SERVER", "0")
    assert launcher._local_server_enabled() is False
    monkeypatch.setenv("DOWFLOW_LOCAL_SERVER", "1")
    assert launcher._local_server_enabled() is True


def test_film_player_uses_the_central_streaming_url(monkeypatch) -> None:
    monkeypatch.setenv("DOWFLOW_CENTRAL_MODE", "1")
    monkeypatch.setenv(
        "DOWFLOW_STREMIO_PUBLIC_URL", "http://127.0.0.1:8765/stremio"
    )
    # No trailing slash: the player appends "/<hash>/<fileIdx>" itself.
    assert (
        film_service._streaming_public_url()
        == "http://127.0.0.1:8765/streaming-server"
    )

    monkeypatch.setenv("DOWFLOW_CENTRAL_MODE", "0")
    assert film_service._streaming_public_url() == "http://127.0.0.1:11470/"


def test_film_page_renders_the_central_streaming_url(monkeypatch) -> None:
    from app import app as flask_app

    stack = {
        "ready": True,
        "url": "http://127.0.0.1:8765/stremio",
        "streaming_server_url": "http://127.0.0.1:8765/streaming-server",
        "central": True,
        "services": {},
    }
    monkeypatch.setattr(film_service, "status", lambda: stack)
    response = flask_app.test_client().get("/film")
    assert response.status_code == 200
    assert "http://127.0.0.1:8765/streaming-server" in response.text


def test_stremio_url_without_trailing_slash_reaches_the_player(
    tmp_path: Path, monkeypatch
) -> None:
    """The page strips the trailing slash; the mount must still be reached."""
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from dowflow_local_server.app import create_local_server

    monkeypatch.delenv("DOWFLOW_DESKTOP_TOKEN", raising=False)
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html>stremio</html>", encoding="utf-8")
    extension = Starlette(routes=[Route("/", lambda request: PlainTextResponse("addon"))])

    def flask_app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"flask"]

    server = create_local_server(
        flask_app=flask_app,
        extension_app=extension,
        stremio_build_dir=build,
        allowed_hosts={"testserver"},
    )
    client = TestClient(server, follow_redirects=False)

    bare = client.get("/stremio?streamingServerUrl=http%3A%2F%2Flocal")
    assert bare.status_code == 307
    assert bare.headers["location"] == (
        "/stremio/?streamingServerUrl=http%3A%2F%2Flocal"
    )
    player = client.get(bare.headers["location"])
    assert player.status_code == 200
    assert "stremio" in player.text


def test_the_server_warms_the_engine_stack_at_startup(monkeypatch) -> None:
    from dowflow_local_server.__main__ import _warm_film_engines

    calls: list[str] = []
    monkeypatch.setattr(
        film_service, "ensure_stack", lambda: calls.append("stack") or []
    )
    _warm_film_engines()
    assert calls == ["stack"]

    def broken() -> list[str]:
        raise RuntimeError("no checkout")

    monkeypatch.setattr(film_service, "ensure_stack", broken)
    _warm_film_engines()  # a missing checkout must never stop the server


def test_opening_stremio_starts_the_film_engines(tmp_path: Path, monkeypatch) -> None:
    """Without an engine the addon answers no streams and its group vanishes."""
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from dowflow_local_server.app import create_local_server

    monkeypatch.delenv("DOWFLOW_DESKTOP_TOKEN", raising=False)
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html>stremio</html>", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        film_service, "ensure_stack", lambda: calls.append("stack") or []
    )
    extension = Starlette(routes=[Route("/", lambda request: PlainTextResponse("addon"))])

    def flask_app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"flask"]

    server = create_local_server(
        flask_app=flask_app,
        extension_app=extension,
        stremio_build_dir=build,
        allowed_hosts={"testserver"},
    )
    client = TestClient(server)

    assert client.get("/stremio/").status_code == 200
    assert calls == ["stack"]


def test_addon_close_button_uses_central_stremio(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(
        "DOWFLOW_STREMIO_PUBLIC_URL", "http://127.0.0.1:8765/stremio"
    )
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        secret=b"test-secret",
        port=8765,
        base_path="/addon",
        comet_url="http://127.0.0.1:9",
        comet_timeout=0.2,
    )
    client = TestClient(create_app(settings))
    page = client.get("/configure")
    assert page.status_code == 200
    assert (
        "http://127.0.0.1:8765/stremio/?dowflowApi=http%3A%2F%2F127.0.0.1%3A8765"
        in page.text
    )
    assert (
        "streamingServerUrl=http%3A%2F%2F127.0.0.1%3A8765%2Fstreaming-server"
        in page.text
    )
    assert "&streamingServerUrl=" in page.text
    assert "&amp;streamingServerUrl" not in page.text
    assert "#/addons" in page.text
    assert "http://127.0.0.1:8080" not in page.text


def test_central_manager_does_not_own_the_standalone_addon_port(
    tmp_path: Path,
) -> None:
    central = ServiceManager(tmp_path, central_mode=True)
    assert "dowflow_extension" not in central.specs()

    standalone = ServiceManager(tmp_path)
    assert standalone.specs()["dowflow_extension"].port == 8090


def test_registry_stops_and_restarts_a_managed_engine() -> None:
    class Manager:
        def __init__(self) -> None:
            self.calls: list[tuple[str, list[str]]] = []

        def specs(self) -> dict:
            return {"wastream": object()}

        def start(self, names):
            self.calls.append(("start", list(names)))
            return {"started": list(names), "errors": []}

        def stop(self, names):
            self.calls.append(("stop", list(names)))
            return {"stopped": list(names), "errors": []}

    manager = Manager()
    registry = ServiceRegistry(manager=manager)

    import asyncio

    asyncio.run(registry.control("wastream", "start"))
    asyncio.run(registry.control("wastream", "stop"))
    asyncio.run(registry.control("wastream", "restart"))

    assert manager.calls == [
        ("start", ["wastream"]),
        ("stop", ["wastream"]),
        ("stop", ["wastream"]),
        ("start", ["wastream"]),
    ]
    assert "wastream" in registry.started


def test_registry_restarts_the_addon_in_process() -> None:
    class Manager:
        def specs(self) -> dict:
            return {"dowflow_extension": object(), "comet": object()}

        def start(self, names):
            raise AssertionError("the standalone addon must not be started")

        def stop(self, names):
            raise AssertionError("the standalone addon must not be stopped")

    registry = ServiceRegistry(manager=Manager())
    result = __import__("asyncio").run(
        registry.control("dowflow_extension", "start")
    )
    assert result["in_process"] is True
    assert result["started"] == ["dowflow_extension"]
