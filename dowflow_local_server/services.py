"""Central lifecycle for the engines behind DowFlow.

``ServiceManager`` already owns Comet, WAStream, LooStream, Keyless and
MediaFusion.  ``film_service`` owns the Stremio Streaming Server and the
optional web server.  This registry joins the two without copying their
process handling, tracks on-demand starts and never stops a process it did not
start.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from dowflow_extension.service_manager import ServiceManager

from .config import ENGINES, ROOT, STREAMING_TARGET

LOGGER = logging.getLogger("dowflow.local-server.services")

OPTIONAL_ENGINES = ("wastream", "loostream", "keyless", "mediafusion")
STREMIO_GROUP = "stremio_stack"


def _data_root() -> Path:
    """Writable DowFlow folder: the shared data root in an installed build."""
    try:
        import config

        if getattr(config, "IS_FROZEN", False):
            return Path(config.BASE_DIR)
    except Exception:
        pass
    return ROOT


class ServiceError(RuntimeError):
    pass


class _InProcessKeyless:
    """DowFlow Keyless served from the central server's own process.

    An installed edition has no Python interpreter on disk to run
    ``python -m keyless_core`` as a child process.  The module is bundled in
    the executable, so the same HTTP server runs in a daemon thread on
    loopback, with the same ``/health`` and ``/stream`` routes on port 7010.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server = None
        self._thread: threading.Thread | None = None

    def running(self) -> bool:
        with self._lock:
            return bool(
                self._server is not None
                and self._thread is not None
                and self._thread.is_alive()
            )

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return {"started": ["keyless"], "in_process": True}
            from keyless_core.config import Settings
            from keyless_core.http import make_server
            from keyless_core.meta import CinemetaResolver
            from keyless_core.service import KeylessCore

            settings = Settings.from_env()
            core = KeylessCore(
                settings,
                resolver=CinemetaResolver(timeout=min(settings.timeout, 6.0)),
            )
            server = make_server(core, settings)
            thread = threading.Thread(
                target=server.serve_forever,
                name="dowflow-keyless",
                daemon=True,
            )
            thread.start()
            self._server, self._thread = server, thread
        try:
            core.warm_up()
        except Exception:
            pass
        return {"started": ["keyless"], "in_process": True}

    def stop(self) -> dict[str, Any]:
        with self._lock:
            server, thread = self._server, self._thread
            self._server, self._thread = None, None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        return {"stopped": ["keyless"], "in_process": True}


