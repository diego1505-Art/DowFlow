"""Start the local Stremio stack behind DowFlow's Movies / Series entry.

The Movies / Series app is the user's Stremio fork: the built web app served
locally (the webpack dev server only when no fresh bundle exists), Comet as the
local stream addon and Stremio's Streaming Server doing the torrent to HLS
playback. DowFlow only starts the services it
needs to open, exactly like the Music entry starts Liner.

The Streaming Server ships its own FFprobe build that cannot load its FFmpeg
DLLs on its own (Windows STATUS_DLL_NOT_FOUND). The Stremio Desktop folder has
a working FFmpeg/FFprobe plus the matching DLLs, so we hand those binaries to
the service through ``FFPROBE_BIN``/``FFMPEG_BIN`` and put their folder on
``PATH`` before starting it.  The WinGet package of the service is a zip that
ships ffmpeg.exe/ffprobe.exe without any of those DLLs: when no Stremio
Desktop is installed, DowFlow downloads the missing libraries once into its
own data folder and gives the server that copy.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import console_progress
from config import BASE_DIR, IS_FROZEN, SOURCE_DIR, SUBPROCESS_CREATION_FLAGS, get_bin_folder
from film_tooling import STREMIO_PATCH_STAMP
from film_tooling import child_environment as _child_environment
from film_tooling import pnpm_command as _pnpm_command
from film_tooling import pnpm_version_problem as _pnpm_version_problem
from logger import get_logger

log = get_logger("film")

STREMIO_REPO = "https://github.com/Stremio/stremio-web.git"
COMET_REPO = "https://github.com/g0ldyy/comet.git"

STREMIO_WEB_PORT = 8080
# The local server listens on IPv4 only, while Windows resolves "localhost"
# to ::1 first: the same address is used to probe and to open the page, or the
# frame would hit IPv6 and wait for nothing.
STREMIO_WEB_URL = f"http://127.0.0.1:{STREMIO_WEB_PORT}"
STREMIO_WEB_PROBE = STREMIO_WEB_URL
# The address the UI opens.  In central mode it points at the local server's
# /stremio mount; the standalone port remains the probe target above.
STREMIO_PUBLIC_URL = os.environ.get(
    "DOWFLOW_STREMIO_PUBLIC_URL", STREMIO_WEB_URL
).rstrip("/")
# In central mode the addon and Stremio Web run inside the local server, so
# ensure_stack() must not start their standalone ports again.
def _central_mode() -> bool:
    return os.environ.get("DOWFLOW_CENTRAL_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _stremio_public_url() -> str:
    return os.environ.get("DOWFLOW_STREMIO_PUBLIC_URL", STREMIO_PUBLIC_URL).rstrip("/")


def _streaming_public_url() -> str:
    """Streaming Server URL exposed to the Stremio player.

    In central mode the player must use the central origin, so its HLS and
    WebSocket calls stay on 8765.  The standalone stack keeps the historical
    direct URL as an explicit rollback.
    """
    if _central_mode():
        parsed = urlsplit(_stremio_public_url())
        if parsed.scheme and parsed.netloc:
            # The player appends "/<infoHash>/<fileIdx>" to this value, so a
            # trailing slash produces "streaming-server//<hash>" and the
            # request never reaches the server.
            return f"{parsed.scheme}://{parsed.netloc}/streaming-server"
    return "http://127.0.0.1:11470/"


# Serves films/stremio-web/build in about a second, where the dev server
# recompiles the whole app for half a minute on every launch.
FILM_WEB_SERVER = BASE_DIR / "film_web_server.py"
STREAMING_SERVER_URL = "http://127.0.0.1:11470"
STREAMING_SERVER_SETTINGS = f"{STREAMING_SERVER_URL}/settings"
COMET_MANIFEST = "http://127.0.0.1:8000/manifest.json"
# DowFlow Extension is the single Stremio addon entry. Comet remains the
# torrent engine behind it, in its own GPL process.
EXTENSION_PORT = 8090
EXTENSION_MANIFEST = f"http://127.0.0.1:{EXTENSION_PORT}/manifest.json"
EXTENSION_ROOT = Path(__file__).resolve().parent

# A Comet process that was left behind can still be starting, so it gets a
# short grace period to answer before DowFlow looks at it more closely.
COMET_RESTART_GRACE = 8.0
# The Streaming Server is busier while a cold torrent opens or a track is
# converted, and it can miss the short /settings probe.  It gets this long to
# answer before DowFlow replaces it: killing it drops every open torrent and
# HLS conversion, and the player starts the same download again in a loop.
STREAMING_RESTART_GRACE = 8.0
# Comet migrates its SQLite database on startup and answers nothing while it
# does. Killing a process that young can leave the database half-migrated, so
# only one that has been alive this long without answering is considered wedged.
COMET_STARTUP_WINDOW = 60 * 10.0
# How long a stuck Comet has to close on its own before it is forced.
COMET_STOP_TIMEOUT = 15.0

# The Streaming Server keeps a single transcoder per track type by default: as
# soon as the second audio track of a release is opened, the first one is
# destroyed, even while its playlist is still initializing. The HLS player then
# receives a broken audio playlist and shows "Error occurred when decoding".
# Keeping the audio tracks of a release alive removes that race; audio encoding
# costs a fraction of the video track.
STREAMING_TUNING = {
    # Both tracks of the HLS converter (video and audio) must stay alive; with
    # the default of 1 the server drops the previous track whenever another one
    # starts, which showed up as missing or delayed audio.
    "transcodeTrackConcurrency": 2,
    # The server derives the H.264 output bitrate from the source bitrate, so a
    # 4K remux produced a 50-100 Mbps HLS stream: the torrent could not feed it
    # and the browser buffered enormous segments until playback stalled or
    # failed. 10 Mbps is good 1080p quality and lets the download keep up.
    "transcodeMaxBitRate": 10_000_000,
    # Stremio caps the torrent engine at ~2.5 MB/s, below the bitrate of many
    # high-quality sources. Raise the cap so a 1080p remux or a 4K source can
    # be read at real time; the cap still bounds the torrent, not the link.
    # 8 MiB/s soft and 12 MiB/s hard feed a 10 Mbps HLS stream with room to
    # probe, without making the server and the disk work flat out: a starved
    # server stops answering its own /settings probe while a torrent opens.
    "btDownloadSpeedSoftLimit": 8_388_608,
    "btDownloadSpeedHardLimit": 12_582_912,
    # Slightly more peer connections than the default: a cold torrent finds
    # its first fast seeders sooner, without a connection storm.
    "btMaxConnections": 60,
}

# Torrent cache of the Streaming Server: entries unused for this long, and
# whatever exceeds the ceiling, are dropped when the server is not running.
CACHE_IDLE_DAYS = 14
CACHE_MAX_BYTES = 8 * 1024 * 1024 * 1024

_PROCESSES: dict[str, subprocess.Popen] = {}
# Services started by DowFlow are recorded on disk so a launch that ended
# without a clean shutdown can still be cleaned up on the next start.
_STATE_FILE = BASE_DIR / "logs" / "film-services.json"
_STATE_LOCK = threading.Lock()
# The Films page and the central Stremio mount can both request the stack at
# the same time: serialize the probes and starts so Comet is spawned once.
_STACK_START_LOCK = threading.Lock()
_COMET_START_LOCK = threading.Lock()

# Empty values of JSON-decoded settings in Comet's .env-sample crash
# pydantic-settings before the server binds its port.
_COMET_JSON_ENV_DEFAULTS = {
    "DATABASE_READ_REPLICA_URLS": "[]",
    "SCRAPER_TIMEOUT_OVERRIDES": "{}",
    "INDEXER_MANAGER_INDEXERS": "[]",
    "INDEXER_LANGUAGES": "[]",
    "JACKETT_INDEXERS": "[]",
    "PROWLARR_INDEXERS": "[]",
    "COMETNET_BOOTSTRAP_NODES": "[]",
    "COMETNET_MANUAL_PEERS": "[]",
    "COMETNET_TRUSTED_POOLS": "[]",
    "COMETNET_INGEST_POOLS": "[]",
}

# Comet's .env-sample ships every scraper turned off, so a fresh install
# answered every stream request with an empty list and DowFlow Ultimate showed
# no stream at all.  These public indexers need no account or API key; they
# live on different hosts, so one that is unreachable or blocked does not
# silence the others.
_COMET_DEFAULT_SCRAPERS = (
    "SCRAPE_TORRENTIO",
    "SCRAPE_ZILEAN",
    "SCRAPE_STREMTHRU",
)
_COMET_SCRAPER_MODES = frozenset(
    {"true", "1", "yes", "on", "live", "background", "both"}
)
# Comet waits for its slowest scraper and the addon gives Comet 25 s: a scraper
# that never answers must not use the whole budget.
_COMET_DEFAULT_LIVE_TIMEOUT = 15


# ── Locations ────────────────────────────────────────────────────────────────


def _env_directory(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_dir() else None


def stremio_web_dir() -> Path | None:
    """The Stremio clone shipped inside DowFlow, on https://localhost:8080."""
    override = _env_directory("DOWFLOW_STREMIO_WEB_DIR")
    if override is not None:
        return override
    for candidate in (SOURCE_DIR / "films" / "stremio-web", Path.home() / "Desktop" / "stremio-web"):
        if (candidate / "package.json").is_file():
            return candidate
    return None


def _packaged_stremio_bundle() -> bool:
    """True when this build ships the prebuilt Stremio player.

    The installed editions serve ``_internal/stremio/build`` from the central
    server and ship no ``films/`` checkout, so the folder check alone would
    report the player as missing.
    """
    if not IS_FROZEN:
        return False
    bundle = getattr(sys, "_MEIPASS", "")
    if not bundle:
        return False
    return (Path(bundle) / "stremio" / "build" / "index.html").is_file()


def comet_dir() -> Path | None:
    """The Comet clone shipped inside DowFlow, which serves the catalogue.

    An installed edition keeps the copy it downloaded in the writable data
    folder (``BASE_DIR/films/comet``); a source checkout has it in
    ``SOURCE_DIR/films/comet``.
    """
    override = _env_directory("DOWFLOW_COMET_DIR")
    if override is not None:
        return override
    seen: set[Path] = set()
    for candidate in (
        BASE_DIR / "films" / "comet",
        SOURCE_DIR / "films" / "comet",
        Path.home() / "Desktop" / "comet",
    ):
        if candidate in seen:
            continue
        seen.add(candidate)
        if (candidate / "comet" / "main.py").is_file():
            return candidate
    return None


