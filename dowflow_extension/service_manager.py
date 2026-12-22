"""Central manager for DowFlow's local services.

This module never copies or rewrites an engine. It starts the existing Comet,
WAStream and LooStream checkouts as separate processes, verifies their ports and
health endpoints, records only the PIDs it owns, and refuses to kill a process it
did not start. Runtime dependencies are optional: psutil improves CPU metrics,
while tasklist remains the Windows fallback.

Commands are exposed through ``python -m dowflow_extension.service_manager``
and the BAT wrappers in the repository root.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:  # Optional: CPU metrics only.
    import psutil  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    psutil = None

def _frozen() -> bool:
    """True in an installed/packaged DowFlow (no Python interpreter on disk)."""
    if getattr(sys, "frozen", False):
        return True
    try:
        import config

        return bool(getattr(config, "IS_FROZEN", False))
    except Exception:
        return False


def _default_root() -> Path:
    """Writable DowFlow folder: the shared data root in an installed build.

    A frozen executable lives in Program Files and its modules live in
    ``_internal``; engines it installs (Comet, its .venv) belong to the data
    folder, next to the database and logs.
    """
    if _frozen():
        try:
            import config

            return Path(config.BASE_DIR)
        except Exception:
            pass
    return Path(__file__).resolve().parent.parent


ROOT = _default_root()
# A short snapshot lifetime keeps the status page instant: probing a stopped
# local engine costs up to a second on Windows (the TCP connect does not fail
# immediately), so page loads must not pay for it on every request.
STATUS_TTL = 2.0
HEALTH_TIMEOUT = 0.6
PORT_TIMEOUT = 0.2
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
# ``CREATE_NO_WINDOW`` is ignored as soon as ``DETACHED_PROCESS`` is set, which
# is what let console windows flash when a service restarted.
WINDOWS_FLAGS = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW


def docker_available() -> bool:
    """True when the Docker CLI is on PATH (Desktop or Engine + Compose v2)."""
    return shutil.which("docker") is not None


def _hidden_startupinfo() -> "subprocess.STARTUPINFO | None":
    """Second guard against a console window when Windows spawns a child."""
    if os.name != "nt":
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return info


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        return {}
    return values


def _python_windowless(directory: Path, root: Path | None = None) -> Path:
    """``pythonw.exe`` runs the service without any console at all."""
    executable = _python_in(directory, root)
    if os.name == "nt":
        windowless = executable.with_name("pythonw.exe")
        if windowless.is_file():
            return windowless
    return executable


def _python_in(directory: Path, root: Path | None = None) -> Path:
    root = root or _default_root()
    candidates = (
        directory / ".venv" / "Scripts" / "python.exe",
        directory / ".venv" / "bin" / "python",
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    if not _frozen():
        return Path(sys.executable)
    # A frozen DowFlow.exe is not a Python interpreter: returning it here
    # would spawn a second DowFlow window instead of `python -m <module>`.
    return candidates[0]


@dataclass(frozen=True)
class ProcessIdentity:
    image: str
    cmdline: tuple[str, ...]
    create_time: float | None
    cwd: str = ""


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    label: str
    port: int
    cwd: Path
    command: tuple[str, ...]
    health_url: str
    log_name: str
    start_timeout: float = 20.0
    optional: bool = False
    environment: dict[str, str] = field(default_factory=dict)


class ServiceManager:
    def __init__(self, root: Path | None = None, *, central_mode: bool = False):
        self.root = (root or _default_root()).resolve()
        # Central mode mounts the addon in-process.  This is explicit so a
        # standalone manager (and its tests) still sees the 8090 spec.
        self.central_mode = bool(central_mode)
        self.log_dir = self.root / "logs" / "engines"
        self.state_path = self.root / "logs" / "dowflow-engines.json"
        self.lock_path = self.root / "logs" / ".dowflow-engines.lock"
        self.status_ttl = STATUS_TTL
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_at = 0.0
        self._snapshot_lock = threading.Lock()

    def specs(self) -> dict[str, ServiceSpec]:
        comet_dir = self.root / "films" / "comet"
        wastream_dir = self.root / "films" / "wastream"
        loostream_dir = self.root / "films" / "loostream"
        extension_dir = self.root
        wa_env = _read_env(wastream_dir / ".env")
        wa_secret = wa_env.get("SECRET_KEY") or os.environ.get("WASTREAM_SECRET_KEY", "")
        if not wa_secret:
            secret_file = self.root / "data" / "wastream-secret.txt"
            try:
                secret_file.parent.mkdir(parents=True, exist_ok=True)
                if not secret_file.is_file():
                    import secrets

                    secret_file.write_text(secrets.token_hex(32), encoding="utf-8")
                    try:
                        os.chmod(secret_file, 0o600)
                    except OSError:
                        pass
                wa_secret = secret_file.read_text(encoding="utf-8").strip()
            except OSError:
                wa_secret = ""
        wa_environment = {
            "SECRET_KEY": wa_secret,
            "PORT": "7000",
            "DATABASE_TYPE": "sqlite",
            "DATABASE_PATH": str(wastream_dir / "data" / "wastream.db"),
            "LOG_LEVEL": wa_env.get("LOG_LEVEL", "INFO"),
        }
        wa_environment.update({key: value for key, value in wa_env.items() if key in {"ADDON_NAME"}})
        loo_env = _read_env(loostream_dir / ".env")
        loo_environment = {"PORT": "7002"}
        if loo_env.get("TMDB_API_KEY"):
            loo_environment["TMDB_API_KEY"] = loo_env["TMDB_API_KEY"]
        if loo_env.get("ACCESS_KEY"):
            loo_environment["ACCESS_KEY"] = loo_env["ACCESS_KEY"]
        if loo_env.get("USE_LOCAL_PROXY"):
            loo_environment["USE_LOCAL_PROXY"] = loo_env["USE_LOCAL_PROXY"]
        loo_environment["NODE_ENV"] = "production"
        specs = {
            "comet": ServiceSpec(
                "comet",
                "Comet",
                8000,
                comet_dir,
                (str(_python_windowless(comet_dir, self.root)), "-m", "comet.main"),
                "http://127.0.0.1:8000/manifest.json",
                "comet.log",
                optional=False,
            ),
            "wastream": ServiceSpec(
                "wastream",
                "WAStream",
                7000,
                wastream_dir,
                (str(_python_windowless(wastream_dir, self.root)), "-m", "wastream.main"),
                "http://127.0.0.1:7000/health",
                "wastream.log",
                optional=True,
                environment=wa_environment,
            ),
            "loostream": ServiceSpec(
                "loostream",
                "LooStream",
                7002,
                loostream_dir,
                ("node", "dist/index.js"),
                "http://127.0.0.1:7002/manifest.json",
                "loostream.log",
                optional=True,
                environment=loo_environment,
            ),
            "dowflow_extension": ServiceSpec(
                "dowflow_extension",
                "DowFlow Extension",
                8090,
                extension_dir,
                (str(_python_windowless(extension_dir, self.root)), "-m", "dowflow_extension"),
                "http://127.0.0.1:8090/manifest.json",
                "dowflow_extension.log",
                optional=False,
                environment={
                    "DOWFLOW_DB": str(self.root / "dowflow.db"),
                    "DOWFLOW_EXTENSION_PORT": "8090",
                },
            ),
            "keyless": ServiceSpec(
                "keyless",
                "DowFlow Keyless",
                7010,
                extension_dir,
                (str(_python_windowless(extension_dir, self.root)), "-m", "keyless_core"),
                "http://127.0.0.1:7010/health",
                "keyless.log",
                optional=True,
                environment={"KEYLESS_PORT": "7010"},
            ),
            # Heavy, opt-in sidecar: API + worker + PostgreSQL + Redis.
            # Docker Compose owns the process group, so DowFlow only starts it
            # when the user explicitly asks and never kills an external stack.
            "mediafusion": ServiceSpec(
                "mediafusion",
                "MediaFusion",
                8010,
                self.root / "services" / "mediafusion",
                (
                    "docker",
                    "compose",
                    "-f",
                    str(self.root / "services" / "mediafusion" / "docker-compose.yml"),
                    "up",
                    "--remove-orphans",
                ),
                "http://127.0.0.1:8010/health",
                "mediafusion.log",
                start_timeout=90.0,
                optional=True,
            ),
        }
        # The central server mounts the addon in-process at /addon.  Starting
        # the standalone 8090 copy as well would duplicate its database writer
        # and make the UI depend on an old public port.
        if self.central_mode:
            specs.pop("dowflow_extension", None)
        return specs

    def _health(self, spec: ServiceSpec, timeout: float = HEALTH_TIMEOUT) -> bool:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(spec.health_url, timeout=timeout) as response:
                return 200 <= response.status < 400
        except (urllib.error.URLError, OSError, ValueError):
            return False

    @staticmethod
    def _port_open(port: int, timeout: float = PORT_TIMEOUT) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout):
                return True
        except OSError:
            return False

    def _probe(self, spec: ServiceSpec) -> dict[str, bool]:
        """Check the TCP port first: a closed port cannot host an HTTP service.

        On Windows a refused loopback connection can take ~0.35 s, so skipping
        the HTTP probe for a closed port removes a full second per offline
        engine from every page render.
        """
        port_open = self._port_open(spec.port)
        running = self._health(spec) if port_open else False
        return {"running": running, "port_open": port_open}

    def invalidate(self) -> None:
        self._snapshot = None
        self._snapshot_at = 0.0

    @staticmethod
    def _identity(pid: int) -> ProcessIdentity | None:
        """Read a process identity; None means ownership cannot be proven."""
        if pid <= 0:
            return None
        if psutil is not None:
            try:
                process = psutil.Process(pid)
                return ProcessIdentity(
                    image=process.name(),
                    cmdline=tuple(process.cmdline()),
                    create_time=float(process.create_time()),
                    cwd=str(process.cwd()),
                )
            except Exception:
                return None
        if os.name != "nt":
            try:
                raw = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                cmdline = tuple(part.decode("utf-8", "replace") for part in raw if part)
                return ProcessIdentity(Path(f"/proc/{pid}/exe").resolve().name, cmdline, None)
            except OSError:
                return None
        return None

    @staticmethod
    def _identity_matches(entry: dict[str, Any], identity: ProcessIdentity | None) -> bool:
        """Require command + start-time proof before stopping a recorded PID."""
        if identity is None or not identity.cmdline:
            return False
        expected_create = entry.get("create_time")
        if expected_create is not None and identity.create_time is not None:
            try:
                if abs(float(expected_create) - identity.create_time) > 5.0:
                    return False
            except (TypeError, ValueError):
                return False
        expected_cwd = str(entry.get("cwd") or "")
        if expected_cwd and identity.cwd:
            try:
                if Path(expected_cwd).resolve() != Path(identity.cwd).resolve():
                    return False
            except OSError:
                return False
        expected_image = str(entry.get("image") or "")
        if expected_image and expected_image.casefold() != identity.image.casefold():
            return False
        expected = entry.get("cmdline") or entry.get("command") or []
        if not isinstance(expected, (list, tuple)) or not expected:
            return False
        expected_tokens = [str(token).casefold() for token in expected if str(token)]
        actual = " ".join(identity.cmdline).casefold()
        if not expected_tokens:
            return False
        # Old state files did not record create_time/image.  Their full command
        # is still checked; the executable basename is checked separately.
        executable = Path(str(expected[0])).name.casefold()
        if executable and executable not in identity.image.casefold():
            return False
        tail = expected_tokens[1:]
        return all(token in actual for token in tail) if tail else actual == " ".join(expected_tokens)

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        if psutil is not None:
            try:
                return psutil.pid_exists(pid)
            except Exception:
                return False
        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
            return str(pid) in (result.stdout or "")
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _metrics(pid: int) -> dict[str, Any]:
        if not pid or not ServiceManager._pid_alive(pid):
            return {"cpu_percent": None, "rss_mb": None}
        if psutil is not None:
            try:
                process = psutil.Process(pid)
                children = process.children(recursive=True)
                processes = [process, *children]
                cpu = 0.0
                rss = 0
                for item in processes:
                    try:
                        cpu += item.cpu_percent(interval=0.0)
                        rss += item.memory_info().rss
                    except Exception:
                        continue
                return {
                    "cpu_percent": round(cpu, 1),
                    "rss_mb": round(rss / 1024**2, 1),
                }
            except Exception:
                pass
        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
            line = (result.stdout or "").strip().splitlines()[0] if result.stdout else ""
            parts = [part.strip().strip('"') for part in line.split(",")]
            memory = None
            if len(parts) >= 5:
                raw = parts[4].replace(" ", "").replace("\u00a0", "")
                if raw.endswith("K"):
                    memory = round(float(raw[:-1]) / 1024, 1)
                elif raw.endswith("M"):
                    memory = float(raw[:-1])
            return {"cpu_percent": None, "rss_mb": memory}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"cpu_percent": None, "rss_mb": None}

    def _state(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(name): value
            for name, value in raw.items()
            if isinstance(value, dict) and isinstance(value.get("pid"), int)
        }

    def _save_state(self, state: dict[str, dict[str, Any]]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(temporary, self.state_path)

    @contextmanager
    def _lock(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.lock_path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise RuntimeError("une autre instance du gestionnaire est déjà active") from exc
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise RuntimeError("une autre instance du gestionnaire est déjà active") from exc
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()

    def _spawn(self, spec: ServiceSpec) -> int:
        if spec.command and spec.command[0] == "docker" and not docker_available():
            raise RuntimeError(
                "Docker Desktop n'est pas installé : MediaFusion ne peut pas démarrer"
            )
        if not spec.cwd.is_dir():
            raise RuntimeError(f"dossier absent pour {spec.label}: {spec.cwd}")
        if not Path(spec.command[0]).exists() and spec.command[0] not in {
            "node",
            "python",
            "docker",
            "docker-compose",
        }:
            raise RuntimeError(f"exécutable absent pour {spec.label}: {spec.command[0]}")
        if "-m" in spec.command and _frozen():
            try:
                executable = Path(spec.command[0]).resolve()
            except OSError:
                executable = None
            if executable == Path(sys.executable).resolve():
                # Never run DowFlow.exe with "-m module": that starts another
                # DowFlow window instead of a Python module.
                raise RuntimeError(
                    f"{spec.label} n'est pas disponible dans l'édition installée"
                )
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.log_dir / spec.log_name
        environment = os.environ.copy()
        environment.update(spec.environment)
        environment.setdefault("PYTHONIOENCODING", "utf-8")
        environment.setdefault("PYTHONUNBUFFERED", "1")
        with open(log_path, "ab") as log:
            process = subprocess.Popen(
                list(spec.command),
                cwd=str(spec.cwd),
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=WINDOWS_FLAGS if os.name == "nt" else 0,
                startupinfo=_hidden_startupinfo(),
                close_fds=True,
            )
        return int(process.pid)

    def _stop_pid(self, pid: int) -> None:
        if not self._pid_alive(pid):
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                    creationflags=CREATE_NO_WINDOW,
                )
            else:
                os.kill(pid, 15)
        except (OSError, subprocess.SubprocessError):
            pass

    def film_service_status(self) -> dict[str, Any]:
        """Read-only view of processes recorded by film_service.

        They belong to another launcher; this manager reports them but never
        adopts or stops them.
        """
        path = self.root / "logs" / "film-services.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = []
        entries: list[dict[str, Any]] = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("pid"), int):
                continue
            pid = int(item["pid"])
            identity = self._identity(pid)
            verified = bool(
                identity
                and self._identity_matches(item, identity)
            )
            entries.append(
                {
                    "name": str(item.get("name") or pid),
                    "pid": pid,
                    "alive": bool(identity),
                    "identity_verified": verified,
                    "owner": "film_service",
                    "stoppable_by_manager": False,
                }
            )
        return {"path": str(path), "services": entries}

    def status(self, *, fresh: bool = False, ttl: float | None = None) -> dict[str, Any]:
        """Return a cached or freshly probed snapshot.

        Probes run in parallel and the result is reused for ``status_ttl``
        seconds, so the configuration page never waits on offline engines.
        """
        lifetime = self.status_ttl if ttl is None else float(ttl)
        if not fresh and self._snapshot is not None:
            if time.monotonic() - self._snapshot_at < lifetime:
                return copy.deepcopy(self._snapshot)
        with self._snapshot_lock:
            if not fresh and self._snapshot is not None:
                if time.monotonic() - self._snapshot_at < lifetime:
                    return copy.deepcopy(self._snapshot)
            snapshot = self._build_status()
            self._snapshot = snapshot
            self._snapshot_at = time.monotonic()
            return copy.deepcopy(snapshot)

    def _availability(self, name: str, spec: ServiceSpec) -> tuple[bool, str]:
        """Whether this machine has what the service needs to start."""
        if name == "mediafusion":
            if docker_available():
                return True, ""
            return False, "Docker Desktop n'est pas installé"
        if name == "keyless" and _frozen():
            # Bundled in the executable and served in-process by the central
            # server: it needs no checkout and no Python environment.
            return True, ""
        if not spec.cwd.is_dir():
            return False, f"dossier absent : {spec.cwd}"
        if name == "comet":
            if not (spec.cwd / "comet" / "main.py").is_file():
                return False, "code Comet absent"
            python = (
                spec.cwd / ".venv" / "Scripts" / "python.exe",
                spec.cwd / ".venv" / "bin" / "python",
            )
            if not any(candidate.is_file() for candidate in python):
                return False, "environnement Python absent (uv sync)"
            return True, ""
        if name == "keyless":
            if not (spec.cwd / "keyless_core" / "__init__.py").is_file():
                return False, "module keyless_core absent"
            if not Path(spec.command[0]).is_file():
                return False, "interpréteur Python absent"
            return True, ""
        if name == "wastream":
            if not (spec.cwd / "wastream" / "main.py").is_file():
                return False, "code WAStream absent"
            if not Path(spec.command[0]).is_file():
                return False, "interpréteur Python absent"
            return True, ""
        if name == "loostream":
            if not (spec.cwd / "dist" / "index.js").is_file():
                return False, "build LooStream absent"
            if spec.command[0] == "node" and shutil.which("node") is None:
                return False, "Node.js n'est pas installé"
            return True, ""
        if name == "dowflow_extension":
            if not (spec.cwd / "dowflow_extension" / "__main__.py").is_file():
                return False, "module DowFlow Extension absent"
            return True, ""
        return True, ""

    def _build_status(self) -> dict[str, Any]:
        specs = self.specs()
        state = self._state()
        services: dict[str, Any] = {}
        items = list(specs.items())
        if items:
            with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
                probes = dict(zip((name for name, _ in items), pool.map(self._probe, (spec for _, spec in items))))
        else:
            probes = {}
        for name, spec in items:
            entry = state.get(name, {})
            pid = int(entry.get("pid", 0))
            probe = probes.get(name) or {"running": False, "port_open": False}
            healthy = bool(probe["running"])
            port_open = bool(probe["port_open"])
            owned_alive = bool(pid and self._pid_alive(pid))
            identity = self._identity(pid) if owned_alive else None
            verified = bool(owned_alive and self._identity_matches(entry, identity))
            available, unavailable_reason = self._availability(name, spec)
            services[name] = {
                "label": spec.label,
                "port": spec.port,
                "running": healthy,
                "port_open": port_open,
                "pid": pid or None,
                "owned": verified,
                "identity_verified": verified,
                "external": bool(healthy and not verified),
                "health_url": spec.health_url,
                "log": str(self.log_dir / spec.log_name),
                "optional": spec.optional,
                "available": available,
                "unavailable_reason": unavailable_reason,
                "metrics": self._metrics(pid) if verified else {"cpu_percent": None, "rss_mb": None},
            }
        orphans = [
            {"name": name, "pid": int(value.get("pid", 0))}
            for name, value in state.items()
            if value.get("pid") and not self._pid_alive(int(value["pid"]))
        ]
        return {
            "root": str(self.root),
            "services": services,
            "film_service": self.film_service_status(),
            "orphans": orphans,
            "lock": str(self.lock_path),
            "log_dir": str(self.log_dir),
            "probe": {
                "parallel": True,
                "ttl": self.status_ttl,
                "health_timeout": HEALTH_TIMEOUT,
                "port_timeout": PORT_TIMEOUT,
            },
        }

    def start(self, names: list[str] | None = None) -> dict[str, Any]:
        specs = self.specs()
        requested = names or ["comet", "wastream", "loostream", "dowflow_extension"]
        started: list[str] = []
        skipped: list[str] = []
        errors: list[str] = []
        with self._lock():
            state = self._state()
            for name in requested:
                spec = specs.get(name)
                if spec is None:
                    errors.append(f"service inconnu: {name}")
                    continue
                if self._health(spec):
                    skipped.append(f"{name}: déjà en ligne")
                    continue
                if self._port_open(spec.port):
                    errors.append(
                        f"{name}: port {spec.port} occupé par un processus non géré; arrêt refusé"
                    )
                    continue
                try:
                    pid = self._spawn(spec)
                except Exception as exc:
                    errors.append(f"{name}: {exc}")
                    continue
                identity = self._identity(pid)
                state[name] = {
                    "pid": pid,
                    "started_at": int(time.time()),
                    "command": list(spec.command),
                    "cmdline": list(identity.cmdline) if identity else [],
                    "image": identity.image if identity else "",
                    "create_time": identity.create_time if identity else None,
                    "cwd": str(spec.cwd),
                }
                self._save_state(state)
                started.append(name)
            # Wait without holding the lock unnecessarily long.
        for name in started:
            spec = specs[name]
            deadline = time.monotonic() + spec.start_timeout
            while time.monotonic() < deadline:
                if self._health(spec):
                    break
                time.sleep(0.5)
            else:
                errors.append(f"{name}: ne répond pas après {spec.start_timeout:g}s")
        self.invalidate()
        return {
            "started": started,
            "skipped": skipped,
            "errors": errors,
            "status": self.status(),
        }

    def stop(self, names: list[str] | None = None) -> dict[str, Any]:
        specs = self.specs()
        requested = names or list(reversed(list(specs)))
        stopped: list[str] = []
        skipped: list[str] = []
        with self._lock():
            state = self._state()
            for name in requested:
                spec = specs.get(name)
                if spec is None:
                    continue
                entry = state.get(name)
                if not entry or not self._pid_alive(int(entry.get("pid", 0))):
                    if self._health(spec):
                        skipped.append(f"{name}: processus externe, non arrêté")
                    state.pop(name, None)
                    continue
                pid = int(entry["pid"])
                identity = self._identity(pid)
                if not self._identity_matches(entry, identity):
                    skipped.append(
                        f"{name}: identité de processus non vérifiée, arrêt refusé"
                    )
                    continue
                self._stop_pid(pid)
                state.pop(name, None)
                self._save_state(state)
                stopped.append(name)
        self.invalidate()
        return {"stopped": stopped, "skipped": skipped, "status": self.status()}

    def restart(self, names: list[str] | None = None) -> dict[str, Any]:
        stopped = self.stop(names)
        started = self.start(names)
        self.invalidate()
        return {"stopped": stopped, "started": started, "status": self.status()}

    def recover(self, names: list[str] | None = None) -> dict[str, Any]:
        """Restart services that the manager owns but that are no longer healthy.

        Processes started by another launcher are never adopted or restarted.
        """
        current = self.status()
        managed = self._state()
        requested = names or list(self.specs())
        restarted: list[str] = []
        errors: list[str] = []
        for name in requested:
            state = current["services"].get(name, {})
            if name not in managed or state.get("running"):
                continue
            result = self.start([name])
            if result["started"]:
                restarted.append(name)
            if result["errors"]:
                errors.extend(result["errors"])
        return {
            "recovered": restarted,
            "errors": errors,
            "status": self.status(),
        }

    def watch(self, interval: float = 15.0, iterations: int | None = None) -> None:
        """Controlled monitor loop; only owned, unhealthy services are restarted."""
        rounds = 0
        try:
            while iterations is None or rounds < iterations:
                result = self.recover()
                print(
                    json.dumps(
                        {"round": rounds + 1, "recovered": result["recovered"], "errors": result["errors"]},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
                rounds += 1
                if iterations is not None and rounds >= iterations:
                    break
                time.sleep(max(1.0, float(interval)))
        except KeyboardInterrupt:
            return

    def cleanup_orphans(self) -> dict[str, Any]:
        with self._lock():
            state = self._state()
            removed: list[str] = []
            for name in list(state):
                pid = int(state[name].get("pid", 0))
                if not self._pid_alive(pid):
                    state.pop(name, None)
                    removed.append(name)
            self._save_state(state)
        self.invalidate()
        return {"removed": removed, "status": self.status()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DowFlow local service manager")
    parser.add_argument("command", choices=["start", "stop", "restart", "status", "cleanup", "recover", "watch"])
    parser.add_argument("services", nargs="*", help="noms: comet wastream loostream dowflow_extension")
    parser.add_argument("--json", action="store_true", help="sortie JSON compacte")
    parser.add_argument("--interval", type=float, default=15.0, help="intervalle watch en secondes")
    parser.add_argument("--iterations", type=int, default=None, help="nombre de tours watch (défaut: infini)")
    args = parser.parse_args(argv)
    manager = ServiceManager()
    if args.command == "status":
        result: Any = manager.status()
    elif args.command == "cleanup":
        result = manager.cleanup_orphans()
    elif args.command == "recover":
        result = manager.recover(args.services or None)
    elif args.command == "watch":
        manager.watch(args.interval, args.iterations)
        return 0
    elif args.command == "start":
        result = manager.start(args.services or None)
    elif args.command == "stop":
        result = manager.stop(args.services or None)
    else:
        result = manager.restart(args.services or None)
    print(json.dumps(result, ensure_ascii=False, indent=2) if not args.json else json.dumps(result, ensure_ascii=False))
    return 0 if not result.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())
