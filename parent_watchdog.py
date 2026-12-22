"""Stop a DowFlow server when the process that launched it disappears.

The launcher and Electron both start the Python server as a child.  Closing
the window, the console or the whole app must stop that server too: otherwise
it keeps port 8765 and the Movies / Series engines alive.  ``psutil`` is not a
runtime dependency, so the Windows path waits on the process handle directly.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time

_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102
_CTRL_CLOSE_EVENT = 2
_CTRL_LOGOFF_EVENT = 5
_CTRL_SHUTDOWN_EVENT = 6
_console_handler = None

_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_JOB_HANDLE = None


def contain_process_tree() -> bool:
    """Make Windows stop every child server when this process ends.

    The first call puts the current process in a Job Object configured with
    ``KILL_ON_JOB_CLOSE``.  Every process started later -- Comet, the
    Streaming Server, Stremio Web, the engines, even with
    ``CREATE_NO_WINDOW`` or ``CREATE_NEW_PROCESS_GROUP`` -- joins the job
    automatically.  When this process ends for any reason (normal stop,
    console closed, crash, Task Manager), Windows closes the job and
    terminates every process still inside it.  No server can then keep its
    port or lock the DowFlow folder.

    The handle stays open for the life of the process and is never
    inherited.  Returns True when the process is protected, False on other
    platforms or when Windows refuses the job (the parent watchdog still
    applies).  Safe to call more than once.
    """
    global _JOB_HANDLE
    if os.name != "nt":
        return False
    if _JOB_HANDLE:
        return True
    try:
        handle = _create_kill_on_close_job()
    except Exception:
        return False
    if not handle:
        return False
    _JOB_HANDLE = handle
    return True


def breakaway_flags() -> int:
    """Extra creation flags for a child that must outlive this process.

    DowFlow Music launched from the menu is a separate desktop app and keeps
    running when the menu closes: its spawn uses this flag to leave the job
    installed by ``contain_process_tree``.  Zero when no job is active or on
    other platforms.
    """
    if os.name != "nt" or not _JOB_HANDLE:
        return 0
    return _CREATE_BREAKAWAY_FROM_JOB


def _create_kill_on_close_job():
    """Create the job and assign this process to it; None on failure."""
    import ctypes
    from ctypes import wintypes

    class IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = ()
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None
    info = ExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = (
        _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_BREAKAWAY_OK
    )
    if not kernel32.SetInformationJobObject(
        handle,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        kernel32.CloseHandle(handle)
        return None
    if not kernel32.AssignProcessToJobObject(handle, kernel32.GetCurrentProcess()):
        kernel32.CloseHandle(handle)
        return None
    return handle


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
    gone is reported at once, so a server started after its launcher died does
    not wait for a process that will never come back.
    """
    if not parents:
        return None
    if os.name == "nt":
        return _wait_windows(parents, poll_seconds)
    return _wait_posix(parents, poll_seconds)


def _wait_windows(parents: list[int], poll_seconds: float) -> int | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD

    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    handles: dict[int, int] = {}
    for pid in parents:
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
        if not handle:
            for opened in handles.values():
                kernel32.CloseHandle(opened)
            return pid
        handles[pid] = handle
    while True:
        time.sleep(poll_seconds)
        for pid, handle in handles.items():
            if kernel32.WaitForSingleObject(handle, 0) != _WAIT_TIMEOUT:
                for opened in handles.values():
                    kernel32.CloseHandle(opened)
                return pid


def _wait_posix(parents: list[int], poll_seconds: float) -> int | None:
    while True:
        time.sleep(poll_seconds)
        for pid in parents:
            try:
                os.kill(pid, 0)
            except OSError:
                return pid


def force_kill_process_tree(pid: int | None = None, timeout: float = 5.0) -> bool:
    """Kill a process and every child it started, even during a stuck cleanup.

    A graceful stop can wait on a service that never answers.  The caller then
    has to remove the whole tree before it exits, or the detached engines keep
    their ports and their log files open.  ``taskkill /T /F`` is the Windows
    fallback; it does not depend on the Python cleanup thread.
    """
    target = pid or os.getpid()
    if os.name == "nt":
        try:
            completed = subprocess.run(
                ["taskkill", "/PID", str(target), "/T", "/F"],
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return completed.returncode == 0
    try:
        os.killpg(os.getpgid(target), signal.SIGKILL)
        return True
    except OSError:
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

    Returns ``True`` when the callback finished in time.  When it did not, the
    tree is killed and the caller must exit without waiting for the blocked
    thread.  The fallback targets ``pid`` (the current process by default), so
    every server and engine below it goes away too.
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
    """Run ``callback`` when the console window closes.

    Windows terminates a console process about five seconds after
    ``CTRL_CLOSE_EVENT``.  The callback stops the services this server owns,
    then the process exits; the timeout leaves room for the console to close.
    A callback that blocks is followed by a forced tree kill, so a stuck
    service cannot keep the Python server or its engines alive.
    Ctrl+C and Ctrl+Break keep their normal Python handling.
    """
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handler(event: int) -> bool:
        if event not in {
            _CTRL_CLOSE_EVENT,
            _CTRL_LOGOFF_EVENT,
            _CTRL_SHUTDOWN_EVENT,
        }:
            return False
        run_cleanup_with_fallback(callback, timeout)
        os._exit(0)

    global _console_handler
    _console_handler = handler_type(handler)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetConsoleCtrlHandler.argtypes = (handler_type, wintypes.BOOL)
    kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL
    return bool(kernel32.SetConsoleCtrlHandler(_console_handler, True))
