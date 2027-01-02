"""Android platform helpers for the DowFlow Android edition.

DowFlow runs on Android in two ways:

* inside the APK (embedded Python): the app passes its data folder, the
  default download folder and the bundled tools through environment variables;
* in Termux (from source, no APK): Termux variables mark the phone and the
  default download folder is the phone's shared ``Download`` folder.

``DOWFLOW_ANDROID=1`` marks an Android run explicitly.
"""

from __future__ import annotations

import os
from pathlib import Path

_TRUTHY = {"1", "true", "yes", "on"}


def _in_termux() -> bool:
    """True when the process runs inside Termux."""
    if os.environ.get("TERMUX_VERSION", "").strip():
        return True
    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix and Path(prefix).is_dir()


def is_android() -> bool:
    """True inside the Android app, in Termux, or with ``DOWFLOW_ANDROID=1``."""
    return (
        os.environ.get("DOWFLOW_ANDROID", "").strip().lower() in _TRUTHY
        or _in_termux()
    )


def _termux_download_root(home: Path) -> Path:
    """Shared ``Download`` folder once ``termux-setup-storage`` has run.

    Termux exposes the phone storage under ``~/storage``.  Without storage
    access the downloads stay in Termux's home folder so they still work.
    """
    storage = home / "storage"
    for candidate in (
        storage / "downloads",
        storage / "shared" / "Download",
    ):
        if candidate.is_dir():
            return candidate
    if (storage / "shared").is_dir():
        return storage / "shared" / "Download"
    return home / "Download"


def android_download_root() -> Path:
    """Default download root on Android.

    The APK passes the folder it can use (shared ``Download`` once storage
    access is granted, its own Download folder otherwise) with
    ``DOWFLOW_DEFAULT_DOWNLOAD_ROOT``.  In Termux, the phone's shared
    ``Download`` folder is used once storage access is granted.
    """
    configured = os.environ.get("DOWFLOW_DEFAULT_DOWNLOAD_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    if _in_termux():
        return _termux_download_root(Path.home())
    return Path.home() / "Download"


def set_default_download_root(path: str | Path) -> Path:
    """Change the default download root while the app runs."""
    root = Path(path).expanduser()
    os.environ["DOWFLOW_DEFAULT_DOWNLOAD_ROOT"] = str(root)
    return root


def default_download_root() -> Path:
    """Default download root of the Android edition."""
    return android_download_root()
