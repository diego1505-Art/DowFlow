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
    # The page asks the film stack to start: keep the test off the network
    # (the stack downloads the Streaming Server when it is missing).
    monkeypatch.setattr(film_service, "ensure_stack", lambda: [])
    monkeypatch.setattr(film_service, "ensure_service", lambda name: None)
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
    # Starting the streaming server is not this test's subject: keep it off
    # the network (it downloads the Streaming Server when it is missing).
    monkeypatch.setattr(film_service, "ensure_service", lambda name: None)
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


def test_the_installed_edition_serves_keyless_in_process(
    tmp_path: Path, monkeypatch
) -> None:
    import asyncio
    import threading

    import keyless_core.http
    import keyless_core.meta
    import keyless_core.service

    class FakeServer:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.stop_event = threading.Event()
            self.closed = False

        def serve_forever(self) -> None:
            self.started.set()
            self.stop_event.wait(5.0)

        def shutdown(self) -> None:
            self.stop_event.set()

        def server_close(self) -> None:
            self.closed = True

    servers: list[FakeServer] = []

    def fake_make_server(core, settings):
        server = FakeServer()
        servers.append(server)
        return server

    class FakeCore:
        def __init__(self, settings, *, resolver=None) -> None:
            self.settings = settings
            self.resolver = resolver

        def warm_up(self) -> None:
            return None

    class FakeManager:
        def __init__(self) -> None:
            self.calls: list[tuple[str, list[str]]] = []

        def specs(self) -> dict:
            return {"keyless": object()}

        def status(self) -> dict:
            return {
                "services": {
                    "keyless": {
                        "label": "DowFlow Keyless",
                        "running": False,
                        "available": False,
                        "unavailable_reason": "dossier absent",
                    }
                }
            }

        def start(self, names):
            self.calls.append(("start", list(names)))
            return {"started": list(names), "errors": []}

        def stop(self, names):
            self.calls.append(("stop", list(names)))
            return {"stopped": list(names), "errors": []}

    monkeypatch.setattr(keyless_core.http, "make_server", fake_make_server)
    monkeypatch.setattr(keyless_core.service, "KeylessCore", FakeCore)
    monkeypatch.setattr(
        keyless_core.meta, "CinemetaResolver", lambda timeout=6.0: object()
    )
    monkeypatch.setattr(
        ServiceRegistry, "_keyless_in_process", staticmethod(lambda: True)
    )

    manager = FakeManager()
    registry = ServiceRegistry(root=tmp_path, manager=manager)
    monkeypatch.setattr(registry, "_film_status", lambda: {"services": {}})

    async def scenario():
        started = await registry.control("keyless", "start")
        snapshot = await registry.status()
        stopped = await registry.control("keyless", "stop")
        return started, snapshot, stopped

    started, snapshot, stopped = asyncio.run(scenario())

    assert started == {"started": ["keyless"], "in_process": True}
    assert manager.calls == []
    assert len(servers) == 1
    assert servers[0].started.wait(2.0)
    keyless = snapshot["services"]["keyless"]
    assert keyless["running"] is True
    assert keyless["in_process"] is True
    assert keyless["available"] is True
    assert keyless["unavailable_reason"] == ""
    assert stopped == {"stopped": ["keyless"], "in_process": True}
    assert servers[0].closed is True
    assert registry._keyless_process.running() is False


def test_the_installed_edition_keeps_engines_in_the_data_folder(
    tmp_path: Path, monkeypatch
) -> None:
    import config as config_module
    from dowflow_extension import service_manager
    from dowflow_local_server import services as local_services

    monkeypatch.setattr(config_module, "IS_FROZEN", True)
    monkeypatch.setattr(config_module, "BASE_DIR", tmp_path)

    manager = service_manager.ServiceManager(central_mode=True)
    assert manager.root == tmp_path.resolve()
    specs = manager.specs()
    assert specs["comet"].cwd == tmp_path.resolve() / "films" / "comet"
    # A frozen DowFlow.exe must never be used as a Python interpreter.
    python = service_manager._python_in(specs["comet"].cwd, manager.root)
    assert python != Path(service_manager.sys.executable)
    registry = local_services.ServiceRegistry(manager=manager)
    assert registry.root == tmp_path.resolve()


def test_engine_availability_explains_missing_checkouts(tmp_path: Path) -> None:
    manager = ServiceManager(root=tmp_path)
    services = manager.status(fresh=True)["services"]
    assert services["comet"]["available"] is False
    assert "dossier absent" in services["comet"]["unavailable_reason"]
    assert services["loostream"]["available"] is False


