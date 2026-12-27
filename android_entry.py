"""Entry point used by the DowFlow Android app (Chaquopy).

The APK embeds Python, Flask, yt-dlp, FFmpeg and QuickJS.  ``MainActivity``
calls :func:`start` once; this function prepares the app folders, starts the
local server in a background thread and returns immediately.
"""

from __future__ import annotations

import os
import threading
import traceback
from pathlib import Path

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
_started = False
_error = ""
_lock = threading.Lock()


def _log(message: str) -> None:
    print(f"[DowFlow] {message}", flush=True)


def start(
    port: int = DEFAULT_PORT,
    data_dir: str = "",
    download_root: str = "",
    ffmpeg: str = "",
    ffprobe: str = "",
    quickjs: str = "",
) -> str:
    """Start the embedded DowFlow server and return its state."""
    global _started, _error
    with _lock:
        if _started:
            return "running"
        try:
            environment = {
                "DOWFLOW_ANDROID": "1",
                "DOWFLOW_EMBEDDED": "1",
                "DOWFLOW_HOST": HOST,
                "DOWFLOW_PORT": str(int(port or DEFAULT_PORT)),
                "PYTHONUNBUFFERED": "1",
            }
            if data_dir:
                Path(data_dir).mkdir(parents=True, exist_ok=True)
                environment["DOWFLOW_DATA_DIR"] = str(data_dir)
            if download_root:
                environment["DOWFLOW_DEFAULT_DOWNLOAD_ROOT"] = str(download_root)
            if ffmpeg:
                environment["DOWFLOW_FFMPEG"] = str(ffmpeg)
            if ffprobe:
                environment["DOWFLOW_FFPROBE"] = str(ffprobe)
            if quickjs:
                environment["DOWFLOW_QUICKJS"] = str(quickjs)
            os.environ.update(environment)

            # Import after the environment is ready: config reads it once.
            import app as app_module

            threading.Thread(
                target=app_module.run_embedded,
                name="dowflow-server",
                daemon=True,
            ).start()
            _started = True
            _error = ""
            _log(
                "server starting at http://%s:%s"
                % (environment["DOWFLOW_HOST"], environment["DOWFLOW_PORT"])
            )
            return "ok"
        except Exception as exc:  # pragma: no cover - Android runtime path
            _error = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
            return _error


def get_error() -> str:
    """Return the last start error, or an empty string."""
    return _error


def set_download_root(path: str) -> bool:
    """Change the default download folder while the server runs."""
    try:
        import config
        from platform_support import set_default_download_root

        root = set_default_download_root(path)
        config.DOWNLOAD_FOLDER = root
        return True
    except Exception:  # pragma: no cover - Android runtime path
        traceback.print_exc()
        return False
