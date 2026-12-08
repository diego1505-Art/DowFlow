import os
import shutil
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
# Connections are useful only while the line still has room: splitting a file
# across eight sockets on a 3 Mbps link made downloads slower and tripped
# YouTube's per-IP throttling.  The tier now follows the measured bandwidth and
# uses the CPU only as an upper bound.
_CONNECTION_TIERS = (2, 4, 6, 8, 12, 16)


def pick_connection_tier(cores: int, speed_mbps: float) -> int:
    """Choose how many parallel connections one transfer may open.

    The value is bounded by the measured link (about one connection per
    2-4 Mbps) and by the number of logical cores, so a fast machine on a slow
    line no longer opens 8-128 sockets that queue behind each other.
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
    if speed_mbps < 5:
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
    "yt_dlp_runtime_options",
]
