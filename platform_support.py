"""Android platform helpers for the DowFlow Android app.

DowFlow runs inside the Android app (embedded Python).  The app passes its
data folder and the default download folder through environment variables.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRUTHY = {"1", "true", "yes", "on"}


def is_android() -> bool:
    """True inside the Android app (or when ``DOWFLOW_ANDROID=1`` is set)."""
    return os.environ.get("DOWFLOW_ANDROID", "").strip().lower() in _TRUTHY


def android_download_root() -> Path:
    """Default download root on Android: the shared Download folder.

    The app passes the folder it can use (shared ``Download`` once storage
    access is granted, its own Download folder otherwise) with
    ``DOWFLOW_DEFAULT_DOWNLOAD_ROOT``.
    """
    configured = os.environ.get("DOWFLOW_DEFAULT_DOWNLOAD_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / "Download"


def set_default_download_root(path: str | Path) -> Path:
    """Change the default download root while the app runs."""
    root = Path(path).expanduser()
    os.environ["DOWFLOW_DEFAULT_DOWNLOAD_ROOT"] = str(root)
    return root


def default_download_root() -> Path:
    """Default download root of the Android edition."""
    return android_download_root()