def streaming_server_dir() -> Path | None:
    """The Stremio Service install that provides the Streaming Server.

    The copy pinned inside DowFlow wins over the WinGet install: a package
    update can change server.js, the stats.json shape or the /hlsv2 routes and
    silently break playback, so the version we ship is the one we test with.
    """
    override = _env_directory("DOWFLOW_STREAMING_SERVER_DIR")
    if override is not None:
        return override if (override / "stremio-service.exe").is_file() else None
    pinned = SOURCE_DIR / "films" / "stremio-service"
    if (pinned / "stremio-service.exe").is_file():
        return pinned
    installed = streaming_server_install_dir()
    if installed != pinned and (installed / "stremio-service.exe").is_file():
        return installed
    # WinGet installs Stremio Service as a portable package under Packages
    # (sometimes one folder deeper) or in Program Files; older releases used
    # an Inno Setup installer.  The WinGet link resolves to the real folder.
    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        for folder in sorted(packages.glob("Stremio.StremioService*"), reverse=True):
            candidates.append(folder)
            candidates.extend(sorted(folder.glob("*")))
        link = (
            Path(local_app_data)
            / "Microsoft"
            / "WinGet"
            / "Links"
            / "stremio-service.exe"
        )
        if link.is_file():
            candidates.append(link.resolve().parent)
        candidates.append(Path(local_app_data) / "Programs" / "StremioService")
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(variable, "").strip()
        if base:
            candidates.append(Path(base) / "StremioService")
    for candidate in candidates:
        if (candidate / "stremio-service.exe").is_file():
            return candidate
    return None


def streaming_server_install_dir() -> Path:
    """Folder DowFlow installs the Streaming Server into when it is missing."""
    if IS_FROZEN:
        # An installed edition keeps its binaries in _internal and downloads
        # everything else into its writable data folder.
        return BASE_DIR / "stremio-service"
    return SOURCE_DIR / "films" / "stremio-service"


STREMIO_SERVICE_VERSION = "v0.1.22"
STREMIO_SERVICE_ARCHIVE_URL = (
    "https://github.com/Stremio/stremio-service/releases/download/"
    f"{STREMIO_SERVICE_VERSION}/stremio-service-windows.zip"
)
# Pinned: this archive holds the server.js and executables DowFlow is tested
# with, so an upstream update cannot change the routes playback relies on.
STREMIO_SERVICE_ARCHIVE_SHA256 = (
    "73ce7018149cb152f4066801e53c8d5b8c33d24e31e874d0009208ce8254a4aa"
)
# Files the archive must hold for the service to start.
_STREMIO_SERVICE_FILES = (
    "stremio-service.exe",
    "stremio-runtime.exe",
    "server.js",
    "ffmpeg.exe",
    "ffprobe.exe",
)
_STREAMING_INSTALL_LOCK = threading.Lock()
_STREAMING_INSTALL = {"active": False, "done": 0, "total": 0, "error": ""}
_STREAMING_SERVER_DOWNLOAD_LOCK = threading.Lock()


def streaming_server_install_status() -> dict:
    with _STREAMING_INSTALL_LOCK:
        active = bool(_STREAMING_INSTALL["active"])
        done = int(_STREAMING_INSTALL["done"])
        total = int(_STREAMING_INSTALL["total"])
        error = str(_STREAMING_INSTALL["error"] or "")
    percent = 0 if total <= 0 else min(100, int(done * 100 / total))
    return {"downloading": active, "percent": percent, "error": error}


def _download_streaming_server_archive(archive: Path, progress=None) -> str | None:
    """Download the pinned Streaming Server zip; None on success."""
    request = urllib.request.Request(
        STREMIO_SERVICE_ARCHIVE_URL,
        headers={"User-Agent": "DowFlow/1.0"},
    )
    digest = hashlib.sha256()
    received = 0
    try:
        with urllib.request.urlopen(request, timeout=60.0) as response, archive.open(
            "wb"
        ) as handle:
            header = response.headers.get("Content-Length")
            total = int(header) if header and str(header).isdigit() else 0
            with _STREAMING_INSTALL_LOCK:
                _STREAMING_INSTALL.update(done=0, total=total)
            if progress is not None:
                progress(0, total)
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                handle.write(block)
                digest.update(block)
                received += len(block)
                with _STREAMING_INSTALL_LOCK:
                    _STREAMING_INSTALL["done"] = received
                if progress is not None:
                    progress(received, total)
    except (
        urllib.error.URLError,
        OSError,
        ValueError,
        http.client.HTTPException,
    ) as error:
        log.warning("[film] Stremio Streaming Server could not be downloaded: %s", error)
        return str(error) or "download failed"
    if (
        STREMIO_SERVICE_ARCHIVE_SHA256
        and digest.hexdigest() != STREMIO_SERVICE_ARCHIVE_SHA256.lower()
    ):
        log.warning("[film] Stremio Streaming Server archive checksum mismatch")
        return "checksum mismatch"
    return None


def _extract_streaming_server_archive(archive: Path, destination: Path) -> str | None:
    """Extract the zip into ``destination``; None when every file is there."""
    try:
        base = destination.resolve()
        destination.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                target = (destination / member.filename).resolve()
                if target != base and base not in target.parents:
                    return f"unsafe path in the archive: {member.filename}"
            damaged = bundle.testzip()
            if damaged is not None:
                return f"damaged archive member: {damaged}"
            bundle.extractall(destination)
    except (OSError, zipfile.BadZipFile, ValueError) as error:
        return str(error) or "extraction failed"
    for name in _STREMIO_SERVICE_FILES:
        if not (destination / name).is_file():
            return f"the archive did not contain {name}"
    return None


def install_streaming_server(progress=None) -> str | None:
    """Install the pinned Stremio Streaming Server without asking.

    Movies / Series torrents cannot play without it: it is part of DowFlow's
    requirements, downloaded once when missing (about 31 MB; its FFmpeg DLLs
    are repaired separately).  ``progress`` receives (downloaded, total) byte
    counts.  Returns None on success or when a copy already exists, otherwise
    a short error message.
    """
    with _STREAMING_SERVER_DOWNLOAD_LOCK:
        target = streaming_server_install_dir()
        if (target / "stremio-service.exe").is_file():
            return None
        with _STREAMING_INSTALL_LOCK:
            _STREAMING_INSTALL.update(active=True, done=0, total=0, error="")
        staging = target.with_name(target.name + ".part")
        try:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
            except OSError as error:
                return str(error) or "folder could not be created"
            with tempfile.TemporaryDirectory(
                prefix="dowflow-stremio-service-"
            ) as temporary:
                archive = Path(temporary) / "stremio-service-windows.zip"
                error = _download_streaming_server_archive(archive, progress)
                if error is None:
                    error = _extract_streaming_server_archive(archive, staging)
            if error is not None:
                shutil.rmtree(staging, ignore_errors=True)
                return error
            try:
                if target.exists():
                    shutil.rmtree(target)
                staging.replace(target)
            except OSError as error:
                shutil.rmtree(staging, ignore_errors=True)
                return str(error) or "folder could not be replaced"
            log.info("[film] Stremio Streaming Server installed in %s", target)
            return None
        finally:
            with _STREAMING_INSTALL_LOCK:
                _STREAMING_INSTALL["active"] = False


def _install_streaming_server_worker() -> None:
    error: str | None
    try:
        error = install_streaming_server()
    except Exception as exc:  # never leave the Movies page waiting for ever
        log.error(
            "[film] Stremio Streaming Server install failed: %s", exc, exc_info=True
        )
        error = str(exc) or "installation failed"
    if error:
        with _STREAMING_INSTALL_LOCK:
            _STREAMING_INSTALL["error"] = error
        return
    # The folder exists now: start the server and let the FFmpeg repair hand
    # it working binaries, exactly like on every other start.
    try:
        _start_streaming_server(running=False)
        threading.Thread(target=_apply_streaming_tuning, daemon=True).start()
    except Exception as exc:
        log.error(
            "[film] Streaming Server could not start after install: %s",
            exc,
            exc_info=True,
        )


def _queue_streaming_server_install() -> None:
    """Download the missing Streaming Server in the background, once."""
    if (streaming_server_install_dir() / "stremio-service.exe").is_file():
        return
    with _STREAMING_INSTALL_LOCK:
        if _STREAMING_INSTALL["active"]:
            return
        _STREAMING_INSTALL.update(active=True, done=0, total=0, error="")
    threading.Thread(
        target=_install_streaming_server_worker,
        name="dowflow-stremio-service-install",
        daemon=True,
    ).start()


def stremio_desktop_dir() -> Path | None:
    """The install that carries working FFmpeg binaries.

    The Streaming Server ships an FFmpeg build it cannot load (CSS-01322124
    STATUS_DLL_NOT_FOUND: the av*/sw* DLLs are missing), so we hand it a
    working one through FFPROBE_BIN/FFMPEG_BIN. The copy pinned inside DowFlow
    is preferred so uninstalling Stremio Desktop cannot break playback.
    """
    override = _env_directory("DOWFLOW_STREMIO_DESKTOP_DIR")
    if override is not None:
        return override if (override / "ffprobe.exe").is_file() else None
    pinned = SOURCE_DIR / "films" / "stremio-service" / "ffmpeg"
    if (pinned / "ffprobe.exe").is_file():
        return pinned
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app_data:
        return None
    candidate = Path(local_app_data) / "Programs" / "LNV" / "Stremio-4"
    return candidate if (candidate / "ffprobe.exe").is_file() else None


# ── Probes ───────────────────────────────────────────────────────────────────


def _insecure_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _http_opener(*, insecure: bool = False) -> urllib.request.OpenerDirector:
    # Loopback services must never travel through a system proxy.
    handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
    if insecure:
        handlers.append(urllib.request.HTTPSHandler(context=_insecure_context()))
    return urllib.request.build_opener(*handlers)


def responds(url: str, *, insecure: bool = False, timeout: float = 2.0) -> bool:
    try:
        with _http_opener(insecure=insecure).open(url, timeout=timeout) as response:
            return 200 <= response.status < 400
    except (urllib.error.URLError, OSError, ValueError):
        return False


# ── Processes ────────────────────────────────────────────────────────────────


def _read_state() -> list[dict]:
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and isinstance(item.get("pid"), int)]


def _write_state(entries: list[dict]) -> None:
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = _STATE_FILE.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(entries), encoding="utf-8")
        temporary.replace(_STATE_FILE)
    except OSError as error:
        log.warning("[film] Could not record the services: %s", error)


def _remember(
    name: str,
    pid: int,
    image: str,
    *,
    command: list[str] | None = None,
    identity: dict | None = None,
) -> None:
    entry = {"name": name, "pid": pid, "image": image}
    if command:
        entry["command"] = list(command)
    if identity:
        entry["cmdline"] = list(identity.get("cmdline") or [])
        entry["create_time"] = identity.get("create_time")
        entry["cwd"] = identity.get("cwd") or ""
    with _STATE_LOCK:
        entries = [item for item in _read_state() if item.get("name") != name]
        entries.append(entry)
        _write_state(entries)


def _image_name(pid: int) -> str | None:
    """Image name of a running pid, or None when it is gone (Windows only)."""
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            # tasklist writes the OEM code page, not UTF-8: the default decoder
            # raised on a French Windows and every lookup then said "gone".
            encoding="oem",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    line = (result.stdout or "").strip().splitlines()[0] if (result.stdout or "").strip() else ""
    parts = [part.strip().strip('"') for part in line.split(",")]
    if len(parts) < 2 or parts[1] != str(pid):
        return None
    return parts[0] or None


def _command_line(pid: int) -> str | None:
    """Command line of a live process when psutil is not installed."""
    if os.name != "nt":
        return None
    script = (
        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"
    )
    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    line = (completed.stdout or "").strip()
    return line or None


