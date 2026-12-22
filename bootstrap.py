"""Download required native tools beside a frozen DowFlow executable."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen

from config import (
    IS_FROZEN,
    SUBPROCESS_CREATION_FLAGS,
    configure_runtime_paths,
    get_app_scope,
    get_bin_folder,
    get_download_path,
)
from logger import get_logger

log = get_logger("bootstrap")

FFMPEG_ARCHIVE_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_CHECKSUM_URL = FFMPEG_ARCHIVE_URL + ".sha256"
NODE_VERSION = "22.14.0"
NODE_ARCHIVE_NAME = f"node-v{NODE_VERSION}-win-x64.zip"
NODE_ARCHIVE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE_NAME}"
NODE_CHECKSUM_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/SHASUMS256.txt"
_PROGRESS_LOCK = threading.Lock()
_PROGRESS = {
    "status": "pending",
    "percent": 0,
    "stage": "Waiting for dependency check",
    "error": None,
}
_DEPENDENCY_THREAD: threading.Thread | None = None


def dependency_progress() -> dict[str, object]:
    with _PROGRESS_LOCK:
        return dict(_PROGRESS)


def _set_progress(
    percent: int,
    stage: str,
    status: str = "loading",
    error: str | None = None,
) -> None:
    with _PROGRESS_LOCK:
        _PROGRESS.update(
            status=status,
            percent=max(0, min(100, percent)),
            stage=stage,
            error=error,
        )


def _dependency_worker() -> None:
    try:
        ensure_external_dependencies(_set_progress)
    except Exception as error:
        log.error("External dependency setup failed: %s", error, exc_info=True)
        _set_progress(100, "Dependency setup failed", status="failed", error=str(error))
    else:
        from utils import clear_ffmpeg_cache

        clear_ffmpeg_cache()
        _set_progress(100, "Ready", status="ready")


def start_dependency_setup(force: bool = False) -> threading.Thread | None:
    """Start verification and installation without blocking the Flask server.

    Only editions that download video/audio need FFmpeg, Node and Chromium.
    The Whole menu, Video and Movies / Series setups ship these shared tools;
    the Movies / Series player downloads through the same engine as Video.
    Music (Liner) and Anime ship no media tools by design, so their runtime
    must never start a 200 MB download.
    """
    global _DEPENDENCY_THREAD
    if not IS_FROZEN:
        return None
    if get_app_scope() not in {"all", "video", "film"}:
        _set_progress(100, "Media tools are not required for this edition", status="ready")
        return None
    with _PROGRESS_LOCK:
        if _DEPENDENCY_THREAD is not None and _DEPENDENCY_THREAD.is_alive():
            return _DEPENDENCY_THREAD
        if _PROGRESS["status"] == "ready" and not force:
            return _DEPENDENCY_THREAD
        _PROGRESS.update(
            status="loading",
            percent=0,
            stage="Checking media tools",
            error=None,
        )
        _DEPENDENCY_THREAD = threading.Thread(
            target=_dependency_worker,
            name="dowflow-dependencies",
            daemon=True,
        )
        _DEPENDENCY_THREAD.start()
        return _DEPENDENCY_THREAD


def _read_url(
    url: str,
    destination: Path | None = None,
    progress_callback=None,
) -> bytes:
    request = Request(url, headers={"User-Agent": "DowFlow/1.0"})
    with urlopen(request, timeout=60) as response:
        if destination is None:
            return response.read()
        total = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        with destination.open("wb") as handle:
            while chunk := response.read(1024 * 1024):
                handle.write(chunk)
                downloaded += len(chunk)
                if progress_callback is not None and total:
                    progress_callback(min(100, downloaded * 100 // total))
        if progress_callback is not None:
            progress_callback(100)
    return b""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_zip_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path) -> None:
    temporary = target.with_suffix(target.suffix + ".tmp")
    with archive.open(member) as source, temporary.open("wb") as destination:
        shutil.copyfileobj(source, destination, length=1024 * 1024)
    temporary.replace(target)


def _install_ffmpeg(bin_folder: Path | None = None, progress_callback=None) -> str:
    bin_folder = bin_folder or get_bin_folder()
    log.info("Downloading FFmpeg into %s", bin_folder)
    with tempfile.TemporaryDirectory(prefix="dowflow-ffmpeg-") as temporary:
        archive_path = Path(temporary) / "ffmpeg.zip"
        expected = _read_url(FFMPEG_CHECKSUM_URL).decode("ascii", errors="ignore")
        expected_hash = next(
            (word.lower() for word in expected.split() if len(word) == 64 and all(c in "0123456789abcdefABCDEF" for c in word)),
            None,
        )
        if expected_hash is None:
            raise RuntimeError("The official FFmpeg checksum could not be read.")

        _read_url(
            FFMPEG_ARCHIVE_URL,
            archive_path,
            progress_callback=progress_callback,
        )
        if _sha256(archive_path) != expected_hash:
            raise RuntimeError("FFmpeg checksum mismatch; the archive was not installed.")

        found: set[str] = set()
        with zipfile.ZipFile(archive_path) as archive:
            ffmpeg_member = next(
                (
                    member
                    for member in archive.infolist()
                    if PurePosixPath(member.filename).name.lower() == "ffmpeg.exe"
                ),
                None,
            )
            if ffmpeg_member is None:
                raise RuntimeError("The FFmpeg archive did not contain ffmpeg.exe.")
            source_bin = PurePosixPath(ffmpeg_member.filename).parent
            for member in archive.infolist():
                member_path = PurePosixPath(member.filename)
                name = member_path.name.lower()
                if (
                    member_path.parent == source_bin
                    and (name in {"ffmpeg.exe", "ffprobe.exe"} or member_path.suffix.lower() == ".dll")
                    and not member.is_dir()
                ):
                    _copy_zip_member(archive, member, bin_folder / name)
                    if name in {"ffmpeg.exe", "ffprobe.exe"}:
                        found.add(name)
        if found != {"ffmpeg.exe", "ffprobe.exe"}:
            raise RuntimeError("The FFmpeg archive did not contain ffmpeg.exe and ffprobe.exe.")
        (bin_folder / ".ffmpeg.sha256").write_text(expected_hash, encoding="ascii")
        return expected_hash


def _install_playwright_node(bin_folder: Path | None = None, progress_callback=None) -> None:
    """Install the small external Node runtime used by Playwright's CLI driver."""
    if os.name != "nt":
        return
    bin_folder = bin_folder or get_bin_folder()
    node_binary = bin_folder / "node.exe"
    if node_binary.is_file():
        return
    # Installs made before the direct layout kept node.exe under tools/node.
    # Keep using it instead of downloading the same runtime again (and make
    # the offline repair path work).
    legacy_node = bin_folder / "node" / "node.exe"
    if legacy_node.is_file():
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(legacy_node)
        return
    log.info("Downloading Node.js %s into %s", NODE_VERSION, bin_folder)
    with tempfile.TemporaryDirectory(prefix="dowflow-node-") as temporary:
        archive_path = Path(temporary) / NODE_ARCHIVE_NAME
        checksums = _read_url(NODE_CHECKSUM_URL).decode("ascii", errors="replace")
        expected_hash = next(
            (
                line.split()[0].lower()
                for line in checksums.splitlines()
                if line.strip().endswith(NODE_ARCHIVE_NAME) and len(line.split()) >= 2
            ),
            None,
        )
        if expected_hash is None:
            raise RuntimeError("The official Node.js checksum could not be read.")
        _read_url(
            NODE_ARCHIVE_URL,
            archive_path,
            progress_callback=(
                lambda value: progress_callback(value)
                if progress_callback is not None else None
            ),
        )
        if _sha256(archive_path) != expected_hash:
            raise RuntimeError("Node.js checksum mismatch; the archive was not installed.")
        with zipfile.ZipFile(archive_path) as archive:
            member = next(
                (item for item in archive.infolist() if PurePosixPath(item.filename).name.lower() == "node.exe"),
                None,
            )
            if member is None:
                raise RuntimeError("The Node.js archive did not contain node.exe.")
            _copy_zip_member(archive, member, node_binary)
    os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(node_binary)


