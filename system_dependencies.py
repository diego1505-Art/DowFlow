"""External tools DowFlow needs on Windows, and how to install them.

A fresh Windows profile has Python (started by ``start.bat``) but often no
Git, Node.js, pnpm, uv, FFmpeg or Stremio Streaming Server.  The launcher
lists each missing tool with the feature that needs it, offers one WinGet
installation, and prints the exact manual command for anything that stays
missing.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from config import SUBPROCESS_CREATION_FLAGS

MIN_NODE_MAJOR = 22
INSTALL_TIMEOUT_SECONDS = 900.0


@dataclass(frozen=True)
class Dependency:
    key: str
    label: str
    purpose: str
    winget_id: str
    url: str

    @property
    def manual(self) -> str:
        return (
            f"winget install --id {self.winget_id} -e "
            "--accept-package-agreements --accept-source-agreements"
        )


def _extra_windows_folders() -> list[Path]:
    """Folders where WinGet and the official installers put these tools."""
    if os.name != "nt":
        return []
    environment = os.environ
    candidates = (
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
    folders: list[Path] = []
    for base, *parts in candidates:
        if not base or not base.strip():
            continue
        folder = Path(base) / Path(*parts)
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
    """Reload PATH after WinGet changed it, so this launch sees the new tools."""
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
    from film_tooling import pnpm_command

    return pnpm_command() is not None


def _uv_available() -> bool:
    return _find_command("uv") is not None


def _streaming_server_available() -> bool:
    from film_service import streaming_server_dir

    return streaming_server_dir() is not None


def _ffmpeg_available() -> bool:
    from utils import clear_ffmpeg_cache, has_ffmpeg

    clear_ffmpeg_cache()
    return has_ffmpeg()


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
        key="streaming-server",
        label="Stremio Streaming Server",
        purpose="plays Movies / Series torrents (installed as Stremio Service)",
        winget_id="Stremio.StremioService",
        url="https://www.stremio.com/download-service",
    ),
    Dependency(
        key="ffmpeg",
        label="FFmpeg",
        purpose="merges video and audio, and converts audio files",
        winget_id="Gyan.FFmpeg",
        url="https://ffmpeg.org/download.html",
    ),
)

_DETECTORS: dict[str, Callable[[], bool]] = {
    "git": _git_available,
    "node": _node_available,
    "pnpm": _pnpm_available,
    "uv": _uv_available,
    "streaming-server": _streaming_server_available,
    "ffmpeg": _ffmpeg_available,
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
        "winget",
        "install",
        "--id",
        dependency.winget_id,
        "--exact",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]


def _log_manual_instructions(missing: list[Dependency], log) -> None:
    for dependency in missing:
        log(f"  - {dependency.label}:")
        log(f"      {dependency.manual}")
        log(f"      Or download it from: {dependency.url}")


def _install(dependency: Dependency, log) -> bool:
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


def ensure_system_dependencies(log, confirm) -> list[str]:
    """Detect missing tools, offer to install them, and explain the rest.

    ``log`` prints one console line and ``confirm`` asks a yes/no question.
    Returns the keys of the tools that are still missing afterwards.
    """
    labels = ", ".join(dependency.label for dependency in DEPENDENCIES)
    log(f"[SETUP] Checking required tools ({labels})...")
    missing = missing_dependencies()
    if not missing:
        log("[OK] Required tools are installed.")
        return []

    log("[WARNING] Missing tools:")
    for dependency in missing:
        log(f"  - {dependency.label}: {dependency.purpose}.")

    if not _winget_available():
        log("[INFO] WinGet is not available: install the missing tools manually:")
        _log_manual_instructions(missing, log)
        return [dependency.key for dependency in missing]

    log("[INFO] DowFlow can install the missing tools now with WinGet.")
    if not confirm("Install the missing tools now? [y/N] "):
        log("[INFO] Nothing was installed. Install the missing tools manually:")
        _log_manual_instructions(missing, log)
        log(
            "[INFO] DowFlow will start now; the features that need these tools "
            "will not work until they are installed."
        )
        return [dependency.key for dependency in missing]

    for dependency in missing:
        _install(dependency, log)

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
    else:
        log("[OK] Required tools are installed.")
    return [dependency.key for dependency in still_missing]