def _pid_alive(pid: int) -> bool:
    """True when the pid still exists, without treating a timeout as gone."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes

    process_query_limited_information = 0x1000
    error_access_denied = 5
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return ctypes.get_last_error() == error_access_denied
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return True
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _process_identity(pid: int) -> dict | None:
    """Image, command line and start time used as proof before a stop."""
    try:
        import psutil  # type: ignore
    except Exception:
        psutil = None
    if psutil is not None:
        try:
            process = psutil.Process(pid)
            return {
                "image": process.name(),
                "cmdline": tuple(process.cmdline()),
                "create_time": float(process.create_time()),
                "cwd": str(process.cwd()),
            }
        except Exception:
            pass
    # psutil is optional at runtime.  A normal install still has to stop a
    # service recorded by a previous launch, so the image name is the proof
    # available there.  The state file is private to DowFlow.
    image = _image_name(pid)
    if not image:
        return None
    command_line = _command_line(pid)
    return {
        "image": image,
        "cmdline": (command_line,) if command_line else (),
        "create_time": None,
        "cwd": "",
    }


def _state_identity_matches(entry: dict, identity: dict | None) -> bool:
    """Never stop a recorded PID unless it is still the same process."""
    if not identity:
        return False
    expected_image = str(entry.get("image") or "")
    actual_image = str(identity.get("image") or "")
    if expected_image and expected_image.casefold() != actual_image.casefold():
        return False
    if not identity.get("cmdline"):
        # Without a command line, a shared interpreter image cannot prove
        # identity; the unique service images can.
        if expected_image.casefold() in _SHARED_IMAGES:
            return False
        return bool(expected_image and actual_image)
    expected_create = entry.get("create_time")
    if expected_create is not None and identity.get("create_time") is not None:
        try:
            if abs(float(expected_create) - float(identity["create_time"])) > 5.0:
                return False
        except (TypeError, ValueError):
            return False
    expected_command = entry.get("cmdline") or entry.get("command") or []
    if not isinstance(expected_command, (list, tuple)) or not expected_command:
        return False
    actual = " ".join(str(item) for item in identity["cmdline"]).casefold()
    tail = [str(item).casefold() for item in expected_command[1:] if str(item)]
    executable = Path(str(expected_command[0])).name.casefold()
    if executable and executable not in str(identity.get("image") or "").casefold():
        return False
    return all(item in actual for item in tail) if tail else bool(actual)


def _force_terminate(pid: int) -> bool:
    """Terminate a process without waiting for taskkill."""
    if os.name != "nt":
        try:
            os.kill(pid, signal.SIGKILL)
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes

    process_terminate = 0x0001
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(process_terminate, False, pid)
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def _terminate(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 15)
            return True
        except OSError:
            return False
    try:
        completed = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=5,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except subprocess.TimeoutExpired:
        # taskkill itself is stuck: terminate the process directly.
        return _force_terminate(pid)
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode == 0:
        return True
    if _image_name(pid) is None:
        return True
    return _force_terminate(pid)


_SERVICE_PROCESS_NAMES = {
    "comet": "comet",
    "streaming_server": "streaming-server",
    "stremio_web": "stremio-web",
    "dowflow_extension": "dowflow-extension",
}
_SHARED_IMAGES = frozenset({"python.exe", "pythonw.exe", "node.exe"})


def stop_service(name: str) -> bool:
    """Stop one service recorded by this module, with the same identity proof."""
    process_name = _SERVICE_PROCESS_NAMES.get(name, name)
    with _STATE_LOCK:
        entries = _read_state()
    entry = next((item for item in entries if item.get("name") == process_name), None)
    if entry is None:
        process = _PROCESSES.get(process_name)
        if process is None or process.poll() is not None:
            return False
        if not _terminate(process.pid):
            return False
        _PROCESSES.pop(process_name, None)
        return True
    pid = int(entry["pid"])
    if not _state_identity_matches(entry, _process_identity(pid)):
        log.warning("[film] Refusing to stop %s: process identity not proven", name)
        return False
    if not _terminate(pid):
        return False
    with _STATE_LOCK:
        _write_state(
            [item for item in _read_state() if item.get("name") != process_name]
        )
    _PROCESSES.pop(process_name, None)
    return True


def stop_owned_services() -> list[str]:
    """Stop only the film processes started by this process.

    The central server uses this at shutdown: a process recorded by an older
    launch stays untouched, while the Streaming Server and Comet it started
    itself are closed.
    """
    stopped: list[str] = []
    for name, process in list(_PROCESSES.items()):
        if process.poll() is None and _terminate(process.pid):
            stopped.append(name)
        _PROCESSES.pop(name, None)
    if stopped:
        log.info("[film] Stopped owned services: %s", ", ".join(stopped))
    return stopped


def stop_services(timeout: float | None = None) -> list[str]:
    """Stop every service DowFlow started, including a previous launch's.

    Only processes recorded by ``_spawn`` are touched and the image name is
    checked first, so a recycled pid can never kill an unrelated program.
    Entries that cannot be proven or stopped stay recorded for the next try.
    """
    stopped: list[str] = []
    deadline = time.monotonic() + timeout if timeout is not None else None
    with _STATE_LOCK:
        entries = _read_state()
    for name, process in list(_PROCESSES.items()):
        if process.poll() is None and _terminate(process.pid):
            stopped.append(name)
        _PROCESSES.pop(name, None)
    remaining: list[dict] = []
    for index, entry in enumerate(entries):
        if deadline is not None and time.monotonic() >= deadline:
            remaining.extend(entries[index:])
            break
        pid = entry["pid"]
        identity = _process_identity(pid)
        if identity is None:
            # Keep the record when the check failed on a live pid; drop only a
            # process that is really gone.
            if _pid_alive(pid):
                remaining.append(entry)
            continue
        if not _state_identity_matches(entry, identity):
            log.warning(
                "[film] Refusing to stop %s (pid %s): process identity not proven",
                entry.get("name") or "unknown",
                pid,
            )
            remaining.append(entry)
            continue
        if _terminate(pid):
            stopped.append(str(entry.get("name") or pid))
        else:
            remaining.append(entry)
    with _STATE_LOCK:
        _write_state(remaining)
    if stopped:
        log.info("[film] Stopped: %s", ", ".join(dict.fromkeys(stopped)))
    return list(dict.fromkeys(stopped))


def _spawn(
    name: str, command: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.Popen:
    log_dir = BASE_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"film-{name}.log"
    with log_path.open("ab", buffering=0) as stream:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        stream.write(f"\n=== {stamp} | {subprocess.list2cmdline(command)}\n".encode("utf-8"))
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    _PROCESSES[name] = process
    identity = _process_identity(process.pid)
    _remember(
        name,
        process.pid,
        Path(command[0]).name,
        command=command,
        identity=identity,
    )
    log.info("[film] Started %s (pid %d), log: %s", name, process.pid, log_path)
    return process


def _comet_log_tail(offset: int = 0) -> str:
    """Last meaningful line of Comet's log, after ``offset`` when given."""
    path = BASE_DIR / "logs" / "film-comet.log"
    try:
        with path.open("rb") as handle:
            if offset:
                handle.seek(offset)
            data = handle.read()
    except OSError:
        return ""
    lines = [
        line.strip()
        for line in data.decode("utf-8", errors="replace").splitlines()
        if line.strip() and not line.lstrip().startswith("===")
    ]
    return lines[-1][:300] if lines else ""


# The Stremio Service WinGet package is a zip with ffmpeg.exe/ffprobe.exe but
# none of the DLLs they import (the manual installer puts them beside the
# binaries).  Both then die at launch with STATUS_DLL_NOT_FOUND, every probe
# and conversion fails and the player shows "Video is not supported".  These
# are the libraries of Stremio's pinned release; DowFlow downloads them once
# into its own data folder and hands the server that copy.
_STREAMING_FFMPEG_SOURCE = (
    "https://raw.githubusercontent.com/Stremio/stremio-service/v0.1.22"
    "/resources/bin/windows/"
)
_STREAMING_FFMPEG_LIBRARIES = {
    "avcodec-58.dll": 45243368,
    "avdevice-58.dll": 1590248,
    "avfilter-7.dll": 9627112,
    "avformat-58.dll": 6075368,
    "avutil-56.dll": 910312,
    "postproc-55.dll": 142824,
    "swresample-3.dll": 133096,
    "swscale-5.dll": 586728,
}
_STREAMING_FFMPEG_LOCK = threading.Lock()
_STREAMING_FFMPEG_DOWNLOAD = {"active": False, "done": 0, "total": 0, "error": ""}
_STREAMING_SERVER_START_LOCK = threading.Lock()


def _streaming_ffmpeg_folder() -> Path:
    """DowFlow's own copy of the Streaming Server's FFmpeg binaries."""
    return BASE_DIR / "stremio-ffmpeg"


def _streaming_ffmpeg_complete(folder: Path) -> bool:
    """True when ``folder`` holds ffmpeg, ffprobe and every DLL they import."""
    expected = {"ffmpeg.exe": 0, "ffprobe.exe": 0, **_STREAMING_FFMPEG_LIBRARIES}
    for name, size in expected.items():
        try:
            candidate = folder / name
            if not candidate.is_file():
                return False
            if size and candidate.stat().st_size != size:
                return False
        except OSError:
            return False
    return True


def _streaming_ffmpeg_libraries_in(directory: Path) -> bool:
    """True when the server folder already has the DLLs beside its binaries."""
    for folder in (directory, directory / "ffmpeg"):
        if all((folder / name).is_file() for name in _STREAMING_FFMPEG_LIBRARIES):
            return True
    return False


def _streaming_ffmpeg_repair_needed(directory: Path) -> bool:
    """True when the server's own FFmpeg cannot start on this machine."""
    if stremio_desktop_dir() is not None:
        return False
    if _streaming_ffmpeg_libraries_in(directory):
        return False
    return not _streaming_ffmpeg_complete(_streaming_ffmpeg_folder())


def _streaming_ffmpeg_pending_bytes(folder: Path) -> int:
    pending = 0
    for name, size in _STREAMING_FFMPEG_LIBRARIES.items():
        try:
            if (folder / name).is_file() and (folder / name).stat().st_size == size:
                continue
        except OSError:
            pass
        pending += size
    return pending


def _streaming_ffmpeg_status() -> dict:
    with _STREAMING_FFMPEG_LOCK:
        active = bool(_STREAMING_FFMPEG_DOWNLOAD["active"])
        done = int(_STREAMING_FFMPEG_DOWNLOAD["done"])
        total = int(_STREAMING_FFMPEG_DOWNLOAD["total"])
        error = str(_STREAMING_FFMPEG_DOWNLOAD["error"] or "")
    percent = 0 if total <= 0 else min(100, int(done * 100 / total))
    return {"downloading": active, "percent": percent, "error": error}