def _chromium_installed(browser_dir: Path) -> bool:
    return browser_dir.is_dir() and any(browser_dir.rglob("chrome.exe"))


def _install_chromium(browser_dir: Path, progress_callback=None) -> None:
    log.info("Downloading Playwright Chromium into %s", browser_dir)
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_dir)
    from playwright._impl._driver import compute_driver_executable

    driver, cli = compute_driver_executable()
    process = subprocess.Popen(
        [str(driver), str(cli), "install", "chromium"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=os.environ.copy(),
        creationflags=SUBPROCESS_CREATION_FLAGS,
    )
    if process.stdout is not None:
        for line in process.stdout:
            match = re.search(r"(\d{1,3})%", line)
            if match and progress_callback is not None:
                progress_callback(75 + int(match.group(1)) * 24 // 100)
    if process.wait() != 0:
        raise RuntimeError("Playwright could not install Chromium.")
    if not _chromium_installed(browser_dir):
        raise RuntimeError("Playwright completed without installing Chromium.")


def _ffmpeg_tools_ready(bin_folder: Path) -> bool:
    return any(
        all((folder / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe"))
        for folder in (bin_folder, bin_folder / "ffmpeg")
    )


def _node_tool_ready(bin_folder: Path) -> bool:
    return any(
        (folder / "node.exe").is_file()
        for folder in (bin_folder, bin_folder / "node")
    )


def bundled_tools_ready() -> bool:
    """Return True when the installer already shipped every native tool.

    Installer builds place FFmpeg, Node and Chromium under <data>/tools and
    write a .tools.ready marker.  Checking only ffmpeg.exe used to accept a
    half-copied tools folder, so the video page said "FFmpeg: OK" while
    YouTube extraction still failed for lack of Node/Chromium.  In that case
    startup must never hit the network.
    """
    if not IS_FROZEN:
        return False
    bin_folder = get_bin_folder()
    if not (bin_folder / ".tools.ready").is_file():
        return False
    if not _ffmpeg_tools_ready(bin_folder) or not _node_tool_ready(bin_folder):
        return False
    browser_folder = (
        bin_folder / "chromium"
        if bin_folder.name.casefold() == "tools"
        else bin_folder / "ms-playwright"
    )
    return _chromium_installed(browser_folder)


def _stremio_service_ready() -> bool:
    try:
        from film_service import streaming_server_dir

        return streaming_server_dir() is not None
    except Exception:
        return False


def _ensure_stremio_service(progress_callback=None) -> None:
    """Install the Stremio Streaming Server on editions that play torrents.

    Movies / Series torrents cannot play without it, so it is a requirement,
    installed without asking like FFmpeg and Node.js.  A failure is logged and
    never blocks the media tools: the Movies page asks again when it opens.
    """
    if get_app_scope() not in {"all", "film"}:
        return
    if _stremio_service_ready():
        return
    log.info("Installing the Stremio Streaming Server...")
    if progress_callback:
        progress_callback(90, "Installing Stremio Streaming Server")

    def report(done: int, total: int) -> None:
        if progress_callback and total and total > 0:
            percent = 90 + min(100, int(done * 100 / total)) * 9 // 100
            progress_callback(percent, "Installing Stremio Streaming Server")

    try:
        from film_service import install_streaming_server

        error = install_streaming_server(report)
    except Exception as exc:
        error = str(exc) or "download failed"
    if error:
        log.warning("The Stremio Streaming Server could not be installed: %s", error)
    else:
        log.info("The Stremio Streaming Server is installed.")


def ensure_external_dependencies(progress_callback=None) -> None:
    """Verify or update FFmpeg and Chromium under the active tools folder."""
    download_root = get_download_path()
    bin_folder = get_bin_folder()
    configure_runtime_paths(download_root)
    if bundled_tools_ready():
        log.info("Bundled media tools are ready in %s", bin_folder)
        _ensure_stremio_service(progress_callback)
        if progress_callback:
            progress_callback(100, "Media tools ready")
        return
    bin_folder.mkdir(parents=True, exist_ok=True)
    browser_dir = (
        bin_folder / "chromium"
        if bin_folder.name.casefold() == "tools"
        else bin_folder / "ms-playwright"
    )

    if progress_callback:
        progress_callback(5, "Checking FFmpeg")
    # Older installers kept FFmpeg in <tools>/ffmpeg.  Read the checksum from
    # the folder that really holds the binaries so an update does not fetch
    # the same 200 MB again just because the layout changed.
    ffmpeg_bin = bin_folder
    for candidate in (bin_folder, bin_folder / "ffmpeg"):
        if all((candidate / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe")):
            ffmpeg_bin = candidate
            break
    installed_ffmpeg_hash = ""
    try:
        installed_ffmpeg_hash = (ffmpeg_bin / ".ffmpeg.sha256").read_text(encoding="ascii").strip()
    except OSError:
        pass
    ffmpeg_ready = all((ffmpeg_bin / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe"))
    try:
        checksum_text = _read_url(FFMPEG_CHECKSUM_URL).decode("ascii", errors="ignore")
    except OSError:
        checksum_text = ""
    latest_ffmpeg_hash = next(
        (word.lower() for word in checksum_text.split() if len(word) == 64 and all(c in "0123456789abcdefABCDEF" for c in word)),
        None,
    )
    if latest_ffmpeg_hash is None:
        if ffmpeg_ready:
            # Offline upgrade from an old layout: the local binaries are
            # usable even when their archive hash was never copied.  Keep
            # them and continue with Node/Chromium instead of aborting, or
            # the video edition stays broken until the network returns.
            latest_ffmpeg_hash = installed_ffmpeg_hash or ""
            log.warning(
                "FFmpeg update check unavailable; keeping the local version."
            )
        else:
            raise RuntimeError("The official FFmpeg checksum could not be read.")
    if not ffmpeg_ready or (
        latest_ffmpeg_hash and installed_ffmpeg_hash != latest_ffmpeg_hash
    ):
        _install_ffmpeg(
            bin_folder,
            (
                lambda value: progress_callback(10 + value * 40 // 100, "Updating FFmpeg")
            )
            if progress_callback
            else None,
        )
    elif progress_callback:
        progress_callback(50, "FFmpeg is up to date")

    if progress_callback:
        progress_callback(55, "Checking Node.js")
    _install_playwright_node(
        bin_folder,
        (lambda value: progress_callback(55 + value * 18 // 100, "Updating Node.js"))
        if progress_callback else None,
    )
    if progress_callback:
        progress_callback(74, "Checking Chromium")
    _install_chromium(
        browser_dir,
        (lambda value: progress_callback(value, "Updating Chromium")) if progress_callback else None,
    )
    if progress_callback:
        progress_callback(97, "Checking Stremio Streaming Server")
    _ensure_stremio_service(progress_callback)
    if progress_callback:
        progress_callback(100, "Ready", status="ready")
    log.success("External dependencies are ready in %s", bin_folder)
