"""Platform details for the Windows desktop and Android (Termux) runs.

DowFlow keeps one code base for both targets.  Windows runs the full desktop
application with its native window.  Android runs the same Flask and local
server in Termux, without the desktop webview, the Tk folder picker or
Playwright Chromium: the APK in ``dist/`` shows the pages in a WebView.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

_TRUTHY = {"1", "true", "yes", "on"}


def is_android() -> bool:
    """True inside Termux, or when ``DOWFLOW_ANDROID=1`` is set explicitly."""
    if os.environ.get("DOWFLOW_ANDROID", "").strip().lower() in _TRUTHY:
        return True
    if os.environ.get("TERMUX_VERSION", "").strip():
        return True
    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix and Path(prefix).is_dir()


def is_windows() -> bool:
    return sys.platform == "win32"


def android_download_root(home: Path | None = None) -> Path:
    """Media root on Android: shared storage once ``termux-setup-storage`` ran.

    Termux exposes the phone storage under ``~/storage``.  The public
    ``Download`` folder keeps the files visible in the gallery and in the
    Files app, like ``%USERPROFILE%\\Downloads`` on Windows.
    """
    base = home or Path.home()
    for candidate in (
        base / "storage" / "downloads",
        base / "storage" / "shared" / "Download",
        base / "Download",
    ):
        if candidate.is_dir():
            return candidate
    shared = base / "storage" / "shared"
    if shared.is_dir():
        return shared / "Download"
    # Storage access not granted yet: stay inside Termux's home folder so
    # downloads still work.
    return base / "Download"


def default_download_root() -> Path:
    """Default download root for the current platform."""
    if is_android():
        return android_download_root()
    return Path.home() / "Downloads"


def open_in_browser(url: str) -> bool:
    """Open ``url`` in the device browser, best effort, without blocking."""
    options = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if is_android():
        commands = [["termux-open-url", url]]
        if shutil.which("am"):
            commands.append(
                [
                    "am",
                    "start",
                    "-a",
                    "android.intent.action.VIEW",
                    "-d",
                    url,
                ]
            )
        for command in commands:
            if shutil.which(command[0]) is None:
                continue
            try:
                subprocess.Popen(command, **options)
                return True
            except OSError:
                continue
        return False
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False