def _download_file(url: str, destination: Path, expected_size: int) -> bool:
    """Download one file, replacing it only when the whole file arrived."""
    temporary = destination.with_name(destination.name + ".part")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
            )
        },
    )
    received = 0
    try:
        with urllib.request.urlopen(request, timeout=60.0) as response, temporary.open("wb") as handle:
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                handle.write(block)
                received += len(block)
                with _STREAMING_FFMPEG_LOCK:
                    _STREAMING_FFMPEG_DOWNLOAD["done"] = (
                        int(_STREAMING_FFMPEG_DOWNLOAD["done"]) + len(block)
                    )
    except (urllib.error.URLError, OSError, ValueError) as error:
        log.warning("[film] %s could not be downloaded: %s", destination.name, error)
        try:
            temporary.unlink()
        except OSError:
            pass
        return False
    if expected_size and received != expected_size:
        log.warning(
            "[film] %s is incomplete (%d/%d bytes)", destination.name, received, expected_size
        )
        try:
            temporary.unlink()
        except OSError:
            pass
        return False
    try:
        temporary.replace(destination)
    except OSError as error:
        log.warning("[film] %s could not be saved: %s", destination.name, error)
        return False
    return True


def _download_streaming_ffmpeg(target: Path, directory: Path) -> bool:
    """Fetch the missing FFmpeg DLLs into ``target``; True when all are there."""
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        log.warning("[film] FFmpeg folder could not be created: %s", error)
        return False
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        destination = target / name
        source = directory / name
        if destination.is_file() or not source.is_file():
            continue
        try:
            shutil.copyfile(source, destination)
        except OSError as error:
            log.warning("[film] %s could not be copied for the Streaming Server: %s", name, error)
            return False
    for name, size in _STREAMING_FFMPEG_LIBRARIES.items():
        destination = target / name
        try:
            if destination.is_file() and destination.stat().st_size == size:
                continue
        except OSError:
            pass
        if not _download_file(f"{_STREAMING_FFMPEG_SOURCE}{name}", destination, size):
            return False
    return _streaming_ffmpeg_complete(target)


def _repair_streaming_ffmpeg_worker(directory: Path) -> None:
    target = _streaming_ffmpeg_folder()
    try:
        log.info(
            "[film] Streaming Server FFmpeg libraries are missing; downloading "
            "them once into %s",
            target,
        )
        with _STREAMING_FFMPEG_LOCK:
            _STREAMING_FFMPEG_DOWNLOAD.update(
                active=True,
                done=0,
                total=_streaming_ffmpeg_pending_bytes(target),
                error="",
            )
        if not _download_streaming_ffmpeg(target, directory):
            with _STREAMING_FFMPEG_LOCK:
                _STREAMING_FFMPEG_DOWNLOAD["error"] = "download failed"
            return
        log.info("[film] Streaming Server FFmpeg is ready in %s; restarting the server", target)
        # FFPROBE_BIN/FFMPEG_BIN are read at launch only: restart the server
        # now that a working pair is available.
        for pid in _streaming_processes(directory):
            _stop_process(pid, 10.0, name="Streaming Server")
        time.sleep(0.5)
        _start_streaming_server(running=False)
        # The restart spawned a fresh server with the default transcoder
        # settings; apply the tuning again once it answers.
        threading.Thread(target=_apply_streaming_tuning, daemon=True).start()
    finally:
        with _STREAMING_FFMPEG_LOCK:
            _STREAMING_FFMPEG_DOWNLOAD["active"] = False


def _queue_streaming_ffmpeg_repair(directory: Path) -> None:
    """Start the one-time DLL download when the server's FFmpeg cannot run."""
    if not _streaming_ffmpeg_repair_needed(directory):
        return
    with _STREAMING_FFMPEG_LOCK:
        if _STREAMING_FFMPEG_DOWNLOAD["active"]:
            return
        _STREAMING_FFMPEG_DOWNLOAD["active"] = True
    threading.Thread(
        target=_repair_streaming_ffmpeg_worker,
        args=(directory,),
        daemon=True,
        name="dowflow-ffmpeg-repair",
    ).start()


def _streaming_environment() -> dict[str, str]:
    """Give the Streaming Server FFmpeg binaries it can actually load.

    The HTTPS endpoint (12470) and Casting/SSDP discovery are switched off:
    DowFlow only uses the loopback HTTP server, and both features made Windows
    Firewall ask whether "Stremio service" may accept connections from public
    and private networks.
    """
    environment = os.environ.copy()
    environment["NO_HTTPS_SERVER"] = "1"
    environment["CASTING_DISABLED"] = "1"
    folder = stremio_desktop_dir()
    if folder is None and _streaming_ffmpeg_complete(_streaming_ffmpeg_folder()):
        folder = _streaming_ffmpeg_folder()
    if folder is None:
        return environment
    environment["PATH"] = str(folder) + os.pathsep + environment.get("PATH", "")
    for variable, binary in (("FFPROBE_BIN", "ffprobe.exe"), ("FFMPEG_BIN", "ffmpeg.exe")):
        candidate = folder / binary
        if candidate.is_file():
            environment[variable] = str(candidate)
    return environment


