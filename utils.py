import hashlib
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.request import ProxyHandler, build_opener, urlopen

from config import (
    PROXIES,
    PROXY_AUTO,
    PROXY_POOL_TTL_SECONDS,
    PROXY_SOURCES,
    PROXY_VALIDATE_TIMEOUT,
    PROXY_VALIDATE_URL,
    get_ffmpeg_binary_folder,
    get_ffmpeg_fallback_dirs,
)


# Cache FFmpeg detection: these functions are called for each page render and
# download (shutil.which scans PATH, so repeating it is expensive).
@lru_cache(maxsize=1)
def _resolve_ffmpeg_dir() -> str | None:
    """Return the FFmpeg fallback path, or None if no fallback is available."""
    system_ffmpeg = shutil.which("ffmpeg")
    system_ffprobe = shutil.which("ffprobe")
    if system_ffmpeg and system_ffprobe:
        return None

    bin_folder = get_ffmpeg_binary_folder()
    if (bin_folder / "ffmpeg.exe").is_file() and (bin_folder / "ffprobe.exe").is_file():
        return str(bin_folder)

    for path in get_ffmpeg_fallback_dirs():
        if (path / "ffmpeg.exe").exists() and (path / "ffprobe.exe").exists():
            return str(path)

    return None
@lru_cache(maxsize=1)
def has_ffmpeg() -> bool:
    """Check whether FFmpeg and FFprobe are available."""
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    return _resolve_ffmpeg_dir() is not None


def clear_ffmpeg_cache() -> None:
    _resolve_ffmpeg_dir.cache_clear()
    has_ffmpeg.cache_clear()
    _ffmpeg_executable.cache_clear()


