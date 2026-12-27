"""Stop the DowFlow server when the Termux session that launched it closes.

Android runs on POSIX signals only: closing the Termux session sends SIGHUP
to the server, and the launcher death is detected by polling the parent ids.
"""

from __future__ import annotations

import os
import signal
import threading
import time

_console_handlers: list = []


def contain_process_tree() -> bool:
    """Kept for callers of the old API; POSIX has no Job Object."""
    return False


def breakaway_flags() -> int:
    """Extra process creation flags: always 0 on Android/POSIX."""
    return 0


def parent_ids() -> list[int]:
    """Process ids whose death must stop this server."""
    parents: list[int] = []
    configured = os.environ.get("DOWFLOW_PARENT_PID", "").strip()
    if configured.isdigit():
        parents.append(int(configured))
    try:
        parents.append(os.getppid())
    except OSError:
        pass
    current = os.getpid()
    unique = dict.fromkeys(pid for pid in parents if pid > 0 and pid != current)
    return list(unique)


def wait_for_parent_exit(
    parents: list[int], poll_seconds: float = 1.0
) -> int | None:
    """Block until one of ``parents`` exits and return its pid.

    Returns ``None`` when no parent id is available.  A parent that is already
    gone is reported at once.
    """
    if not parents:
        return None
    while True:
        time.sleep(poll_seconds)
        for pid in parents:
            try:
                os.kill(pid, 0)
            except OSError:
                return pid


def force_kill_process_tree(pid: int | None = None, timeout: float = 5.0) -> bool:
    """Kill the process during a stuck cleanup (POSIX has no Job Object).

    Only the process itself is killed: a process-group kill would also stop
    the Termux shell that started the server.
    """
    del timeout
    target = pid or os.getpid()
    try:
        os.kill(target, signal.SIGKILL)
        return True
    except OSError:
        return False


def run_cleanup_with_fallback(
    callback,
    timeout: float = 4.0,
    pid: int | None = None,
    kill_timeout: float = 5.0,
) -> bool:
    """Run ``callback``; if it is still blocked, kill the process tree.

    Returns ``True`` when the callback finished in time.
    """
    worker = threading.Thread(
        target=callback, name="dowflow-cleanup", daemon=True
    )
    worker.start()
    worker.join(timeout)
    if not worker.is_alive():
        return True
    force_kill_process_tree(pid or os.getpid(), timeout=kill_timeout)
    return False


def install_console_shutdown(callback, timeout: float = 4.0) -> bool:
    """Run ``callback`` when Termux closes the session (SIGHUP/SIGTERM).

    Ctrl+C keeps its normal Python handling (KeyboardInterrupt).  The callback
    stops what the server owns, then the process exits; the timeout leaves
    room for the session to close.
    """
    if threading.current_thread() is not threading.main_thread():
        return False

    def handler(signum, frame) -> None:
        del signum, frame
        run_cleanup_with_fallback(callback, timeout)
        os._exit(0)

    for name in ("SIGHUP", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous = signal.getsignal(sig)
            signal.signal(sig, handler)
            _console_handlers.append((sig, previous))
        except (OSError, ValueError):
            continue
    return bool(_console_handlers)
