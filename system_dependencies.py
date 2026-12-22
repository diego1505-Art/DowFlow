"""External tools DowFlow needs on Windows, and how to install them.

A fresh Windows profile has Python (started by ``start.bat``) but often no
Git, Node.js, pnpm, uv or FFmpeg.  The launcher checks each tool, asks one
question per missing tool, installs it with WinGet when available or from
its official download otherwise, and prints the manual command for anything
that stays missing.  The Stremio Streaming Server is a requirement too: it
plays Movies / Series torrents, so it is installed without asking.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.request import Request, urlopen

import console_progress
from config import SUBPROCESS_CREATION_FLAGS, get_bin_folder
from film_tooling import (
    MIN_PNPM_MAJOR,
    pnpm_command,
    pnpm_version_problem,
    shim_command,
)

MIN_NODE_MAJOR = 22
INSTALL_TIMEOUT_SECONDS = 900.0
DOWNLOAD_TIMEOUT_SECONDS = 60.0
GIT_RELEASE_URL = "https://api.github.com/repos/git-for-windows/git/releases/latest"
MINIGIT_PATTERN = re.compile(r"MinGit-(?!.*busybox).+-64-bit\.zip")
NODE_INDEX_URL = "https://nodejs.org/dist/index.json"
UV_ARCHIVE_URL = (
    "https://github.com/astral-sh/uv/releases/latest/download/"
    "uv-x86_64-pc-windows-msvc.zip"
)
UV_CHECKSUM_URL = UV_ARCHIVE_URL + ".sha256"


@dataclass(frozen=True)
class Dependency:
    key: str
    label: str
    purpose: str
    winget_id: str
    url: str
    # Installed without asking: a feature the user cannot use at all without
    # it (Movies / Series torrents do not play without the Streaming Server).
    automatic: bool = False

    @property
    def manual(self) -> str:
        return (
            f"winget install --id {self.winget_id} -e "
            "--accept-package-agreements --accept-source-agreements"
        )


def _tool_folders() -> tuple[Path, ...]:
    """Folders where DowFlow keeps the tools it downloads itself."""
    bin_folder = get_bin_folder()
    return (
        bin_folder / "git" / "cmd",
        bin_folder / "node",
        bin_folder / "uv",
        bin_folder,
    )


def _extra_windows_folders() -> list[Path]:
    """Folders where WinGet and the official installers put these tools."""
    if os.name != "nt":
        return []
    environment = os.environ
    candidates: list[Path] = list(_tool_folders())
    named = (
        (environment.get("ProgramFiles"), "Git", "cmd"),
        (environment.get("ProgramFiles(x86)"), "Git", "cmd"),
        (environment.get("LOCALAPPDATA"), "Programs", "Git", "cmd"),
        (environment.get("ProgramFiles"), "nodejs"),
        (environment.get("LOCALAPPDATA"), "Microsoft", "WinGet", "Links"),
        (environment.get("LOCALAPPDATA"), "Microsoft", "WindowsApps"),
        (environment.get("APPDATA"), "npm"),
        (environment.get("LOCALAPPDATA"), "pnpm"),
        (environment.get("USERPROFILE"), ".local", "bin"),
    )
    for base, *parts in named:
        if not base or not base.strip():
            continue
        candidates.append(Path(base) / Path(*parts))
    folders: list[Path] = []
    for folder in candidates:
        if folder.is_dir() and folder not in folders:
            folders.append(folder)
    return folders


def _find_command(name: str) -> str | None:
    """Find a command on PATH or in the folders the installers use."""
    found = shutil.which(name)
    if found:
        return found
    for folder in _extra_windows_folders():
        for suffix in (".exe", ".cmd", ".bat", ""):
            candidate = folder / f"{name}{suffix}"
            if candidate.is_file():
                return str(candidate)
    return None


def refresh_path() -> None:
    """Reload PATH after an install or from DowFlow's own tools, so this
    launch sees the tools."""
    if os.name != "nt":
        return
    parts = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    seen = {part.rstrip("\\/").casefold() for part in parts}
    try:
        import winreg
    except ImportError:
        winreg = None
    if winreg is not None:
        for root, key in (
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
            (winreg.HKEY_CURRENT_USER, "Environment"),
        ):
            try:
                with winreg.OpenKey(root, key) as handle:
                    value, _ = winreg.QueryValueEx(handle, "Path")
            except OSError:
                continue
            for entry in os.path.expandvars(str(value)).split(os.pathsep):
                entry = entry.strip().strip('"')
                if entry and entry.rstrip("\\/").casefold() not in seen:
                    parts.append(entry)
                    seen.add(entry.rstrip("\\/").casefold())
    for folder in _extra_windows_folders():
        text = str(folder)
        if text.rstrip("\\/").casefold() not in seen:
            parts.append(text)
            seen.add(text.rstrip("\\/").casefold())
    os.environ["PATH"] = os.pathsep.join(parts)


def _git_available() -> bool:
    return _find_command("git") is not None


def _node_available() -> bool:
    node = _find_command("node")
    if node is None:
        return False
    try:
        completed = subprocess.run(
            [node, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    match = re.search(r"(\d+)", completed.stdout or "")
    return bool(match) and int(match.group(1)) >= MIN_NODE_MAJOR


def _pnpm_available() -> bool:
    command = pnpm_command()
    return command is not None and pnpm_version_problem(command) is None


def _uv_available() -> bool:
    return _find_command("uv") is not None


def _ffmpeg_available() -> bool:
    from utils import clear_ffmpeg_cache, has_ffmpeg

    clear_ffmpeg_cache()
    return has_ffmpeg()


def _stremio_service_available() -> bool:
    try:
        from film_service import streaming_server_dir

        return streaming_server_dir() is not None
    except Exception:
        return False


DEPENDENCIES: tuple[Dependency, ...] = (
    Dependency(
        key="git",
        label="Git",
        purpose="downloads and updates the Movies / Series projects (Stremio, Comet)",
        winget_id="Git.Git",
        url="https://git-scm.com/download/win",
    ),
    Dependency(
        key="node",
        label="Node.js 22+",
        purpose="builds and runs the Stremio player and DowFlow Music",
        winget_id="OpenJS.NodeJS.LTS",
        url="https://nodejs.org/",
    ),
    Dependency(
        key="pnpm",
        label="pnpm",
        purpose="installs the Stremio player dependencies",
        winget_id="pnpm.pnpm",
        url="https://pnpm.io/installation",
    ),
    Dependency(
        key="uv",
        label="uv",
        purpose="installs Comet's Python environment",
        winget_id="astral-sh.uv",
        url="https://docs.astral.sh/uv/getting-started/installation/",
    ),
    Dependency(
        key="ffmpeg",
        label="FFmpeg",
        purpose="merges video and audio, and converts audio files",
        winget_id="Gyan.FFmpeg",
        url="https://ffmpeg.org/download.html",
    ),
    Dependency(
        key="stremio_service",
        label="Stremio Streaming Server",
        purpose="plays Movies / Series torrents",
        winget_id="Stremio.StremioService",
        url="https://www.stremio.com/download-service",
        automatic=True,
    ),
)

_DETECTORS: dict[str, Callable[[], bool]] = {
    "git": _git_available,
    "node": _node_available,
    "pnpm": _pnpm_available,
    "uv": _uv_available,
    "ffmpeg": _ffmpeg_available,
    "stremio_service": _stremio_service_available,
}


def missing_dependencies() -> list[Dependency]:
    """Return the tools that are not usable on this machine."""
    return [
        dependency
        for dependency in DEPENDENCIES
        if not _DETECTORS[dependency.key]()
    ]


def _winget_available() -> bool:
    return os.name == "nt" and _find_command("winget") is not None


def _winget_command(dependency: Dependency) -> list[str]:
    return [
        _find_command("winget") or "winget",
        "install",
        "--id",
        dependency.winget_id,
        "--exact",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]


def _read_url(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "DowFlow/1.0"})
    with urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
        return response.read()


def _download(url: str, destination: Path, label: str = "file") -> None:
    request = Request(url, headers={"User-Agent": "DowFlow/1.0"})
    with urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response, destination.open(
        "wb"
    ) as handle:
        total_header = response.headers.get("Content-Length")
        total = int(total_header) if total_header and str(total_header).isdigit() else None
        progress = console_progress.DownloadProgress(f"Downloading {label}", total)
        downloaded = 0
        try:
            while chunk := response.read(256 * 1024):
                handle.write(chunk)
                downloaded += len(chunk)
                progress.update(downloaded)
        except BaseException:
            progress.clear()
            raise
        progress.finish(downloaded)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checksum_from_text(text: str) -> str | None:
    match = re.search(r"\b([0-9a-fA-F]{64})\b", text)
    return match.group(1).lower() if match else None


def _extract_zip(archive_path: Path, destination: Path) -> None:
    base = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as bundle:
        for member in bundle.infolist():
            target = (destination / member.filename).resolve()
            if target != base and base not in target.parents:
                raise ValueError(f"Unsafe path in the archive: {member.filename}")
        bundle.extractall(destination)


def _archive_root(extracted: Path, executable: str) -> Path | None:
    candidates = [extracted, *(path for path in extracted.iterdir() if path.is_dir())]
    return next((folder for folder in candidates if (folder / executable).is_file()), None)


def _install_archive(
    url: str,
    checksum: str | None,
    destination: Path,
    executable: str,
    label: str = "archive",
) -> None:
    """Download a zip, check its checksum, then copy it to ``destination``."""
    with tempfile.TemporaryDirectory(prefix="dowflow-tool-") as temporary:
        archive = Path(temporary) / "archive.zip"
        _download(url, archive, label)
        if checksum and _sha256(archive) != checksum.lower():
            raise RuntimeError("checksum mismatch; the archive was not installed.")
        with console_progress.spinning(f"Extracting {label}"):
            extracted = Path(temporary) / "extracted"
            _extract_zip(archive, extracted)
            root = _archive_root(extracted, executable)
            if root is None:
                raise RuntimeError(f"the archive did not contain {executable}.")
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copytree(root, destination, dirs_exist_ok=True)


def _git_archive() -> tuple[str, str | None]:
    """Official MinGit zip for a fresh profile (no installer, no admin)."""
    payload = json.loads(_read_url(GIT_RELEASE_URL).decode("utf-8"))
    asset = next(
        (
            item
            for item in payload.get("assets") or []
            if MINIGIT_PATTERN.fullmatch(str(item.get("name") or ""))
        ),
        None,
    )
    if asset is None:
        raise RuntimeError("Git for Windows did not publish a MinGit archive.")
    name = str(asset["name"])
    url = str(asset.get("browser_download_url") or "")
    if not url:
        raise RuntimeError("Git for Windows did not publish a download link.")
    checksum = None
    digest = str(asset.get("digest") or "")
    if digest.startswith("sha256:"):
        checksum = digest.split(":", 1)[1] or None
    if checksum is None:
        match = re.search(
            re.escape(name) + r"\s*\|\s*([0-9a-fA-F]{64})",
            str(payload.get("body") or ""),
        )
        checksum = match.group(1) if match else None
    return url, checksum


def _node_archive() -> tuple[str, str | None]:
    """Latest Node.js LTS zip (the folder already contains npm and corepack)."""
    releases = json.loads(_read_url(NODE_INDEX_URL).decode("utf-8"))
    for release in releases:
        version = str(release.get("version") or "")
        major = re.match(r"v(\d+)", version)
        if (
            not release.get("lts")
            or major is None
            or int(major.group(1)) < MIN_NODE_MAJOR
        ):
            continue
        name = f"node-{version}-win-x64.zip"
        base = f"https://nodejs.org/dist/{version}"
        checksums = _read_url(f"{base}/SHASUMS256.txt").decode(
            "ascii", errors="replace"
        )
        checksum = next(
            (
                parts[0].lower()
                for parts in (line.split() for line in checksums.splitlines())
                if len(parts) == 2
                and parts[1] == name
                and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0])
            ),
            None,
        )
        return f"{base}/{name}", checksum
    raise RuntimeError(f"no Node.js {MIN_NODE_MAJOR}+ LTS release was found.")


def _uv_archive() -> tuple[str, str | None]:
    checksum = None
    try:
        checksum = _checksum_from_text(
            _read_url(UV_CHECKSUM_URL).decode("ascii", errors="ignore")
        )
    except OSError:
        checksum = None
    return UV_ARCHIVE_URL, checksum


def _install_pnpm_npm(log) -> None:
    refresh_path()
    npm = _find_command("npm")
    if npm is None:
        raise RuntimeError("npm is missing; install Node.js first.")
    log("[SETUP] Installing pnpm with npm...")
    try:
        with console_progress.spinning("Installing pnpm with npm"):
            completed = subprocess.run(
                [*shim_command(npm), "install", "-g", f"pnpm@{MIN_PNPM_MAJOR}"],
                check=False,
                timeout=INSTALL_TIMEOUT_SECONDS,
            )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(str(error)) from error
    if completed.returncode != 0:
        raise RuntimeError(f"npm exited with code {completed.returncode}.")


def _install_from_download(dependency: Dependency, log) -> None:
    """Install one tool from its official archive, without WinGet."""
    bin_folder = get_bin_folder()
    if dependency.key == "git":
        url, checksum = _git_archive()
        _install_archive(url, checksum, bin_folder / "git", "cmd/git.exe", "Git")
    elif dependency.key == "node":
        url, checksum = _node_archive()
        _install_archive(url, checksum, bin_folder / "node", "node.exe", "Node.js")
    elif dependency.key == "pnpm":
        _install_pnpm_npm(log)
    elif dependency.key == "uv":
        url, checksum = _uv_archive()
        _install_archive(url, checksum, bin_folder / "uv", "uv.exe", "uv")
    elif dependency.key == "ffmpeg":
        from bootstrap import _install_ffmpeg

        bin_folder.mkdir(parents=True, exist_ok=True)
        progress = console_progress.DownloadProgress("Downloading FFmpeg")
        try:
            _install_ffmpeg(bin_folder, progress.update_percent)
        except BaseException:
            progress.clear()
            raise
        progress.finish()
    elif dependency.key == "stremio_service":
        from film_service import install_streaming_server

        progress = console_progress.DownloadProgress(
            "Downloading Stremio Streaming Server"
        )
        try:
            error = install_streaming_server(progress.update)
        except BaseException:
            progress.clear()
            raise
        if error:
            progress.clear()
            raise RuntimeError(error)
        progress.finish()
    else:
        raise RuntimeError(f"no download is known for {dependency.key}.")


def _log_manual_instructions(missing: list[Dependency], log) -> None:
    for dependency in missing:
        log(f"  - {dependency.label}:")
        log(f"      {dependency.manual}")
        log(f"      Or download it from: {dependency.url}")


def _install_with_winget(dependency: Dependency, log) -> bool:
    log(f"[SETUP] Installing {dependency.label} with WinGet...")
    try:
        completed = subprocess.run(
            _winget_command(dependency),
            check=False,
            timeout=INSTALL_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        log(f"[WARNING] {dependency.label} could not be installed: {error}")
        return False
    if completed.returncode != 0:
        log(
            f"[WARNING] WinGet could not install {dependency.label} "
            f"(code {completed.returncode})."
        )
        return False
    refresh_path()
    return True


def _download_install(dependency: Dependency, log) -> bool:
    log(f"[SETUP] Installing {dependency.label} from its official download...")
    try:
        _install_from_download(dependency, log)
    except Exception as error:  # a failed download must not stop DowFlow
        log(f"[WARNING] {dependency.label} could not be installed: {error}")
        return False
    refresh_path()
    return True


def _install(dependency: Dependency, log) -> bool:
    if _winget_available():
        return _install_with_winget(dependency, log)
    return _download_install(dependency, log)


def ensure_system_dependencies(log, confirm) -> list[str]:
    """Detect missing tools, ask for each one, and explain the rest.

    ``log`` prints one console line and ``confirm`` asks a yes/no question.
    Returns the keys of the tools that are still missing afterwards.
    """
    labels = ", ".join(dependency.label for dependency in DEPENDENCIES)
    log(f"[SETUP] Checking required tools ({labels})...")
    # Add DowFlow's own tools folder so later checks (Git, Node, uv, FFmpeg)
    # also see tools installed during a previous launch.
    refresh_path()
    missing = missing_dependencies()
    if not missing:
        log("[OK] Required tools are installed.")
        return []

    log("[WARNING] Missing tools:")
    for dependency in missing:
        log(f"  - {dependency.label}: {dependency.purpose}.")
    if not _winget_available():
        log("[INFO] WinGet is not available: DowFlow will use the official downloads.")

    for dependency in missing:
        if dependency.automatic:
            # A requirement the feature cannot work without: no question.
            _download_install(dependency, log)
        elif confirm(f"Install {dependency.label} now? [O/n] "):
            _install(dependency, log)
        else:
            log(f"[INFO] {dependency.label} skipped.")

    still_missing = missing_dependencies()
    still_keys = {dependency.key for dependency in still_missing}
    installed = [
        dependency.label
        for dependency in missing
        if dependency.key not in still_keys
    ]
    if installed:
        log(f"[OK] Installed and ready: {', '.join(installed)}.")
    if still_missing:
        log("[WARNING] Still missing:")
        _log_manual_instructions(still_missing, log)
        log(
            "[INFO] DowFlow will start now; the features that need these tools "
            "will not work until they are installed."
        )
    else:
        log("[OK] Required tools are installed.")
    return [dependency.key for dependency in still_missing]