@lru_cache(maxsize=1)
def _ffmpeg_executable() -> str | None:
    """Return the FFmpeg command, or None when no copy is available."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    folder = _resolve_ffmpeg_dir()
    if not folder:
        return None
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = Path(folder) / name
        if candidate.is_file():
            return str(candidate)
    return None


def local_thumbnail(source: Path, cache_dir: Path, timeout: float = 20.0) -> Path | None:
    """Return a cached JPEG preview for a local media file.

    Video files give their first frame.  Audio files give their embedded album
    art when they carry one; a track without art returns None, so the page
    shows its music placeholder instead of a broken image.
    """
    try:
        stat = source.stat()
    except OSError:
        return None
    key = hashlib.sha1(
        f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")
    ).hexdigest()[:20]
    target = cache_dir / f"{key}.jpg"
    if target.is_file():
        return target
    # A file with no cover must not start FFmpeg again on every page load.
    missing = cache_dir / f"{key}.none"
    if missing.is_file():
        return None
    ffmpeg = _ffmpeg_executable()
    if ffmpeg is None:
        return None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    temporary = cache_dir / f"{key}.tmp.jpg"
    command = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-vf",
        "scale=320:-2",
        "-q:v",
        "4",
        str(temporary),
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        temporary.unlink(missing_ok=True)
        return None
    if completed.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
        temporary.unlink(missing_ok=True)
        try:
            missing.write_text("no cover", encoding="ascii")
        except OSError:
            pass
        return None
    try:
        temporary.replace(target)
    except OSError:
        temporary.unlink(missing_ok=True)
        return None
    return target


def is_http_url(value: str) -> bool:
    """Check whether a string is an HTTP(S) URL."""
    return value.startswith("http://") or value.startswith("https://")

def yt_dlp_runtime_options(include_browser_cookies: bool = False) -> dict[str, Any]:
    """Configure the JavaScript runtime, EJS solver, and browser cookies."""
    options: dict[str, Any] = {"remote_components": ["ejs:github"]}
    if include_browser_cookies:
        options["cookiesfrombrowser"] = ("chrome",)
    node_path = shutil.which("node")
    if not node_path:
        # configure_runtime_paths() stores the bundled Node path explicitly:
        # yt-dlp needs it even when the inherited PATH was sanitized by a
        # launcher or another parent process.
        configured_node = os.environ.get("PLAYWRIGHT_NODEJS_PATH", "").strip()
        if configured_node and Path(configured_node).is_file():
            node_path = configured_node
    if node_path:
        options["js_runtimes"] = {"node": {"path": node_path}}
    return options

def find_chrome_binary() -> Path | None:
    """Return the Chrome executable path, or None if Chrome is not installed."""
    candidates: list[Path] = []
    if os.name == "nt":
        program_files = [os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                         os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")]
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        for base in program_files:
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
        if local_appdata:
            candidates.append(Path(local_appdata) / "Google" / "Chrome" / "Application" / "chrome.exe")
    else:
        candidates.append(Path("/usr/bin/google-chrome"))
        candidates.append(Path("/usr/bin/chromium-browser"))
        candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))

    for path in candidates:
        if path.exists():
            return path
    return None


# ── Parallel connection tiers ────────────────────────────────────────────────
# The tier is the total socket budget for the line: it feeds yt-dlp's native
# HLS/DASH fragment threads and aria2c splits, and simultaneous transfers
# share it (see ``split_connection_tier``).  A plain HTTP file still uses one
# socket per stream, so the tier cannot push that transfer above the line.
# Two sockets below 3 Mbps, four from 3 to 12 Mbps, then more on faster links;
# the CPU only caps the result.
_CONNECTION_TIERS = (2, 4, 6, 8, 12, 16)


def pick_connection_tier(cores: int, speed_mbps: float) -> int:
    """Choose the total socket budget for the measured line.

    The socket count grows in steps with the measured link and is bounded by
    the number of logical cores, so a fast machine on a slow line no longer
    opens sockets that queue behind each other.
    """
    if cores <= 2:
        cpu_cap = 2
    elif cores <= 4:
        cpu_cap = 4
    elif cores <= 8:
        cpu_cap = 8
    elif cores <= 16:
        cpu_cap = 12
    else:
        cpu_cap = 16

    if speed_mbps <= 0:
        # Unknown speed: stay conservative instead of saturating the line.
        return min(cpu_cap, 8)
    if speed_mbps < 3:
        net_connections = 2
    elif speed_mbps < 12:
        net_connections = 4
    elif speed_mbps < 30:
        net_connections = 6
    elif speed_mbps < 80:
        net_connections = 8
    elif speed_mbps < 200:
        net_connections = 12
    else:
        net_connections = 16
    return max(1, min(cpu_cap, net_connections))


def split_connection_tier(tier: int, transfers: int) -> int:
    """Share the line's socket budget between transfers that run together.

    Two downloads on a 4 Mbps line must not open eight sockets: each gets half
    of the tier.  One socket is the floor, because every transfer needs at
    least one connection.
    """
    try:
        total = max(1, int(tier))
        share = max(1, int(transfers))
    except (TypeError, ValueError):
        return 1
    return max(1, total // share)


# ── Proxy pool (free, validated on demand) ───────────────────────────────────
_proxy_lock = threading.RLock()
_proxy_pool: list[str] = []
_proxy_fetched_at = 0.0


def _fetch_free_proxies(limit: int = 60) -> list[str]:
    """Fetch free public proxies from known sources."""
    found: list[str] = []
    seen: set[str] = set()
    for source in PROXY_SOURCES:
        try:
            with urlopen(source, timeout=PROXY_VALIDATE_TIMEOUT) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            continue
        for line in text.splitlines():
            candidate = line.strip()
            if not candidate or ":" not in candidate or candidate in seen:
                continue
            seen.add(candidate)
            found.append(f"http://{candidate}")
            if len(found) >= limit:
                return found
    return found


def _validate_proxy(proxy: str) -> bool:
    """Check whether a proxy responds to a lightweight HTTP request."""
    try:
        opener = build_opener(ProxyHandler({"http": proxy, "https": proxy}))
        with opener.open(PROXY_VALIDATE_URL, timeout=PROXY_VALIDATE_TIMEOUT) as resp:
            return resp.status < 400
    except Exception:
        return False


def _refresh_proxy_pool() -> list[str]:
    """Rebuild the pool, validate proxies in parallel, and cache the results."""
    global _proxy_pool, _proxy_fetched_at
    candidates = _fetch_free_proxies()
    if not candidates:
        _proxy_pool, _proxy_fetched_at = [], time.time()
        return []
    workers = min(24, max(4, len(candidates)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_validate_proxy, candidates))
    _proxy_pool = [proxy for proxy, ok in zip(candidates, results) if ok]
    _proxy_fetched_at = time.time()
    return _proxy_pool


def get_active_proxies() -> list[str]:
    """Return usable proxies: the manual config.PROXIES list, then the validated pool.

    Return an empty list if no proxy is configured or enabled; traffic then
    continues directly with no behavior change.
    """
    if PROXIES:
        return list(PROXIES)
    if not PROXY_AUTO:
        return []
    with _proxy_lock:
        fresh = (time.time() - _proxy_fetched_at) < PROXY_POOL_TTL_SECONDS
        if _proxy_pool and fresh:
            return list(_proxy_pool)
        return list(_refresh_proxy_pool())


def pick_proxy() -> str | None:
    """Return the first active proxy, or None when using direct access."""
    proxies = get_active_proxies()
    return proxies[0] if proxies else None


__all__ = [
    "_resolve_ffmpeg_dir",
    "find_chrome_binary",
    "get_active_proxies",
    "has_ffmpeg",
    "is_http_url",
    "pick_connection_tier",
    "pick_proxy",
    "split_connection_tier",
    "yt_dlp_runtime_options",
]