def test_engine_autostart_selects_enabled_and_configured_engines() -> None:
    from types import SimpleNamespace

    from dowflow_extension.engines.autostart import enabled_engine_names

    engines = {
        "comet": SimpleNamespace(configured=True),
        "wastream": SimpleNamespace(configured=False),
        "loostream": SimpleNamespace(configured=True),
        "keyless": SimpleNamespace(configured=True),
        "mediafusion": SimpleNamespace(configured=True),
    }
    registry = SimpleNamespace(get=lambda name: engines.get(name))
    configuration = SimpleNamespace(
        engines=SimpleNamespace(
            comet=SimpleNamespace(enabled=True),
            wastream=SimpleNamespace(enabled=True),
            loostream=SimpleNamespace(enabled=True),
            keyless=SimpleNamespace(enabled=True),
            mediafusion=SimpleNamespace(enabled=True),
        )
    )

    assert enabled_engine_names(registry, configuration) == [
        "comet",
        "loostream",
        "keyless",
    ]
    # Central mode starts Comet with the film stack and never MediaFusion.
    assert enabled_engine_names(
        registry, configuration, include_comet=False
    ) == ["loostream", "keyless"]


def test_addon_stream_request_starts_the_optional_sources(
    tmp_path: Path, monkeypatch
) -> None:
    """A Stremio client can use the addon without ever loading /stremio."""
    import time
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from dowflow_local_server.app import create_local_server

    monkeypatch.delenv("DOWFLOW_DESKTOP_TOKEN", raising=False)
    extension = Starlette(
        routes=[
            Route(
                "/stream/{path:path}",
                lambda request: JSONResponse({"streams": []}),
            )
        ]
    )
    engines = {"keyless": SimpleNamespace(configured=True)}
    extension.state.engines = SimpleNamespace(get=lambda name: engines.get(name))
    extension.state.extension_config = SimpleNamespace(
        engines=SimpleNamespace(keyless=SimpleNamespace(enabled=True))
    )

    class _Registry:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []
            self.manager = None

        async def control(self, name: str, action: str) -> dict:
            self.calls.append((name, action))
            return {"started": [name]}

        async def status(self) -> dict:
            return {"services": {}, "started": []}

        async def shutdown(self) -> None:
            return None

    registry = _Registry()

    def flask_app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"flask"]

    server = create_local_server(
        flask_app=flask_app,
        extension_app=extension,
        registry=registry,
        allowed_hosts={"testserver"},
    )
    with TestClient(server) as client:
        response = client.get("/addon/stream/movie/tt1254207.json")
        assert response.status_code == 200
        deadline = time.time() + 3.0
        while time.time() < deadline and ("keyless", "start") not in registry.calls:
            time.sleep(0.05)

    assert ("keyless", "start") in registry.calls


def test_opening_stremio_starts_the_optional_sources(
    tmp_path: Path, monkeypatch
) -> None:
    import time
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from dowflow_local_server.app import create_local_server

    monkeypatch.delenv("DOWFLOW_DESKTOP_TOKEN", raising=False)
    monkeypatch.setattr(film_service, "ensure_stack", lambda: [])
    monkeypatch.setattr(film_service, "stop_owned_services", lambda: None)
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html>stremio</html>", encoding="utf-8")
    extension = Starlette(
        routes=[Route("/", lambda request: PlainTextResponse("addon"))]
    )
    engines = {
        "wastream": SimpleNamespace(configured=False),
        "loostream": SimpleNamespace(configured=True),
        "keyless": SimpleNamespace(configured=True),
    }
    extension.state.engines = SimpleNamespace(get=lambda name: engines.get(name))
    extension.state.extension_config = SimpleNamespace(
        engines=SimpleNamespace(
            wastream=SimpleNamespace(enabled=True),
            loostream=SimpleNamespace(enabled=True),
            keyless=SimpleNamespace(enabled=True),
        )
    )

    class _Registry:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []
            self.manager = None

        async def control(self, name: str, action: str) -> dict:
            self.calls.append((name, action))
            return {"started": [name]}

        async def status(self) -> dict:
            return {"services": {}, "started": []}

        async def shutdown(self) -> None:
            return None

    registry = _Registry()

    def flask_app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"flask"]

    server = create_local_server(
        flask_app=flask_app,
        extension_app=extension,
        registry=registry,
        stremio_build_dir=build,
        allowed_hosts={"testserver"},
    )
    with TestClient(server) as client:
        assert client.get("/stremio/").status_code == 200
        deadline = time.time() + 3.0
        while time.time() < deadline:
            started = [name for name, _action in registry.calls if name != "streaming_server"]
            if len(started) >= 2:
                break
            time.sleep(0.05)

    assert ("keyless", "start") in registry.calls
    assert ("loostream", "start") in registry.calls
    assert ("wastream", "start") not in registry.calls