class ServiceRegistry:
    def __init__(self, root: Path | None = None, manager: ServiceManager | None = None) -> None:
        self.root = (root or _data_root()).resolve()
        self.manager = manager or ServiceManager(self.root, central_mode=True)
        self.last_used: dict[str, float] = {}
        self.started: set[str] = set()
        self._keyless_process = _InProcessKeyless()
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @staticmethod
    def _keyless_in_process() -> bool:
        """Keyless needs a process interpreter only in a source checkout."""
        if getattr(sys, "frozen", False):
            return True
        try:
            import config

            return bool(getattr(config, "IS_FROZEN", False))
        except Exception:
            return False

    # ── status ───────────────────────────────────────────────────────────

    def _film(self):
        import film_service

        return film_service

    async def status(self) -> dict[str, Any]:
        manager_status, film_status = await asyncio.gather(
            asyncio.to_thread(self.manager.status),
            asyncio.to_thread(self._film_status),
        )
        services: dict[str, Any] = {}
        for name, item in (manager_status.get("services") or {}).items():
            target = ENGINES.get(name)
            services[name] = {
                **item,
                "group": "engine",
                "public_path": target.prefix if target else "",
                "last_used": self.last_used.get(name),
                "started_by_server": name in self.started,
            }
            if name == "keyless" and self._keyless_in_process():
                running = self._keyless_process.running()
                services[name].update(
                    {
                        "running": bool(services[name].get("running") or running),
                        "available": True,
                        "unavailable_reason": "",
                        "owned": running,
                        "in_process": True,
                        "started_by_server": name in self.started,
                    }
                )
        for name, item in (film_status.get("services") or {}).items():
            # Comet is an engine managed by ServiceManager: its entry already
            # carries the pid, ownership and metrics.  The Stremio view only
            # adds a health probe, so keep the richer engine record.
            if name in ENGINES and name in services:
                services[name]["running"] = bool(
                    services[name].get("running") or item.get("running")
                )
                continue
            public_path = {
                "streaming_server": STREAMING_TARGET.prefix,
                "dowflow_extension": "/addon",
                "stremio_web": "/stremio",
            }.get(name, "")
            in_process = name in {"dowflow_extension", "stremio_web"}
            services[name] = {
                **item,
                "running": bool(item.get("running") or in_process),
                "group": "stremio",
                "public_path": public_path,
                "in_process": in_process,
                "last_used": self.last_used.get(name),
                "started_by_server": name in self.started,
            }
        services["local_server"] = {
            "label": "DowFlow Local Server",
            "running": True,
            "group": "core",
            "public_path": "/",
            "started_by_server": True,
        }
        return {
            "services": services,
            "manager": manager_status,
            "stremio": film_status,
            "started": sorted(self.started),
        }

    def _film_status(self) -> dict[str, Any]:
        try:
            return self._film().status()
        except Exception as exc:
            LOGGER.warning("Stremio status failed: %s", exc)
            return {"ready": False, "url": "", "services": {}}

    # ── lifecycle ────────────────────────────────────────────────────────

    def _engine_names(self) -> set[str]:
        return set(self.manager.specs())

    def _stremio_names(self) -> set[str]:
        return {"streaming_server", "stremio_web", "dowflow_extension"}

    async def control(self, name: str, action: str) -> dict[str, Any]:
        if action not in {"start", "stop", "restart"}:
            raise ServiceError(f"action inconnue: {action}")
        if name == STREMIO_GROUP:
            return await self._control_group(action)
        if name in ENGINES:
            return await self._control_engine(name, action)
        # The addon and Stremio Web are in-process in central mode.  Check them
        # before the manager so a control call can never spawn the old 8090
        # process beside the mounted /addon.
        if name in self._stremio_names():
            return await self._control_film(name, action)
        if name in self._engine_names():
            return await self._control_engine(name, action)
        raise ServiceError(f"service inconnu: {name}")

    async def _control_group(self, action: str) -> dict[str, Any]:
        if action in {"start", "restart"}:
            if action == "restart":
                stopped = await self._control_group("stop")
            else:
                stopped = {"stopped": []}
            result: dict[str, Any] = {"started": [], "errors": []}
            for name in ("streaming_server", "comet"):
                try:
                    await self.control(name, "start")
                    result["started"].append(name)
                except Exception as exc:
                    result["errors"].append(f"{name}: {exc}")
            if action == "restart":
                result["stopped"] = stopped.get("stopped", [])
            return result
        stopped: list[str] = []
        try:
            if await asyncio.to_thread(self._film().stop_service, "streaming_server"):
                stopped.append("streaming_server")
        except Exception as exc:
            LOGGER.warning("Streaming Server stop failed: %s", exc)
        try:
            if await asyncio.to_thread(self._film().stop_service, "comet"):
                stopped.append("comet")
        except Exception as exc:
            LOGGER.warning("Legacy Comet stop failed: %s", exc)
        try:
            result = await self.control("comet", "stop")
            stopped.extend(result.get("stopped") or [])
        except Exception as exc:
            LOGGER.warning("Comet stop failed: %s", exc)
        self.started.discard("streaming_server")
        self.started.discard("comet")
        return {"stopped": list(dict.fromkeys(stopped))}

    async def _control_engine(self, name: str, action: str) -> dict[str, Any]:
        if name == "keyless" and self._keyless_in_process():
            async with self._locks[name]:
                if action == "start":
                    result = await asyncio.to_thread(self._keyless_process.start)
                    self.started.add(name)
                    self.last_used[name] = time.time()
                    return result
                if action == "stop":
                    result = await asyncio.to_thread(self._keyless_process.stop)
                    self.started.discard(name)
                    return result
                await asyncio.to_thread(self._keyless_process.stop)
                result = await asyncio.to_thread(self._keyless_process.start)
                self.started.add(name)
                self.last_used[name] = time.time()
                return result
        async with self._locks[name]:
            if action == "start":
                result = await asyncio.to_thread(self.manager.start, [name])
                errors = list(result.get("errors") or [])
                if errors:
                    raise ServiceError("; ".join(errors))
                self.started.add(name)
                self.last_used[name] = time.time()
                return result
            if action == "stop":
                result = await asyncio.to_thread(self.manager.stop, [name])
                if name == "comet":
                    try:
                        await asyncio.to_thread(self._film().stop_service, "comet")
                    except Exception:
                        pass
                self.started.discard(name)
                return result
            stopped = await asyncio.to_thread(self.manager.stop, [name])
            started = await asyncio.to_thread(self.manager.start, [name])
            errors = list(stopped.get("errors") or []) + list(started.get("errors") or [])
            if errors:
                raise ServiceError("; ".join(errors))
            self.started.add(name)
            self.last_used[name] = time.time()
            return {"stopped": stopped, "started": started}

    async def _control_film(self, name: str, action: str) -> dict[str, Any]:
        async with self._locks[name]:
            film = self._film()
            if action == "stop":
                stopped = await asyncio.to_thread(film.stop_service, name)
                self.started.discard(name)
                return {"stopped": [name] if stopped else [], "service": name}
            if action == "restart":
                await asyncio.to_thread(film.stop_service, name)
            if name in {"stremio_web", "dowflow_extension"}:
                # Both are served in-process by the central server; starting a
                # second copy would duplicate the UI and the addon.
                self.started.add(name)
                return {
                    "started": [name],
                    "service": name,
                    "in_process": True,
                }
            error = await asyncio.to_thread(film.ensure_service, name)
            if error:
                raise ServiceError(str(error))
            self.started.add(name)
            self.last_used[name] = time.time()
            return {"started": [name], "service": name}

    # ── proxy integration ────────────────────────────────────────────────

    async def ensure_for_request(self, name: str, path: str = "") -> None:
        """Start an engine the first time a client actually needs it.

        MediaFusion is excluded: its Docker stack is too heavy to start from a
        stream request.  The extension and Stremio Web run in-process.
        """
        if name == "streaming_server":
            target = STREAMING_TARGET
        else:
            target = ENGINES.get(name)
        if target is None or not target.auto_start:
            return
        if path.rstrip("/") in {"", "/health"}:
            return
        if name != "streaming_server":
            status = await asyncio.to_thread(self.manager.status)
            entry = (status.get("services") or {}).get(name) or {}
            if entry.get("running"):
                return
        try:
            await self.control(name, "start")
        except Exception as exc:
            LOGGER.warning("On-demand start of %s failed: %s", name, exc)

    def touch(self, name: str) -> None:
        self.last_used[name] = time.time()

    async def prune_idle(self, idle_minutes: float = 30.0) -> dict[str, Any]:
        cutoff = time.time() - max(0.0, float(idle_minutes)) * 60.0
        stopped: list[str] = []
        skipped: list[str] = []
        for name in OPTIONAL_ENGINES:
            last = self.last_used.get(name)
            if last is not None and last >= cutoff:
                skipped.append(name)
                continue
            try:
                result = await self.control(name, "stop")
                stopped.extend(result.get("stopped") or [])
            except Exception as exc:
                skipped.append(f"{name}: {exc}")
        return {"stopped": stopped, "skipped": skipped}

    async def shutdown(self) -> None:
        """Stop only the processes this server started, in reverse order."""
        for name in ("streaming_server", "comet", *OPTIONAL_ENGINES):
            if name not in self.started:
                continue
            try:
                if name == "comet":
                    try:
                        await asyncio.to_thread(self._film().stop_service, "comet")
                    except Exception:
                        pass
                await self.control(name, "stop")
            except Exception as exc:
                LOGGER.warning("Clean stop of %s failed: %s", name, exc)
        if self._keyless_in_process() and self._keyless_process.running():
            try:
                await asyncio.to_thread(self._keyless_process.stop)
            except Exception as exc:
                LOGGER.warning("Clean stop of keyless failed: %s", exc)
        self.started.clear()

    async def resources(self) -> dict[str, Any]:
        try:
            import psutil  # type: ignore
        except Exception:
            return {"available": False, "reason": "psutil absent", "services": {}}
        memory = psutil.virtual_memory()
        services: dict[str, Any] = {}
        for name in (*ENGINES, "streaming_server"):
            try:
                spec = (
                    STREAMING_TARGET
                    if name == "streaming_server"
                    else ENGINES[name]
                )
                services[name] = {
                    "port": spec.port,
                    "rss_mb": self._rss_for(name),
                }
            except Exception:
                services[name] = {"port": None, "rss_mb": None}
        return {
            "available": True,
            "total_mb": round(memory.total / 1024**2, 1),
            "available_mb": round(memory.available / 1024**2, 1),
            "percent": memory.percent,
            "services": services,
        }

    def _rss_for(self, name: str) -> float | None:
        try:
            import psutil  # type: ignore
        except Exception:
            return None
        try:
            status = self.manager.status()["services"]
            entry = status.get(name) or {}
            pid = entry.get("pid")
            if not pid:
                return None
            process = psutil.Process(int(pid))
            children = process.children(recursive=True)
            rss = process.memory_info().rss
            for child in children:
                try:
                    rss += child.memory_info().rss
                except Exception:
                    continue
            return round(rss / 1024**2, 1)
        except Exception:
            return None
