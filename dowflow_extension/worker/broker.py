"""One long-lived MediaFusion worker process, started on demand.

The worker speaks JSON-lines on stdin/stdout and never listens on a port.  This
supervisor is deliberately small:

* it starts the binary only when a source that needs it is actually searched;
* it reuses the same process for every later request (one instance per app);
* it serialises requests because the worker handles them in stdin order;
* a timeout, a crash or a garbled answer kills the process instead of leaving a
  desynchronised response queue behind;
* restarts are capped inside a time window, so a broken binary cannot loop;
* the process exits by itself when DowFlow stops writing to its stdin, and an
  idle watcher stops it after a long quiet period.

Nothing here formats or ranks results: it only returns the worker's JSON.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Sequence

LOGGER = logging.getLogger(__name__)
WORKER_NAME = "mediafusion-worker.exe" if os.name == "nt" else "mediafusion-worker"

_SECRET_PARAM = re.compile(
    r"(?i)\b(apikey|api_key|token|passkey|password|secret)=([^&\s\"']+)"
)
_SECRET_JSON = re.compile(
    r'(?i)"(apikey|api_key|token|passkey|password|secret)"\s*:\s*"([^"]*)"'
)
_MAX_STDERR_LINES = 30
# One Torrentio answer is a single JSON line of several hundred kilobytes
# (463 streams ≈ 300 KiB).  asyncio's default 64 KiB reader limit aborted it
# with "Separator is not found", so the stream gets a bounded, larger limit.
_STREAM_LIMIT = 8 * 1024 * 1024


def redact(text: str) -> str:
    """Hide credentials that may appear in a Torznab URL or a worker log."""
    cleaned = _SECRET_PARAM.sub(r"\1=***", str(text))
    return _SECRET_JSON.sub(r'"\1":"***"', cleaned)


class SourceBrokerError(RuntimeError):
    """A worker request could not produce a usable answer."""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "error",
        code: str = "",
        status: int | None = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.status = status


def find_worker_binary(root: Path | None = None) -> Path | None:
    """Locate the release (then debug) binary for development or packaging.

    ``DOWFLOW_MEDIAFUSION_WORKER`` wins when set: an explicit path that does not
    exist is reported as missing instead of silently falling back to a stale
    build.
    """
    configured = os.environ.get("DOWFLOW_MEDIAFUSION_WORKER", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        return candidate if candidate.is_file() else None

    project = Path(root) if root else Path(__file__).resolve().parents[2]
    candidates: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / "tools" / "mediafusion_worker" / WORKER_NAME)
    if getattr(sys, "frozen", False):
        candidates.append(
            Path(sys.executable).resolve().parent
            / "tools"
            / "mediafusion_worker"
            / WORKER_NAME
        )
        candidates.append(
            Path(sys.executable).resolve().parent
            / "backend"
            / "tools"
            / "mediafusion_worker"
            / WORKER_NAME
        )
    candidates.extend(
        [
            project / "tools" / "mediafusion_worker" / "target" / "release" / WORKER_NAME,
            project / "tools" / "mediafusion_worker" / "target" / "debug" / WORKER_NAME,
        ]
    )
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


class SourceBroker:
    """Supervise one worker process and expose ``request``."""

    def __init__(
        self,
        *,
        binary: Path | str | None = None,
        command: Sequence[str] | None = None,
        cwd: Path | str | None = None,
        idle_timeout: float = 300.0,
        request_timeout: float = 20.0,
        max_restarts: int = 4,
        restart_window: float = 600.0,
        restart_backoff: float = 0.5,
    ) -> None:
        self._binary = Path(binary) if binary else None
        self._command = [str(part) for part in command] if command else None
        self._cwd = Path(cwd) if cwd else None
        # The public configuration enforces a sane minimum; the broker keeps a
        # low floor so the idle watcher stays testable.
        self.idle_timeout = max(0.5, float(idle_timeout))
        self.request_timeout = max(1.0, float(request_timeout))
        self.max_restarts = max(0, int(max_restarts))
        self.restart_window = max(10.0, float(restart_window))
        self.restart_backoff = max(0.0, float(restart_backoff))

        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task | None = None
        self._idle_task: asyncio.Task | None = None
        self._stderr: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._restarts: deque[float] = deque()
        self._spawned_once = False
        self._active = 0
        self._last_used = 0.0
        self._closed = False
        self._counter = 0
        self._last_error = ""
        self._last_error_kind = ""
        self._last_latency_ms: int | None = None

    @property
    def binary(self) -> Path | None:
        if self._command:
            return None
        if self._binary is None:
            self._binary = find_worker_binary()
        binary = self._binary
        if binary is None:
            return None
        try:
            return binary if binary.is_file() else None
        except OSError:
            return None

    @property
    def available(self) -> bool:
        return bool(self._command or self.binary)

    def _argv(self) -> list[str]:
        if self._command:
            return list(self._command)
        binary = self.binary
        if binary is None:
            raise SourceBrokerError(
                "worker MediaFusion introuvable (binaire absent)", kind="unavailable"
            )
        return [str(binary)]

    def _record(self, kind: str, message: str) -> None:
        self._last_error_kind = kind
        self._last_error = redact(message)

    async def _drain_stderr(self, process: asyncio.subprocess.Process) -> None:
        stream = process.stderr
        if stream is None:
            return
        while True:
            try:
                line = await stream.readline()
            except (asyncio.CancelledError, Exception):
                return
            if not line:
                return
            text = redact(line.decode("utf-8", "replace").rstrip())
            if text:
                self._stderr.append(text)
                LOGGER.debug("worker stderr: %s", text)

    async def _stop_process(self, *, graceful: bool = False) -> None:
        process, self._process = self._process, None
        idle, self._idle_task = self._idle_task, None
        if idle is not None and idle is not asyncio.current_task():
            idle.cancel()
        if process is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._loop is not None and loop is not self._loop:
            # Its event loop is gone: await would use a closed proactor.  The
            # process handle itself is still valid.
            self._loop = None
            try:
                process.terminate()
            except (ProcessLookupError, OSError):
                pass
            return
        self._loop = None
        if process.returncode is None and graceful:
            try:
                request = {"id": "shutdown", "op": "shutdown"}
                process.stdin.write(
                    (json.dumps(request, separators=(",", ":")) + "\n").encode("utf-8")
                )
                await process.stdin.drain()
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except (OSError, asyncio.TimeoutError, ValueError):
                pass
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                process = None  # type: ignore[assignment]
            if process is not None:
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(process.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        LOGGER.debug("worker ne répond pas à kill")
        stderr, self._stderr_task = self._stderr_task, None
        if stderr is not None and stderr is not asyncio.current_task():
            stderr.cancel()

    async def _ensure_process(self) -> asyncio.subprocess.Process:
        if self._closed:
            raise SourceBrokerError("worker arrêté", kind="unavailable")
        process = self._process
        if process is not None and process.returncode is None:
            if self._loop is asyncio.get_running_loop():
                return process
            # A process from another event loop cannot be awaited here.
            self._process = None
            self._loop = None
            try:
                process.terminate()
            except (ProcessLookupError, OSError):
                pass
        if process is not None:
            self._process = None

        now = time.monotonic()
        while self._restarts and now - self._restarts[0] > self.restart_window:
            self._restarts.popleft()
        if self._restarts and len(self._restarts) >= self.max_restarts:
            raise SourceBrokerError(
                "worker: trop de redémarrages récents, réessayez plus tard",
                kind="unavailable",
            )
        if self._restarts and self.restart_backoff:
            await asyncio.sleep(min(5.0, self.restart_backoff * len(self._restarts)))

        argv = self._argv()
        environment = os.environ.copy()
        environment.setdefault("RUST_BACKTRACE", "1")
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._cwd) if self._cwd else None,
                env=environment,
                creationflags=creationflags,
                limit=_STREAM_LIMIT,
            )
        except (OSError, ValueError) as exc:
            self._record("unavailable", f"worker: démarrage impossible ({exc})")
            raise SourceBrokerError(
                f"worker: démarrage impossible ({exc})", kind="unavailable"
            ) from exc

        if self._spawned_once:
            self._restarts.append(time.monotonic())
        self._spawned_once = True
        self._process = process
        self._loop = asyncio.get_running_loop()
        self._stderr.clear()
        self._last_used = time.monotonic()
        self._stderr_task = asyncio.create_task(self._drain_stderr(process))
        self._idle_task = asyncio.create_task(self._idle_watch(process))
        LOGGER.debug("worker démarré (pid %s)", process.pid)
        return process

    async def _idle_watch(self, process: asyncio.subprocess.Process) -> None:
        interval = min(30.0, max(1.0, self.idle_timeout / 4))
        while not self._closed and self._process is process:
            await asyncio.sleep(interval)
            if self._process is not process or process.returncode is not None:
                return
            if self._active:
                continue
            if time.monotonic() - self._last_used >= self.idle_timeout:
                LOGGER.debug("arrêt du worker après inactivité")
                await self._stop_process(graceful=True)
                return

    async def request(
        self,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one JSON request and validate the matching JSON answer."""
        if not isinstance(payload, dict):
            raise TypeError("payload doit être un objet JSON")
        limit = max(0.5, float(timeout if timeout is not None else self.request_timeout))
        async with self._lock:
            process = await self._ensure_process()
            self._counter += 1
            request_id = f"a2-{self._counter}"
            body = {**payload, "id": request_id}
            line = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            started = time.perf_counter()
            self._active += 1
            try:
                try:
                    assert process.stdin is not None
                    process.stdin.write((line + "\n").encode("utf-8"))
                    await process.stdin.drain()
                except (OSError, ValueError) as exc:
                    raise SourceBrokerError(
                        "worker: entrée fermée (processus arrêté)", kind="crash"
                    ) from exc
                deadline = asyncio.get_running_loop().time() + limit
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    assert process.stdout is not None
                    raw = await asyncio.wait_for(process.stdout.readline(), remaining)
                    if not raw:
                        raise SourceBrokerError(
                            "worker: processus terminé sans réponse", kind="crash"
                        )
                    text = raw.decode("utf-8", "replace").strip()
                    if not text:
                        continue
                    try:
                        answer = json.loads(text)
                    except ValueError:
                        LOGGER.debug("worker: ligne stdout non-JSON ignorée")
                        continue
                    if not isinstance(answer, dict):
                        continue
                    if str(answer.get("id")) != request_id:
                        raise SourceBrokerError(
                            "worker: réponse pour une autre requête",
                            kind="invalid_response",
                        )
                    if not isinstance(answer.get("ok"), bool):
                        raise SourceBrokerError(
                            "worker: réponse sans champ ok", kind="invalid_response"
                        )
                    if not answer["ok"]:
                        error = answer.get("error")
                        error = error if isinstance(error, dict) else {}
                        outcome = answer.get("outcome")
                        outcome = outcome if isinstance(outcome, dict) else {}
                        http_status = outcome.get("http_status")
                        raise SourceBrokerError(
                            str(
                                error.get("message")
                                or outcome.get("message")
                                or "erreur du worker"
                            ),
                            kind="worker_error",
                            code=str(
                                error.get("code") or outcome.get("kind") or ""
                            ),
                            status=http_status if isinstance(http_status, int) else None,
                        )
                    streams = answer.get("streams")
                    if streams is not None and not isinstance(streams, list):
                        raise SourceBrokerError(
                            "worker: liste de flux invalide", kind="invalid_response"
                        )
                    self._last_latency_ms = int((time.perf_counter() - started) * 1000)
                    self._last_error = ""
                    self._last_error_kind = ""
                    return answer
            except asyncio.TimeoutError:
                await self._stop_process()
                message = f"worker: délai dépassé ({limit:g}s)"
                self._record("timeout", message)
                raise SourceBrokerError(message, kind="timeout") from None
            except ValueError as exc:
                # A line above the reader limit desynchronises the pipe: the
                # unread answer would be served to the next request.
                await self._stop_process()
                message = "worker: réponse trop volumineuse ou illisible"
                self._record("invalid_response", message)
                raise SourceBrokerError(message, kind="invalid_response") from exc
            except asyncio.CancelledError:
                # A later answer would be read by the next request: never leave
                # a desynchronised process behind.
                await self._stop_process()
                raise
            except SourceBrokerError as exc:
                if exc.kind in {"crash", "invalid_response"}:
                    await self._stop_process()
                if exc.kind != "worker_error":
                    self._record(exc.kind, str(exc))
                raise
            finally:
                self._active = max(0, self._active - 1)
                self._last_used = time.monotonic()

    async def ping(self, *, timeout: float = 5.0) -> dict[str, Any]:
        return await self.request({"op": "ping"}, timeout=timeout)

    async def aclose(self) -> None:
        self._closed = True
        await self._stop_process(graceful=True)
        self._process = None

    def status(self) -> dict[str, Any]:
        process = self._process
        running = process is not None and process.returncode is None
        if self._closed:
            state = "closed"
        elif running:
            state = "running"
        else:
            state = "stopped"
        return {
            "state": state,
            "pid": process.pid if running else None,
            "available": self.available,
            "binary": str(self.binary) if self.binary else "",
            "idle_timeout": self.idle_timeout,
            "restarts": len(self._restarts),
            "max_restarts": self.max_restarts,
            "last_error": self._last_error,
            "last_error_kind": self._last_error_kind,
            "last_latency_ms": self._last_latency_ms,
            "stderr_tail": list(self._stderr),
        }