def _prepare_streaming_ffmpeg(directory: Path) -> None:
    """Give the Streaming Server FFmpeg binaries that can actually start.

    The pinned copy ships ffmpeg.exe and ffprobe.exe at its root and their
    DLLs in the ffmpeg/ subfolder. Windows looks for those DLLs next to the
    executable, so both binaries die at launch (STATUS_DLL_NOT_FOUND): every
    /hlsv2/probe then exits with code 1 and every conversion stops with
    "stream ended", which the player shows as "Error occurred when
    downloading". The DLLs are hard-linked when the volume allows it (no 60 MB
    duplicate) and copied otherwise.
    """
    libraries = directory / "ffmpeg"
    if not libraries.is_dir():
        return
    if not all((directory / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe")):
        return
    missing = [library for library in sorted(libraries.glob("*.dll")) if not (directory / library.name).exists()]
    if not missing:
        return
    placed = 0
    for library in missing:
        target = directory / library.name
        try:
            os.link(library, target)
            placed += 1
            continue
        except OSError:
            pass
        try:
            shutil.copy2(library, target)
            placed += 1
        except OSError as error:
            log.warning("[film] %s could not be placed beside FFmpeg: %s", library.name, error)
    if placed:
        log.info("[film] %d FFmpeg libraries made available to the Streaming Server", placed)


def _streaming_processes(directory: Path) -> list[int]:
    """Pids of Streaming Server processes started from its own folder.

    The service wrapper keeps a lock file in %LOCALAPPDATA%: when an earlier
    run died without releasing it, the next one logs "Exiting, another
    instance is running" and exits, and nothing ever listens on 11470 again.
    The player then shows the artwork and waits forever (the duration stays
    unknown). Only processes whose executable lives in this folder are
    reported, so an installed Stremio is never touched.
    """
    if os.name != "nt":
        return []
    script = (
        "Get-CimInstance Win32_Process "
        "-Filter \"Name='stremio-service.exe' or Name='stremio-runtime.exe'\" "
        "| Select-Object ProcessId,ExecutablePath | ConvertTo-Csv -NoTypeInformation"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=30,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
    wanted = directory.resolve()
    pids: list[int] = []
    for line in lines[1:]:
        cells = [cell.strip().strip('"') for cell in line.split('","')]
        if len(cells) < 2 or not cells[1]:
            continue
        try:
            pid = int(cells[0])
        except ValueError:
            continue
        try:
            owner = Path(cells[1]).resolve().parent
        except OSError:
            continue
        if owner == wanted:
            pids.append(pid)
    return pids


def _streaming_cache_root() -> Path | None:
    """The folder where the Streaming Server keeps every torrent it opened."""
    override = _env_directory("DOWFLOW_STREAMING_CACHE_DIR")
    if override is not None:
        return override
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        return None
    candidate = Path(appdata) / "stremio" / "stremio-server" / "stremio-cache"
    return candidate if candidate.is_dir() else None


def _folder_size(folder: Path) -> int:
    total = 0
    for root, _directories, files in os.walk(folder):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


def _prune_streaming_cache() -> None:
    """Drop cache entries DowFlow no longer needs, before the server opens them.

    The server keeps every torrent it played in this folder and cleans it on
    its own schedule; a cleanup that runs while an engine is writing the files
    of a torrent being watched is what produces the ENOENT errors in its log.
    Pruning at startup, while the server is still down, keeps the folder
    bounded without racing anything: a dropped entry is only ever downloaded
    again the next time that film is watched.
    """
    root = _streaming_cache_root()
    if root is None:
        return
    entries: list[tuple[Path, float, int]] = []
    try:
        candidates = list(root.iterdir())
    except OSError as error:
        log.warning("[film] Streaming cache could not be read: %s", error)
        return
    for entry in candidates:
        if not entry.is_dir():
            continue
        try:
            entries.append((entry, entry.stat().st_mtime, _folder_size(entry)))
        except OSError:
            continue
    if not entries:
        return

    freed = 0
    cutoff = time.time() - CACHE_IDLE_DAYS * 86400
    for entry, stamp, size in sorted(entries, key=lambda item: item[1]):
        if stamp >= cutoff:
            break
        shutil.rmtree(entry, ignore_errors=True)
        freed += size

    remaining = [(entry, stamp, size) for entry, stamp, size in entries if entry.exists()]
    total = sum(size for _, _, size in remaining)
    for entry, _stamp, size in sorted(remaining, key=lambda item: item[1]):
        if total <= CACHE_MAX_BYTES:
            break
        shutil.rmtree(entry, ignore_errors=True)
        total -= size
        freed += size

    if freed:
        log.info("[film] Streaming cache pruned: %d MB freed", freed // (1024 * 1024))


# The Stremio service listens on every interface by default (HTTP 11470 and
# HTTPS 12470) and advertises itself for Casting.  Windows Firewall therefore
# shows an "allow access" popup for stremio-runtime.exe on the first launch.
# DowFlow only talks to the server over loopback, so server.js is patched once
# to bind 127.0.0.1; HTTPS and Casting are also disabled through the
# environment when it starts.
_STREAMING_LOOPBACK_PATCHES = (
    (
        'port = 11470;\n        server.listen(port), server.on("error"',
        'port = 11470;\n        server.listen(port, "127.0.0.1"), server.on("error"',
    ),
    (
        "(console.warn(err), server.listen(port))",
        '(console.warn(err), server.listen(port, "127.0.0.1"))',
    ),
    (
        ".listen(12470),",
        '.listen(12470, "127.0.0.1"),',
    ),
    (
        "server.listen(port, (() => {",
        'server.listen(port, "127.0.0.1", (() => {',
    ),
    # Casting opens SSDP/UPnP discovery sockets on every interface: off.
    (
        '!process.env.CASTING_DISABLED && "android" !== process.platform',
        '!1 && "android" !== process.platform',
    ),
)


def _patch_streaming_server_loopback(directory: Path) -> bool:
    """Make the Streaming Server HTTP listeners bind to 127.0.0.1 only.

    Returns True when the server.js in ``directory`` is loopback-only after
    the call.  An unexpected server.js is left untouched and only logs a
    warning: playback works without the patch, it only brings the firewall
    prompt back.
    """
    path = directory / "server.js"
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as error:
        log.warning("[film] Streaming Server server.js could not be read: %s", error)
        return False
    updated = source
    for old, new in _STREAMING_LOOPBACK_PATCHES:
        updated = updated.replace(old, new)
    if updated != source:
        try:
            temporary = path.with_name(path.name + ".dowflow-tmp")
            temporary.write_text(updated, encoding="utf-8")
            os.replace(temporary, path)
        except OSError as error:
            log.warning("[film] Streaming Server loopback patch failed: %s", error)
            return False
        log.info("[film] Streaming Server bound to 127.0.0.1 (Windows Firewall prompt avoided)")
    return 'server.listen(port, "127.0.0.1")' in updated


def _start_streaming_server(running: bool | None = None) -> str | None:
    # The stack, the status route and the FFmpeg repair thread can all ask for
    # the server at once: probe and spawn as one step.
    with _STREAMING_SERVER_START_LOCK:
        return _start_streaming_server_locked(running)


def _start_streaming_server_locked(running: bool | None = None) -> str | None:
    directory = streaming_server_dir()
    # Done before the probe: a server that is already running picks the fixed
    # binaries up on its next probe or conversion, without a restart.
    if directory is not None:
        _prepare_streaming_ffmpeg(directory)
        _patch_streaming_server_loopback(directory)
        _queue_streaming_ffmpeg_repair(directory)
    if running is None:
        running = responds(STREAMING_SERVER_SETTINGS)
    if running:
        return None
    if directory is None:
        # Torrents cannot play without it: install it without asking, then
        # the worker starts it as soon as the download is done.
        _queue_streaming_server_install()
        return (
            "The Stremio Streaming Server is being installed; "
            "torrents will play when it is ready."
        )
    # One missed probe does not make the server stuck: a busy server (cold
    # torrent, HLS conversion, many range requests) can miss a two second
    # /settings answer.  Give a live process a grace period to answer before
    # calling it stuck and replacing it.
    tracked = _PROCESSES.get("streaming-server")
    existing: list[int] = []
    alive = tracked is not None and tracked.poll() is None
    if not alive:
        existing = _streaming_processes(directory)
        alive = bool(existing)
    if alive and _wait_for_manifest(
        STREAMING_SERVER_SETTINGS, STREAMING_RESTART_GRACE
    ):
        return None
    # Safe here and only here: no server answers, so no engine is writing the
    # files that are about to be dropped.
    _prune_streaming_cache()
    # A stuck instance holds the service lock and would make ours exit at once.
    stuck = list(existing)
    if tracked is not None and tracked.poll() is None and tracked.pid not in stuck:
        stuck.append(tracked.pid)
    for pid in stuck:
        if _terminate(pid):
            log.info("[film] Stopped a stuck Streaming Server (pid %d)", pid)
    if stuck:
        # Let Windows release the service lock and the HTTP port before the
        # replacement process binds them.
        time.sleep(0.5)
    try:
        # --skip-updater: an automatic update would replace the pinned build
        # the rest of DowFlow is tested against.
        _spawn(
            "streaming-server",
            [str(directory / "stremio-service.exe"), "--skip-updater"],
            directory,
            _streaming_environment(),
        )
    except OSError as error:
        log.error("[film] Streaming Server could not start: %s", error)
        return f"Streaming Server could not start: {error}"
    return None


def _apply_streaming_tuning(timeout: float = 60.0) -> None:
    """Raise the track concurrency of an already running Streaming Server.

    Best effort and silent: an old server that does not know the setting simply
    keeps its default. The call is retried while the server starts, because the
    Movies window can open before the service answers on 11470.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        try:
            with _http_opener().open(STREAMING_SERVER_SETTINGS, timeout=2.0) as response:
                payload = json.load(response)
            values = payload.get("values") if isinstance(payload, dict) else None
            if not isinstance(values, dict):
                return
            # Exact values: a cap raised by an older DowFlow build is put
            # back too, so the server keeps the load its settings describe.
            wanted = {
                name: value
                for name, value in STREAMING_TUNING.items()
                if values.get(name) != value
            }
            # A previous tuning raised the encoder threads to every core; on
            # small machines that starved the server itself. Put the default
            # back when a stored profile still carries the higher value.
            horsepower = values.get("transcodeHorsepower")
            if isinstance(horsepower, (int, float)) and horsepower > 0.75:
                wanted["transcodeHorsepower"] = 0.75
            if not wanted:
                return
            request = urllib.request.Request(
                STREAMING_SERVER_SETTINGS,
                data=json.dumps(wanted).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _http_opener().open(request, timeout=3.0) as response:
                response.read()
            log.info("[film] Streaming Server tuned: %s", wanted)
            return
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.5)


def _wait_for_manifest(url: str, timeout: float, delay: float = 0.5) -> bool:
    """Wait up to ``timeout`` for a service to answer; always probes once."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if responds(url):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(delay)


def _comet_processes(directory: Path) -> list[int]:
    """Comet processes of this machine (Windows only).

    Two Comet instances share one SQLite database and lock each other, which
    shows up as multi-second stream requests. A second instance can only fail
    to bind the port, so it is never worth spawning.

    On Windows the ``python.exe`` of a virtual environment is a redirector:
    it starts the base interpreter as a child process whose command line no
    longer contains the venv path. Matching only the checkout path therefore
    missed the real Comet process, and an orphaned child left behind by a
    killed redirector kept port 8000 and made every new Comet exit. The child
    is now found through its parent, and any Comet process that owns the
    engine's port is included too.
    """
    if os.name != "nt":
        return []
    script = (
        "Get-CimInstance Win32_Process "
        "-Filter \"Name='python.exe' or Name='pythonw.exe'\" "
        "| Select-Object ProcessId,ParentProcessId,CommandLine "
        "| ConvertTo-Csv -NoTypeInformation; "
        "'---PORT---'; "
        "Get-NetTCPConnection -LocalPort 8000 -State Listen "
        "-ErrorAction SilentlyContinue "
        "| Select-Object -ExpandProperty OwningProcess -Unique"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            # The console code page, not UTF-8: see ``_image_name``.
            encoding="oem",
            errors="replace",
            timeout=20,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    marker = str(directory).casefold()
    rows: list[tuple[int, int, str]] = []
    port_owners: set[int] = set()
    in_ports = False
    for line in (result.stdout or "").splitlines():
        if line.strip() == "---PORT---":
            in_ports = True
            continue
        if in_ports:
            raw = line.strip().strip('"')
            if raw.isdigit():
                port_owners.add(int(raw))
            continue
        if not line.strip() or line.lstrip().startswith('"ProcessId"'):
            continue
        cells = [cell.strip().strip('"') for cell in line.split('","')]
        if len(cells) < 3 or "-m comet.main" not in cells[2].casefold():
            continue
        try:
            rows.append((int(cells[0]), int(cells[1]), cells[2].casefold()))
        except ValueError:
            continue
    matched = {
        pid
        for pid, _parent, command in rows
        if marker in command or pid in port_owners
    }
    changed = True
    while changed:
        changed = False
        for pid, parent, _command in rows:
            if pid not in matched and parent in matched:
                matched.add(pid)
                changed = True
    return sorted(matched)


def _process_age(pid: int) -> float | None:
    """Seconds since a process started, or None when that cannot be read."""
    if os.name != "nt":
        return None
    script = (
        f"$process = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
        "if ($process) { "
        "[int64](($process.StartTime.ToUniversalTime() - [datetime]'1970-01-01').TotalSeconds) "
        "}"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            # The console code page, not UTF-8: see ``_image_name``.
            encoding="oem",
            errors="replace",
            timeout=20,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    raw = (result.stdout or "").strip()
    if not raw:
        return None
    try:
        started = float(raw)
    except ValueError:
        return None
    return max(0.0, time.time() - started)


def _wait_for_exit(pid: int, timeout: float, delay: float = 1.0) -> bool:
    """True as soon as the process is gone, False when it is still there."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if _image_name(pid) is None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(delay)


def _stop_process(pid: int, timeout: float, name: str = "Comet") -> bool:
    """Close a process politely, and force it only when it ignores the request.

    Comet writes its SQLite database on shutdown: a hard kill in the middle of
    a migration is what corrupts it, so it always gets the chance to close on
    its own first.
    """
    if os.name != "nt":
        try:
            os.kill(pid, 15)
        except OSError:
            return False
        return _wait_for_exit(pid, timeout)
    try:
        subprocess.run(
            # /T: the Windows venv python.exe is a redirector, its real
            # interpreter is a child process and must be closed with it.
            ["taskkill", "/PID", str(pid), "/T"],
            capture_output=True,
            timeout=20,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if _wait_for_exit(pid, timeout):
        return True
    log.warning("[film] %s (pid %d) ignored the close request, forcing it", name, pid)
    if not _terminate(pid):
        return False
    return _wait_for_exit(pid, 5.0)


def _repair_comet_env(path: Path) -> bool:
    """Give empty JSON settings a valid default so Comet can start.

    Comet ships ``DATABASE_READ_REPLICA_URLS=''`` in its ``.env-sample``;
    pydantic-settings decodes list and dict settings as JSON and refuses the
    empty string, so the process died before answering.  Empty values become
    ``[]`` or ``{}``; explicit values and comments are kept as they are.
    """
    try:
        original = path.read_text(encoding="utf-8")
    except OSError:
        return False
    repaired: list[str] = []
    names: list[str] = []
    changed = False
    for line in original.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        name, separator, rest = body.partition("=")
        name = name.strip()
        default = _COMET_JSON_ENV_DEFAULTS.get(name)
        if not separator or default is None:
            repaired.append(line)
            continue
        value, marker, comment = rest.partition("#")
        if value.strip() not in {"", "''", '\"\"'}:
            repaired.append(line)
            continue
        suffix = f" {marker}{comment}" if marker else ""
        repaired.append(f"{name}={default}{suffix}{ending}")
        names.append(name)
        changed = True
    if not changed:
        return False
    try:
        path.write_text("".join(repaired), encoding="utf-8")
    except OSError as error:
        log.warning("[film] Comet .env could not be repaired: %s", error)
        return False
    log.info("[film] Repaired Comet .env settings: %s", ", ".join(names))
    return True


def _comet_env_value(rest: str) -> str:
    """The value of a .env line, without its inline comment or quotes."""
    value, _marker, _comment = rest.partition("#")
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1].strip()
    return value


def _enable_default_comet_scrapers(path: Path) -> bool:
    """Turn on DowFlow's public scrapers when Comet has none enabled.

    A ``.env`` copied from ``.env-sample`` has every ``SCRAPE_*`` setting at
    ``False``, and Comet's ScraperManager skips a disabled scraper: the engine
    started fine but returned no stream.  Only a file with no enabled scraper
    is changed; a configuration where the user enabled one is kept as it is.
    The live timeout drops to 15 s so one dead indexer cannot outlast the 25 s
    the addon waits for Comet.
    """
    try:
        original = path.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = original.splitlines(keepends=True)
    enabled = False
    for line in lines:
        name, separator, rest = line.rstrip("\r\n").partition("=")
        name = name.strip()
        if not separator or not name.startswith("SCRAPE_"):
            continue
        if _comet_env_value(rest).lower() in _COMET_SCRAPER_MODES:
            enabled = True
            break
    if enabled:
        return False

    updated: list[str] = []
    seen: set[str] = set()
    for line in lines:
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        name, separator, rest = body.partition("=")
        name = name.strip()
        if separator and name in _COMET_DEFAULT_SCRAPERS:
            _value, marker, comment = rest.partition("#")
            suffix = f" {marker}{comment}" if marker else ""
            updated.append(f"{name}=live{suffix}{ending}")
            seen.add(name)
            continue
        if separator and name == "LIVE_SCRAPE_TIMEOUT":
            value, marker, comment = rest.partition("#")
            if value.strip() in {"", "30"}:
                suffix = f" {marker}{comment}" if marker else ""
                updated.append(
                    f"{name}={_COMET_DEFAULT_LIVE_TIMEOUT}{suffix}{ending}"
                )
                continue
        updated.append(line)
    missing = [name for name in _COMET_DEFAULT_SCRAPERS if name not in seen]
    if missing:
        if updated and not updated[-1].endswith(("\n", "\r")):
            updated[-1] += "\n"
        updated.extend(f"{name}=live\n" for name in missing)
    try:
        path.write_text("".join(updated), encoding="utf-8")
    except OSError as error:
        log.warning("[film] Comet .env could not enable the default scrapers: %s", error)
        return False
    log.info(
        "[film] Enabled Comet's default scrapers: %s",
        ", ".join(_COMET_DEFAULT_SCRAPERS),
    )
    return True


_COMET_MEDIAFLOW_FCNTL_FALLBACK = (
    "try:\n"
    "    import fcntl\n"
    "except ImportError:  # Windows has no fcntl module; Comet runs one worker there.\n"
    "    class _NoLockFcntl:\n"
    "        LOCK_EX = 0\n"
    "        LOCK_NB = 0\n"
    "        LOCK_UN = 0\n"
    "\n"
    "        @staticmethod\n"
    "        def flock(fd, operation):\n"
    "            return None\n"
    "\n"
    "    fcntl = _NoLockFcntl()\n"
)


def _patch_comet_mediaflow_fcntl(directory: Path | None) -> bool:
    """Give Windows a fallback for mediaflow-proxy's Unix-only fcntl import.

    Comet pins mediaflow-proxy 2.4.1, whose ``cache_utils`` imports ``fcntl``
    at load time.  Comet imports it before binding its port, so on Windows it
    stopped at startup with ``ModuleNotFoundError: No module named 'fcntl'``.
    Comet runs one worker on Windows, so its cross-process segment lock is a
    no-op there; everything else in the package stays unchanged.
    """
    if os.name != "nt" or directory is None:
        return False
    candidate = (
        directory
        / ".venv"
        / "Lib"
        / "site-packages"
        / "mediaflow_proxy"
        / "utils"
        / "cache_utils.py"
    )
    if not candidate.is_file():
        candidate = next(
            directory.glob(
                ".venv/lib/python*/site-packages/mediaflow_proxy/utils/cache_utils.py"
            ),
            None,
        )
    if candidate is None or not candidate.is_file():
        return False
    try:
        text = candidate.read_text(encoding="utf-8")
    except OSError:
        return False
    line = "import fcntl\n"
    if text.startswith(line):
        patched = _COMET_MEDIAFLOW_FCNTL_FALLBACK + text[len(line):]
    elif f"\n{line}" in text:
        patched = text.replace(f"\n{line}", f"\n{_COMET_MEDIAFLOW_FCNTL_FALLBACK}", 1)
    else:
        return False
    try:
        candidate.write_text(patched, encoding="utf-8")
    except OSError as error:
        log.warning("[film] mediaflow-proxy could not be patched: %s", error)
        return False
    log.info("[film] Patched mediaflow-proxy fcntl fallback for Windows")
    return True


# ── Comet for the installed edition ─────────────────────────────────────────
# An installed build ships neither the Comet checkout nor its Python
# environment.  The first Films launch downloads the Comet sources and builds
# its private .venv with uv into the writable data folder, so the same torrent
# engine runs as in a source checkout.  Progress is exposed to the Films page
# and to the addon status.
COMET_ARCHIVE_URL = "https://codeload.github.com/g0ldyy/comet/zip/refs/heads/main"
COMET_INSTALL_TIMEOUT = 1200.0
_COMET_INSTALL_LOCK = threading.Lock()
_COMET_INSTALL_RUN_LOCK = threading.Lock()
_COMET_INSTALL = {"active": False, "percent": 0, "stage": "", "error": ""}


def comet_install_dir() -> Path:
    """Folder where an installed edition keeps its Comet runtime."""
    return BASE_DIR / "films" / "comet"


def comet_install_status() -> dict:
    with _COMET_INSTALL_LOCK:
        active = bool(_COMET_INSTALL["active"])
        percent = int(_COMET_INSTALL["percent"])
        stage = str(_COMET_INSTALL["stage"] or "")
        error = str(_COMET_INSTALL["error"] or "")
    return {
        "installing": active,
        "percent": max(0, min(100, percent)),
        "stage": stage,
        "error": error,
    }


def _set_comet_install(*, active=None, percent=None, stage=None, error=None) -> None:
    with _COMET_INSTALL_LOCK:
        if active is not None:
            _COMET_INSTALL["active"] = bool(active)
        if percent is not None:
            _COMET_INSTALL["percent"] = max(0, min(100, int(percent)))
        if stage is not None:
            _COMET_INSTALL["stage"] = str(stage)
        if error is not None:
            _COMET_INSTALL["error"] = str(error)


def _comet_python(directory: Path | None) -> Path | None:
    """Python interpreter of Comet's private environment, when it exists."""
    if directory is None:
        return None
    for candidate in (
        directory / ".venv" / "Scripts" / "python.exe",
        directory / ".venv" / "bin" / "python",
    ):
        if candidate.is_file():
            return candidate
    return None


def _download_comet_archive(archive: Path) -> str | None:
    request = urllib.request.Request(
        COMET_ARCHIVE_URL, headers={"User-Agent": "DowFlow/1.0"}
    )
    received = 0
    try:
        with urllib.request.urlopen(request, timeout=60.0) as response, archive.open(
            "wb"
        ) as handle:
            header = response.headers.get("Content-Length")
            total = int(header) if header and str(header).isdigit() else 0
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                handle.write(block)
                received += len(block)
                if total > 0:
                    _set_comet_install(percent=5 + int(received * 30 / total))
    except (
        urllib.error.URLError,
        OSError,
        ValueError,
        http.client.HTTPException,
    ) as error:
        log.warning("[film] Comet could not be downloaded: %s", error)
        return str(error) or "download failed"
    return None


def _extract_comet_archive(archive: Path, target: Path) -> str | None:
    """Extract the GitHub archive so that ``target/comet/main.py`` exists."""
    staging = target.with_name(target.name + ".extract")
    partial = target.with_name(target.name + ".part")
    try:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        with zipfile.ZipFile(archive) as bundle:
            base = staging.resolve()
            for member in bundle.infolist():
                resolved = (staging / member.filename).resolve()
                if resolved != base and base not in resolved.parents:
                    return f"unsafe path in the archive: {member.filename}"
            damaged = bundle.testzip()
            if damaged is not None:
                return f"damaged archive member: {damaged}"
            bundle.extractall(staging)
        roots = [staging, *(path for path in staging.iterdir() if path.is_dir())]
        source = next(
            (root for root in roots if (root / "comet" / "main.py").is_file()),
            None,
        )
        if source is None:
            return "the archive did not contain comet/main.py"
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        shutil.move(str(source), str(partial))
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        partial.replace(target)
        return None
    except (OSError, zipfile.BadZipFile, ValueError) as error:
        shutil.rmtree(partial, ignore_errors=True)
        return str(error) or "extraction failed"
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _ensure_uv_binary() -> tuple[Path | None, str | None]:
    """Find uv, or download its official archive into DowFlow's tools folder."""
    found = shutil.which("uv")
    if found:
        return Path(found), None
    candidates = (
        get_bin_folder() / "uv" / "uv.exe",
        get_bin_folder() / "uv.exe",
        BASE_DIR / "bin" / "uv" / "uv.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate, None
    _set_comet_install(stage="Installing the Python installer (uv)", percent=35)
    try:
        from system_dependencies import _install_archive, _uv_archive

        url, checksum = _uv_archive()
        destination = get_bin_folder() / "uv"
        _install_archive(url, checksum, destination, "uv.exe", "uv")
    except Exception as error:
        log.warning("[film] uv could not be installed: %s", error)
        return None, f"uv could not be installed: {error}"
    binary = destination / "uv.exe"
    if not binary.is_file():
        return None, "uv could not be installed: uv.exe is missing"
    return binary, None


def _sync_comet_environment(uv: Path, directory: Path) -> str | None:
    """Create Comet's private .venv with uv; None on success."""
    _set_comet_install(stage="Installing Comet dependencies", percent=40)
    try:
        result = subprocess.run(
            [str(uv), "sync", "--python", "3.13"],
            cwd=str(directory),
            check=False,
            timeout=COMET_INSTALL_TIMEOUT,
            capture_output=True,
            text=True,
            errors="replace",
            env=_child_environment(),
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return f"Comet dependencies could not be installed: {error}"
    if result.returncode != 0:
        return f"Comet dependencies could not be installed: {_failure_detail(result)}"
    _set_comet_install(percent=95)
    return None


def install_comet_runtime(progress=None) -> str | None:
    """Download Comet and build its private Python environment once.

    Returns None when Comet is ready, otherwise a short error message.
    ``progress`` is accepted for symmetry with ``install_streaming_server``;
    progress is published through ``comet_install_status()``.
    """
    del progress
    with _COMET_INSTALL_RUN_LOCK:
        try:
            directory = comet_dir()
            target = directory or comet_install_dir()
            if not (target / "comet" / "main.py").is_file():
                if IS_FROZEN:
                    target = comet_install_dir()
                _set_comet_install(stage="Downloading Comet", percent=5)
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                except OSError as error:
                    return str(error) or "folder could not be created"
                with tempfile.TemporaryDirectory(prefix="dowflow-comet-") as temporary:
                    archive = Path(temporary) / "comet.zip"
                    error = _download_comet_archive(archive)
                    if error is None:
                        _set_comet_install(stage="Extracting Comet", percent=38)
                        error = _extract_comet_archive(archive, target)
                if error is not None:
                    return error
                _set_comet_install(percent=45)
                log.info("[film] Comet sources installed in %s", target)
            env_path = target / ".env"
            if not env_path.is_file() and (target / ".env-sample").is_file():
                shutil.copyfile(target / ".env-sample", env_path)
            if env_path.is_file():
                _repair_comet_env(env_path)
                _enable_default_comet_scrapers(env_path)
            python = _comet_python(target)
            if python is None:
                uv, error = _ensure_uv_binary()
                if error is not None or uv is None:
                    return error or "uv could not be installed"
                error = _sync_comet_environment(uv, target)
                if error is not None:
                    return error
                python = _comet_python(target)
                if python is None:
                    return "Comet dependencies could not be installed: .venv is missing"
            _patch_comet_mediaflow_fcntl(target)
            _set_comet_install(stage="Ready", percent=100)
            return None
        except Exception as exc:
            log.error("[film] Comet install failed: %s", exc, exc_info=True)
            return str(exc) or "installation failed"


def _install_comet_worker() -> None:
    error: str | None
    try:
        error = install_comet_runtime()
    except Exception as exc:  # never leave the Movies page waiting for ever
        log.error("[film] Comet install failed: %s", exc, exc_info=True)
        error = str(exc) or "installation failed"
    if error:
        _set_comet_install(active=False, error=error)
        return
    _set_comet_install(active=False, error="")
    try:
        start_error = _start_comet(running=False)
        if start_error:
            log.warning("[film] Comet could not start after install: %s", start_error)
    except Exception as exc:
        log.error("[film] Comet could not start after install: %s", exc, exc_info=True)


def _queue_comet_install() -> None:
    """Download Comet and build its environment in the background, once."""
    directory = comet_dir()
    if directory is not None and _comet_python(directory) is not None:
        return
    with _COMET_INSTALL_LOCK:
        if _COMET_INSTALL["active"]:
            return
        _COMET_INSTALL.update(
            active=True, percent=0, stage="Waiting to install Comet", error=""
        )
    threading.Thread(
        target=_install_comet_worker,
        name="dowflow-comet-install",
        daemon=True,
    ).start()


def _start_comet(running: bool | None = None) -> str | None:
    # The stack, the status route and the Stremio mount can all ask for Comet
    # at once: the probe and the spawn must be one step, or two writers open
    # the same SQLite database.  A dedicated lock covers every caller.
    with _COMET_START_LOCK:
        return _start_comet_locked(running)


def _start_comet_locked(running: bool | None = None) -> str | None:
    if running is None:
        running = responds(COMET_MANIFEST)
    if running:
        return None
    directory = comet_dir()
    python = _comet_python(directory)
    if directory is None or (IS_FROZEN and python is None):
        if IS_FROZEN:
            # Installed editions ship no checkout or .venv: install Comet once
            # into the writable data folder, then start it.
            _queue_comet_install()
            return (
                "Comet is being installed in the background; "
                "torrent streams will work when it is ready."
            )
        if directory is None:
            return "Comet folder not found. Set DOWFLOW_COMET_DIR to its checkout."
    # Two DowFlow windows starting at once both missed the manifest above; the
    # loser would only prime a second writer on the same SQLite file. A process
    # that never answers is a different story: it would keep the port and the
    # database locked, so it is replaced instead of trusted.
    tracked = _PROCESSES.get("comet")
    already = _comet_processes(directory)
    if tracked is not None and tracked.poll() is None and tracked.pid not in already:
        # The process scan can miss a starting Comet (or fail): the process
        # this launch started is proof enough to wait instead of spawning a
        # second one on the same SQLite database and port.
        already.insert(0, tracked.pid)
    if already:
        log.info("[film] Comet is already running (pid %s), waiting for its manifest", already[0])
        if _wait_for_manifest(COMET_MANIFEST, COMET_RESTART_GRACE):
            return None
        ages = {pid: _process_age(pid) for pid in already}
        stuck = [
            pid for pid, age in ages.items()
            if age is not None and age >= COMET_STARTUP_WINDOW
        ]
        if not stuck:
            # Starting, migrating, or simply unreadable: DowFlow has no proof it
            # is wedged, and a wrong kill costs the database.
            known = [age for age in ages.values() if age is not None]
            detail = f"{min(known):.0f} s old" if known else "age unknown"
            log.info(
                "[film] Comet (pid %s) is not answering yet (%s), leaving it alone",
                already[0],
                detail,
            )
            hint = _comet_log_tail()
            if hint:
                log.info("[film] Comet log: %s", hint)
            return None
        log.warning(
            "[film] Comet (pid %s) has been alive %.0f min without answering, closing it",
            already[0],
            min(ages[pid] or 0.0 for pid in stuck) / 60.0,
        )
        for pid in stuck:
            if not _stop_process(pid, COMET_STOP_TIMEOUT):
                # Starting a second writer on the same SQLite file is worse than
                # making the user close the stuck one themselves.
                log.error(
                    "[film] Comet (pid %d) could not be stopped, not starting a second one",
                    pid,
                )
                return "Comet is stuck and could not be stopped. End it in the Task Manager, then retry."
            log.info("[film] Stopped the stuck Comet (pid %d)", pid)
        # Give Windows a moment to release the port before the new process binds it.
        time.sleep(0.5)
    if python is None:
        return "Comet has no Python environment yet. Run `uv sync` inside the Comet folder."
    _repair_comet_env(directory / ".env")
    _enable_default_comet_scrapers(directory / ".env")
    _patch_comet_mediaflow_fcntl(directory)
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUNBUFFERED"] = "1"
    log_path = BASE_DIR / "logs" / "film-comet.log"
    try:
        log_offset = log_path.stat().st_size
    except OSError:
        log_offset = 0
    try:
        process = _spawn(
            "comet", [str(python), "-m", "comet.main"], directory, environment
        )
    except OSError as error:
        log.error("[film] Comet could not start: %s", error)
        return f"Comet could not start: {error}"
    if isinstance(process, subprocess.Popen):
        # A Comet that exits at once (port already taken, broken database)
        # used to be reported as started: the Movies page kept waiting for
        # streams that could never arrive. Show its own error instead.
        try:
            code = process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            code = None
        if code is not None:
            detail = _comet_log_tail(log_offset)
            message = f"Comet stopped at startup (code {code})"
            if detail:
                message = f"{message}: {detail}"
            log.error("[film] %s", message)
            return message
    return None


def _start_extension(running: bool | None = None) -> str | None:
    """Start DowFlow Extension as the local Stremio addon.

    It is a separate process so a failure in the addon cannot take Stremio or
    Comet down with it.  The extension only calls Comet over loopback; it does
    not import or copy Comet's GPL code.
    """
    if running is None:
        running = responds(EXTENSION_MANIFEST)
    if running:
        return None

    if not (EXTENSION_ROOT / "dowflow_extension" / "__main__.py").is_file():
        return "DowFlow Extension folder not found in this checkout."

    python = Path(sys.executable)
    if IS_FROZEN:
        # A frozen DowFlow executable is not a Python interpreter.  A source
        # checkout's environment is used when it is available.
        candidates = (
            BASE_DIR / ".venv" / "Scripts" / "python.exe",
            BASE_DIR / ".venv" / "bin" / "python",
        )
        python = next((candidate for candidate in candidates if candidate.is_file()), python)
    if not python.is_file():
        return "DowFlow Extension needs Python; no interpreter was found."

    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["DOWFLOW_DB"] = str(BASE_DIR / "dowflow.db")
    environment["DOWFLOW_EXTENSION_PORT"] = str(EXTENSION_PORT)
    try:
        _spawn(
            "dowflow-extension",
            [str(python), "-m", "dowflow_extension"],
            EXTENSION_ROOT,
            environment,
        )
    except OSError as error:
        log.error("[film] DowFlow Extension could not start: %s", error)
        return f"DowFlow Extension could not start: {error}"
    return None


def _newest_mtime(folder: Path) -> float:
    newest = 0.0
    for root, _directories, files in os.walk(folder):
        for name in files:
            try:
                newest = max(newest, (Path(root) / name).stat().st_mtime)
            except OSError:
                continue
    return newest


def _stremio_patch_sha256() -> str | None:
    """The DowFlow patch checksum the bundle must have been built from."""
    try:
        data = json.loads(
            (SOURCE_DIR / "stremio" / "UPSTREAM.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    digest = str(data.get("patch_sha256") or "").strip()
    return digest or None


def _stremio_bundle_is_current(directory: Path) -> bool:
    """True when the bundle exists and matches the versioned fork patch.

    A pull updates ``stremio/patches`` but not the ignored checkout, so a
    bundle built before the pull would keep serving the old player.  Without a
    fork definition (a stripped copy) the bundle only needs to exist.
    """
    index = directory / "build" / "index.html"
    if not index.is_file():
        return False
    expected = _stremio_patch_sha256()
    if expected is None:
        return True
    try:
        stamped = (index.parent / STREMIO_PATCH_STAMP).read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        return False
    return stamped == expected


def _stremio_web_bundle(directory: Path) -> Path | None:
    """The prebuilt bundle, when it exists and is not older than the sources."""
    index = directory / "build" / "index.html"
    if not index.is_file():
        return None
    # Not index.html: its content rarely changes, so a rebuild leaves it alone
    # and the bundle would look stale for ever. The newest emitted file is the
    # real date of the build.
    built_at = _newest_mtime(index.parent)
    if built_at == 0.0:
        return None
    source_at = max(_newest_mtime(directory / "src"), _newest_mtime(directory / "assets"))
    if source_at > built_at:
        log.warning(
            "[film] Stremio bundle is older than its sources: run `npm run build` in %s, using the dev server for now",
            directory,
        )
        return None
    return index.parent


def _start_stremio_web(running: bool | None = None) -> str | None:
    if running is None:
        running = responds(STREMIO_WEB_PROBE, insecure=True)
    if running:
        return None
    directory = stremio_web_dir()
    if directory is None:
        return "Stremio folder not found. Set DOWFLOW_STREMIO_WEB_DIR to its checkout."
    # A packaged DowFlow has no interpreter of its own to run the small server
    # with (sys.executable would be DowFlow itself), so it keeps the dev server.
    bundle = _stremio_web_bundle(directory) if not IS_FROZEN else None
    if bundle is not None and FILM_WEB_SERVER.is_file():
        # A fresh bundle opens in about a second; this is the normal path.
        try:
            _spawn(
                "stremio-web",
                [
                    sys.executable,
                    str(FILM_WEB_SERVER),
                    "--root",
                    str(bundle),
                    "--port",
                    str(STREMIO_WEB_PORT),
                ],
                BASE_DIR,
            )
        except OSError as error:
            log.error("[film] Stremio could not start: %s", error)
            return f"Stremio could not start: {error}"
        return None
    cli = directory / "node_modules" / "webpack-cli" / "bin" / "cli.js"
    if not cli.is_file():
        return "Stremio dependencies are missing. Run `pnpm install` inside its folder."
    node = shutil.which("node")
    if node is None:
        return "Node.js is not available. Install Node.js 22 or newer."
    try:
        _spawn("stremio-web", [node, str(cli), "serve", "--mode", "development"], directory)
    except OSError as error:
        log.error("[film] Stremio could not start: %s", error)
        return f"Stremio could not start: {error}"
    return None


# ── First-launch setup (used by launcher.py, before the server starts) ───────


def _failure_detail(result: subprocess.CompletedProcess) -> str:
    """The useful last lines of a failed command.

    webpack prints hundreds of progress lines, so taking the last three lines
    showed `100%` and hid the error.  Progress lines are dropped first.
    """
    lines = [
        line.strip()
        for line in (result.stdout or "").splitlines()
        + (result.stderr or "").splitlines()
        if line.strip() and "webpack.Progress" not in line
    ]
    tail = lines[-8:] or (result.stderr or result.stdout or "").strip().splitlines()[-8:]
    return " | ".join(line[:200] for line in tail)


def _run_step(command: list[str], cwd: Path, timeout: float = 1800.0) -> tuple[bool, str]:
    """Run one setup command quietly; its output is only shown on failure."""
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd),
            check=False,
            timeout=timeout,
            capture_output=True,
            text=True,
            errors="replace",
            env=_child_environment(),
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if result.returncode == 0:
        return True, ""
    return False, _failure_detail(result)


def _stremio_tooling_problem() -> str | None:
    """The Git + Node.js + pnpm requirement shared by every Stremio preparation."""
    if shutil.which("git") is None:
        return (
            "Stremio needs Git to download its sources; install Git "
            "(winget install --id Git.Git -e) and launch again."
        )
    if shutil.which("node") is None:
        return "Stremio needs Node.js 22 or newer; install it and launch again."
    pnpm = _pnpm_command()
    if pnpm is None:
        return (
            "Stremio needs pnpm; install it "
            "(winget install --id pnpm.pnpm -e or npm install -g pnpm) and launch again."
        )
    problem = _pnpm_version_problem(pnpm)
    if problem:
        return problem
    return None


def _stremio_fork_checkout_ready(directory: Path) -> bool:
    """True when ``directory`` is the pinned DowFlow fork checkout.

    The fork script moves a checkout to the pinned commit.  That is right for
    the fork it produced, but a developer's checkout must keep its own HEAD,
    so a rebuild only runs when the checkout is already pinned.
    """
    try:
        data = json.loads(
            (SOURCE_DIR / "stremio" / "UPSTREAM.json").read_text(encoding="utf-8")
        )
        commit = str(data.get("commit") or "")
    except (OSError, ValueError):
        return False
    if not commit:
        return False
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except OSError:
        return False
    return result.returncode == 0 and result.stdout.strip() == commit


def ensure_runtime(notify) -> list[str]:
    """Check the Movies / Series projects and install what is missing.

    Comet and Stremio are two independent services: each one keeps its own
    dependencies, and their output never reaches the DowFlow console.
    """
    problems: list[str] = []
    films_root = SOURCE_DIR / "films"
    web_dir = films_root / "stremio-web"
    comet = films_root / "comet"
    try:
        films_root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return [f"The films folder could not be created: {error}"]

    # Stremio is the DowFlow fork, not upstream: the pinned commit and the
    # patch in stremio/ carry the whole Movies / Series UI, and its built
    # bundle is what starts in about a second.  A fresh clone used to get plain
    # upstream Stremio with no patch and no bundle, so its page looked
    # incomplete and a webpack dev server rebuilt the sources on every visit.
    fork_script = SOURCE_DIR / "scripts" / "build_stremio_fork.py"
    clone_targets = [(comet, COMET_REPO, "Comet")]
    if not fork_script.is_file():
        # A stripped copy has no fork definition: keep the upstream fallback.
        clone_targets.insert(0, (web_dir, STREMIO_REPO, "Stremio"))

    for path, repo, label in clone_targets:
        if path.is_dir() and any(path.iterdir()):
            continue
        git = shutil.which("git")
        if git is None:
            problems.append(
                f"{label} is missing and Git is not installed. "
                "Install Git (winget install --id Git.Git -e) and launch again."
            )
            continue
        notify(
            f"[SETUP] Downloading {label} (first launch only, "
            "this can take several minutes)..."
        )
        with console_progress.spinning(f"Downloading {label}"):
            ok, detail = _run_step(
                [git, "clone", "--depth", "1", repo, str(path)], films_root
            )
        if not ok:
            problems.append(f"{label} could not be downloaded: {detail}")

    # Stremio web: the pinned fork and its bundle.  The fork script clones the
    # pinned commit, applies the DowFlow patch and builds the bundle.  It is
    # run on an existing checkout only when that checkout is the pinned fork:
    # a developer's checkout keeps its own HEAD and work in progress.  A
    # checkout whose build failed used to keep its folder without a bundle,
    # and the Movies page stayed black on every later launch.
    bundle_ready = _stremio_bundle_is_current(web_dir)
    if fork_script.is_file() and not bundle_ready:
        checkout_missing = not (web_dir / "package.json").is_file()
        if checkout_missing or _stremio_fork_checkout_ready(web_dir):
            problem = _stremio_tooling_problem()
            if problem:
                problems.append(problem)
            else:
                notify(
                    "[SETUP] Building the DowFlow Stremio fork "
                    "(this can take a few minutes)..."
                )
                with console_progress.spinning("Building the DowFlow Stremio fork"):
                    ok, detail = _run_step(
                        [sys.executable, str(fork_script)], SOURCE_DIR
                    )
                if not ok:
                    problems.append(
                        f"The DowFlow Stremio fork could not be built: {detail}"
                    )
        elif web_dir.is_dir():
            problems.append(
                "The Stremio checkout in films/stremio-web is not the pinned "
                "DowFlow fork, so its player bundle was not rebuilt."
            )

    # Comet: its own Python environment, independent from DowFlow's.
    if comet.is_dir():
        if not (comet / ".env").is_file() and (comet / ".env-sample").is_file():
            try:
                shutil.copyfile(comet / ".env-sample", comet / ".env")
                _repair_comet_env(comet / ".env")
                _enable_default_comet_scrapers(comet / ".env")
                notify("[SETUP] Created Comet's .env from .env-sample.")
            except OSError as error:
                problems.append(f"Comet's .env could not be created: {error}")
        elif (comet / ".env").is_file():
            # A .env copied by an older version still carries the empty JSON
            # list that stops Comet from starting; repair it in place.
            _repair_comet_env(comet / ".env")
            _enable_default_comet_scrapers(comet / ".env")
        if not (comet / ".venv").is_dir():
            uv = shutil.which("uv")
            if uv is None:
                problems.append(
                    "Comet needs uv; install it "
                    "(winget install --id astral-sh.uv -e or pip install uv) and launch again."
                )
            else:
                notify("[SETUP] Installing Comet dependencies (uv sync)...")
                with console_progress.spinning(
                    "Installing Comet dependencies (uv sync)"
                ):
                    ok, detail = _run_step([uv, "sync", "--python", "3.13"], comet)
                if not ok:
                    problems.append(f"Comet dependencies could not be installed: {detail}")

    # The Streaming Server plays Movies / Series torrents.  It is a
    # requirement like FFmpeg: installed without asking on the first launch.
    if streaming_server_dir() is None:
        notify("[SETUP] Installing the Stremio Streaming Server...")
        with console_progress.spinning("Installing the Stremio Streaming Server"):
            error = install_streaming_server()
        if error:
            problems.append(
                f"The Stremio Streaming Server could not be installed: {error}"
            )

    return problems


# ── Public API used by the Flask route ───────────────────────────────────────


def ensure_service(name: str) -> str | None:
    """Start one Movies / Series service by its public status name."""
    starters = {
        "streaming_server": _start_streaming_server,
        "comet": _start_comet,
        "stremio_web": _start_stremio_web,
        "dowflow_extension": _start_extension,
    }
    starter = starters.get(name)
    if starter is None:
        return f"service inconnu: {name}"
    return starter()


def ensure_stack() -> list[str]:
    """Start every service of the Movies / Series app that is not up yet."""
    from platform_support import is_android

    if is_android():
        # Stremio, Comet and the Streaming Server ship Windows binaries and a
        # Node/Rust toolchain: keep Android from downloading them on startup.
        return ["Movies / Series (Stremio, Comet) is available on Windows only."]
    errors: list[str] = []
    # The page and the Stremio mount can both call this at launch: probe and
    # start once, so two Comet processes are never spawned on the same port.
    with _STACK_START_LOCK:
        # A refused connection costs Windows two seconds, so the services are
        # probed at once here and the result is handed to each starter instead
        # of each one waiting its turn on the same closed ports.
        streaming_running, comet_running, extension_running, stremio_running = _probe_all()
        starters = [
            (_start_streaming_server, streaming_running),
            (_start_comet, comet_running),
        ]
        if not _central_mode():
            starters.extend(
                (
                    (_start_extension, extension_running),
                    (_start_stremio_web, stremio_running),
                )
            )
        for starter, running in starters:
            try:
                error = starter(running)
            except Exception as exc:  # a missing folder or a broken checkout
                log.error("[film] Service start failed: %s", exc, exc_info=True)
                error = str(exc)
            if error:
                errors.append(error)
    # Never delay the Movies window: a server that was just started may take a
    # few seconds to answer, and the tuning is only useful once it is up.
    threading.Thread(target=_apply_streaming_tuning, daemon=True).start()
    return errors


def _probe_all() -> tuple[bool, bool, bool, bool]:
    """Probe the four services at once so a slow one does not delay the rest."""
    results = [False, False, False, False]

    def probe(index: int, url: str, insecure: bool) -> None:
        # Windows silently drops connections to a closed local port, so a dead
        # service costs the whole timeout; a live one answers in milliseconds.
        results[index] = responds(url, insecure=insecure, timeout=0.6)

    jobs = [
        (0, STREAMING_SERVER_SETTINGS, False),
        (1, COMET_MANIFEST, False),
    ]
    if not _central_mode():
        jobs.extend(
            [
                (2, EXTENSION_MANIFEST, False),
                (3, STREMIO_WEB_PROBE, True),
            ]
        )
    threads = [
        threading.Thread(target=probe, args=job, daemon=True)
        for job in jobs
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results[0], results[1], results[2], results[3]


def status() -> dict:
    """Report which part of the Movies / Series stack is answering."""
    streaming_running, comet_running, extension_running, stremio_running = _probe_all()
    stremio_dir = stremio_web_dir()
    central = _central_mode()
    # The central server serves the player from films/stremio-web/build, or
    # from the prebuilt bundle an installed edition ships: a checkout without
    # its bundle cannot show anything.  The legacy mode keeps its dev server,
    # which compiles from the sources themselves.
    if central:
        stremio_available = bool(
            (stremio_dir and (stremio_dir / "build" / "index.html").is_file())
            or _packaged_stremio_bundle()
        )
    else:
        stremio_available = stremio_dir is not None
    ready = streaming_running and comet_running and stremio_available
    if not central:
        ready = ready and extension_running and stremio_running
    comet_directory = comet_dir()
    comet_available = bool(
        comet_directory is not None and _comet_python(comet_directory) is not None
    )
    return {
        "ready": ready,
        "url": _stremio_public_url(),
        "streaming_server_url": _streaming_public_url(),
        "central": central,
        "services": {
            "streaming_server": {
                "label": "Stremio Streaming Server",
                "running": streaming_running,
                "available": streaming_server_dir() is not None,
                "install": streaming_server_install_status(),
                "ffmpeg_setup": _streaming_ffmpeg_status(),
            },
            "comet": {
                "label": "Comet (torrent engine)",
                "running": comet_running,
                "available": comet_available,
                "install": comet_install_status(),
                "auto_install": bool(IS_FROZEN),
            },
            "dowflow_extension": {
                "label": "DowFlow Extension (Stremio addon)",
                "running": extension_running or _central_mode(),
                "available": (EXTENSION_ROOT / "dowflow_extension" / "__main__.py").is_file(),
                "in_process": _central_mode(),
            },
            "stremio_web": {
                "label": "Stremio (DowFlow fork)",
                "running": stremio_running or _central_mode(),
                "available": stremio_available,
                "in_process": _central_mode(),
            },
        },
    }
