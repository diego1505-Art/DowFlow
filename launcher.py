"""DowFlow Android launcher (Termux).

Creates the project virtual environment when needed, installs the Python
requirements, starts the Flask server on 127.0.0.1:8765 and opens the phone
browser.  The Android APK in ``dist/`` connects to the same server.
"""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from platform_support import open_in_browser

APP_VERSION = "V16 Android"
VENV_FLAG = "DOWFLOW_ANDROID_VENV"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEPS_FLAG = "deps_ok.flag"


def project_root() -> Path:
    return Path(__file__).resolve().parent


def _write(text: str = "") -> None:
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


def _log(message: str) -> None:
    _write(message)


def _venv_python(root: Path) -> Path | None:
    candidate = root / ".venv" / "bin" / "python"
    return candidate if candidate.is_file() else None


def _restart_inside_venv(root: Path) -> int | None:
    """Re-run this launcher with the project interpreter so imports resolve."""
    if os.environ.get(VENV_FLAG) == "1":
        return None
    python = _venv_python(root)
    if python is None:
        _log("[SETUP] Creating the virtual environment (first launch)...")
        created = subprocess.run(
            [sys.executable, "-m", "venv", str(root / ".venv")],
            cwd=str(root),
            check=False,
        )
        if created.returncode != 0:
            _log("[ERROR] Could not create .venv. Install Python with 'pkg install python' and retry.")
            return 1
        python = _venv_python(root)
    if python is None:
        _log("[ERROR] The virtual environment is incomplete (.venv/bin/python missing).")
        return 1
    if Path(sys.executable).resolve() == python.resolve():
        return None
    environment = os.environ.copy()
    environment[VENV_FLAG] = "1"
    try:
        completed = subprocess.run(
            [str(python), str(Path(__file__).resolve()), *sys.argv[1:]],
            cwd=str(root),
            env=environment,
            check=False,
        )
    except OSError as error:
        _log(f"[ERROR] Could not restart inside the virtual environment: {error}")
        return 1
    return completed.returncode


def _requirements_fingerprint(root: Path) -> str:
    try:
        return hashlib.sha256((root / "requirements.txt").read_bytes()).hexdigest()
    except OSError:
        return ""


def _ensure_dependencies(root: Path) -> bool:
    """Install the Android requirements when requirements.txt changed."""
    flag = root / ".venv" / DEPS_FLAG
    fingerprint = _requirements_fingerprint(root)
    try:
        if flag.read_text(encoding="utf-8").strip() == fingerprint:
            return True
    except OSError:
        pass
    _log("[SETUP] Installing Python dependencies...")
    installed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-q",
            "-r",
            "requirements.txt",
        ],
        cwd=str(root),
        check=False,
    )
    if installed.returncode != 0:
        _log("[WARNING] Python dependencies could not be installed. DowFlow will try to start anyway.")
        return False
    try:
        flag.write_text(fingerprint, encoding="utf-8")
    except OSError:
        pass
    return True


def _port_is_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def _stop_server(process: subprocess.Popen | None, timeout: float = 5.0) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main() -> int:
    root = project_root()
    _write("")
    _write(f" DOWFLOW {APP_VERSION}")
    _write("=" * 42)

    environment_code = _restart_inside_venv(root)
    if environment_code is not None:
        return environment_code
    _ensure_dependencies(root)

    port = int(os.environ.get("DOWFLOW_PORT", str(DEFAULT_PORT)))
    url = f"http://{HOST}:{port}"
    if _port_is_open(HOST, port):
        _log(f"[OK] DowFlow is already running at {url}")
        open_in_browser(url)
        return 0

    environment = os.environ.copy()
    environment.update(
        {
            "DOWFLOW_ANDROID": "1",
            "DOWFLOW_HOST": HOST,
            "DOWFLOW_PORT": str(port),
            "DOWFLOW_PARENT_PID": str(os.getpid()),
            "PYTHONUNBUFFERED": "1",
        }
    )
    try:
        process = subprocess.Popen(
            [sys.executable, str(root / "app.py")],
            cwd=str(root),
            env=environment,
        )
    except OSError as error:
        _log(f"[ERROR] Could not start the DowFlow server: {error}")
        return 1

    deadline = time.monotonic() + 60.0
    while not _port_is_open(HOST, port):
        if process.poll() is not None:
            _log(f"[ERROR] The server stopped during startup (code {process.returncode}).")
            return 1
        if time.monotonic() >= deadline:
            _log("[ERROR] The server did not respond in time.")
            _stop_server(process)
            return 1
        time.sleep(0.2)

    _log(f"[OK] DowFlow is running at {url}")
    _log("[INFO] Keep Termux open: closing it stops the server.")
    _log("[INFO] Open the DowFlow Android app or the phone browser.")
    _log("")
    open_in_browser(url)

    try:
        while process.poll() is None:
            time.sleep(0.5)
    except KeyboardInterrupt:
        _log("")
        _log("[INFO] DowFlow stopped.")
        _stop_server(process)
        return 0
    code = process.returncode or 0
    if code:
        _log(f"[ERROR] The DowFlow server stopped unexpectedly (code {code}).")
    else:
        _log("[INFO] The DowFlow server stopped.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
