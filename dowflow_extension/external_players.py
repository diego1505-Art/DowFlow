"""Safe VLC/MPV launching for resolved Debrid links.

This adapts the useful external-player feature of Stremio Enhanced without its
privileged plugin bridge.  The addon process only launches a known player
binary with one validated HTTP(S) URL; it never accepts a command line, shell
fragment, custom executable path or subtitle script from the browser.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

PLAYERS = ("vlc", "mpv")


class ExternalPlayerError(ValueError):
    """A player is missing or the requested URL is not safe to launch."""


def _env_override(player: str) -> str:
    value = os.environ.get(f"DOWFLOW_{player.upper()}_PATH", "").strip()
    if not value:
        return ""
    candidate = Path(value).expanduser()
    return str(candidate) if candidate.is_file() else ""


def _candidates(player: str) -> list[str]:
    if sys.platform == "win32":
        if player == "vlc":
            return [
                r"C:\Program Files\VideoLAN\VLC\vlc.exe",
                r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
            ]
        return [
            r"C:\Program Files\mpv\mpv.exe",
            r"C:\Program Files (x86)\mpv\mpv.exe",
        ]
    if sys.platform == "darwin":
        if player == "vlc":
            return ["/Applications/VLC.app/Contents/MacOS/VLC"]
        return ["/usr/local/bin/mpv", "/opt/homebrew/bin/mpv"]
    if player == "vlc":
        return ["/usr/bin/vlc", "/snap/bin/vlc"]
    return ["/usr/bin/mpv", "/usr/local/bin/mpv"]


def find_player(player: str) -> str | None:
    name = str(player or "").strip().lower()
    if name not in PLAYERS:
        return None
    override = _env_override(name)
    if override:
        return override
    for candidate in _candidates(name):
        if Path(candidate).is_file():
            return candidate
    located = shutil.which(name)
    return located if located else None


def available_players() -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for name in PLAYERS:
        path = find_player(name)
        result[name] = {"available": bool(path), "path": path}
    return result


def validate_stream_url(url: object) -> str:
    if not isinstance(url, str):
        raise ExternalPlayerError("stream URL required")
    candidate = url.strip()
    if not candidate or len(candidate) > 8_192:
        raise ExternalPlayerError("invalid stream URL")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate):
        raise ExternalPlayerError("invalid stream URL")
    try:
        parsed = urlsplit(candidate)
    except ValueError as exc:
        raise ExternalPlayerError("invalid stream URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ExternalPlayerError("only HTTP(S) stream URLs can be opened")
    if parsed.username or parsed.password:
        raise ExternalPlayerError("credentials in stream URLs are not allowed")
    return candidate


def launch_external_player(player: str, url: object) -> dict[str, object]:
    name = str(player or "").strip().lower()
    if name not in PLAYERS:
        raise ExternalPlayerError("unsupported player")
    stream_url = validate_stream_url(url)
    executable = find_player(name)
    if not executable:
        raise ExternalPlayerError(
            f"{name.upper()} is not installed. Install it or set "
            f"DOWFLOW_{name.upper()}_PATH to its executable."
        )
    options = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name != "nt":
        options["start_new_session"] = True
    try:
        subprocess.Popen([executable, stream_url], **options)
    except OSError as exc:
        raise ExternalPlayerError(f"{name.upper()} could not start: {exc}") from exc
    return {"success": True, "player": name}


__all__ = [
    "ExternalPlayerError",
    "PLAYERS",
    "available_players",
    "find_player",
    "launch_external_player",
    "validate_stream_url",
]
