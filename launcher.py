"""DowFlow's single-console launcher.

``start.bat`` starts this file once. The launcher keeps everything in that one
console: the GitHub project update, the virtual-environment and dependency
checks, then the Flask server with its live logs. The window stays open while
the server runs and reports what happened when it stops.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import console_progress
from build_export import liner_sources_are_built
from build_export import newest_mtime as _newest_mtime
from config import SUBPROCESS_CREATION_FLAGS, get_data_root
from film_tooling import child_environment, shim_command
from parent_watchdog import (
    breakaway_flags,
    contain_process_tree,
    install_console_shutdown,
    run_cleanup_with_fallback,
)
from platform_support import is_android, open_in_browser

APP_VERSION = "V16"
GITHUB_REPOSITORY = "https://github.com/diego1505-Art/DowFlow.git"
GITHUB_BRANCH = "main"
UPDATE_MARKER = ".dowflow-commit"
DEPS_FLAG = "deps_ok.flag"
DEPS_MAX_AGE_SECONDS = 24 * 60 * 60
PORT_ATTEMPTS = 20
PRESERVED_NAMES = frozenset(
    name.casefold()
    for name in (
        ".venv",
        "bin",
        "downloads",
        "logs",
        "build-work",
        "build-output",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".git",
        "config.json",
        "dowflow.db",
        "dowflow.db-wal",
        "dowflow.db-shm",
        "dowflow-reliability.db",
        "dowflow-reliability.db-wal",
        "dowflow-reliability.db-shm",
        "dowflow-sources.db",
        "dowflow-sources.db-wal",
        "dowflow-sources.db-shm",
        "dowflow_music_index.json",
        "film-library.json",
        "film-ui.json",
        "data",
        "films",
        # Streaming Server FFmpeg libraries downloaded once into the project:
        # a ZIP update deleted them, so the next launch downloaded them again
        # and restarted the Streaming Server.
        "stremio-ffmpeg",
        "webview-data",
        "music-profile",
        "browser_profile",
        "youtube_profile",
        "backups",
        UPDATE_MARKER,
    )
)
# Generated folders below the top level that a ZIP update must keep. Only the
# top-level names were preserved, so every ZIP update deleted the Music
# install and build (desktop/liner) and the next start reinstalled all the
# Music dependencies from scratch.
PRESERVED_PATHS = (
    "desktop/liner/node_modules/",
    "desktop/liner/dist/",
    "desktop/liner/dist-electron/",
    "desktop/liner/release-build/",
)

_LOG_ENTRY_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*(?P<level>[A-Z]+)\s*\|\s*"
    r"(?P<logger>[^|]+?)\s*\|\s*(?P<message>.*)$"
)
_FILE_LOG_ENTRY_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*"
    r"(?P<level>[A-Z]+)\s*\|\s*(?P<logger>[^|]+?)\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*(?P<message>.*)$"
)
_HTTP_ACCESS_RE = re.compile(
    r'^(?P<ip>.+?)\s+-\s+-\s+\[(?P<date>[^\]]+)\]\s+"'
    r'(?P<method>[A-Z]+)\s+(?P<path>.*?)\s+HTTP/(?P<version>[\d.]+)"\s+'
    r"(?P<status>\d{3})\s+(?P<size>\S+)$"
)
_ANSI_ESCAPE_RE = re.compile(r"\033\[[0-9;]*m")

_update_log_path: Path | None = None


# ── Console output ───────────────────────────────────────────────────────────

def _write(text: str = "") -> None:
    """Print one line to the console that started DowFlow, if there is one."""
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


def _log(message: str = "") -> None:
    """Print a launcher line and keep it in the temporary update log."""
    _write(message)
    path = _update_log_path
    if path is None:
        return
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


def _start_update_log() -> None:
    global _update_log_path
    _update_log_path = Path(tempfile.gettempdir()) / f"dowflow-update-{os.getpid()}.log"


def _delete_update_log() -> None:
    """Remove the temporary update log once the server has started."""
    global _update_log_path
    path, _update_log_path = _update_log_path, None
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _confirm(prompt: str) -> bool:
    _write(prompt)
    try:
        answer = input("> ").strip().lower()
    except (EOFError, OSError):
        return False
    return answer in {"o", "oui", "y", "yes"}


def _setup_command(
    command: list[str], cwd: Path, label: str
) -> subprocess.CompletedProcess[str]:
    """Run a setup command under a spinner; keep its output for failures."""
    with console_progress.spinning(label):
        return subprocess.run(
            command,
            cwd=str(cwd),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )


# ── Project location ─────────────────────────────────────────────────────────

def project_root() -> Path:
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        if (
            executable_dir.name.lower() == "dist"
            and (executable_dir.parent / "launcher.py").is_file()
        ):
            return executable_dir.parent
        return executable_dir
    return Path(__file__).resolve().parent


# ── GitHub project update ────────────────────────────────────────────────────

def _run(
    command: list[str],
    cwd: Path,
    timeout: float = 180,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(command, 1, "", "")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", *args], root)


def _last_output_line(result: subprocess.CompletedProcess[str]) -> str:
    lines = [line.strip() for line in (result.stderr or result.stdout).splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _update_from_git(root: Path) -> bool:
    _log("[UPDATE] Checking GitHub for project updates...")
    if shutil.which("git") is None:
        _log("[UPDATE] Git is unavailable: project update skipped.")
        return False

    old_head = _git(root, "rev-parse", "HEAD").stdout.strip()
    fetch = _git(root, "fetch", GITHUB_REPOSITORY, GITHUB_BRANCH, "--quiet")
    if fetch.returncode != 0:
        _log("[UPDATE] Unable to contact GitHub: project update skipped.")
        detail = _last_output_line(fetch)
        if detail:
            _log(f"[WARNING] {detail}")
        return False

    remote_head = _git(root, "rev-parse", "FETCH_HEAD").stdout.strip()
    if not remote_head or remote_head == old_head:
        _log("[UPDATE] Project is up to date.")
        return False

    details = _git(root, "show", "-s", "--format=%an%n%s", "FETCH_HEAD").stdout.splitlines()
    author = details[0].strip() if details else "Unknown"
    subject = details[1].strip() if len(details) > 1 else "New project update"
    _log("")
    _log("A new project update is available on GitHub:")
    _log(f"  Commit:       {remote_head[:7]}")
    _log(f"  Published by: {author}")
    _log(f"  Changes:      {subject}")
    if not _confirm("Would you like to download and install this update? [y/N] "):
        _log("[UPDATE] Project update skipped. Dependencies will still be checked.")
        return False

    stashed = False
    if _git(root, "diff", "--quiet", "HEAD").returncode != 0:
        _log("[UPDATE] Local changes detected: temporarily saving tracked changes...")
        if _git(root, "stash", "push", "-m", "DowFlow auto-update").returncode != 0:
            _log("[UPDATE] Unable to save local changes: project update skipped.")
            return False
        stashed = True

    merge = _git(root, "merge", "--ff-only", "FETCH_HEAD")
    if merge.returncode != 0:
        _log("[UPDATE] GitHub update failed. Local files are preserved.")
        detail = _last_output_line(merge)
        if detail:
            _log(f"[WARNING] {detail}")
        if stashed:
            _git(root, "stash", "pop")
        return False

    if stashed and _git(root, "stash", "pop").returncode != 0:
        _log("[WARNING] Conflict while restoring local changes.")
        _log("[WARNING] The stash is still available with: git stash list")

    _log("[UPDATE] Project update applied.")
    return True


def _repository_parts() -> tuple[str, str]:
    clean = GITHUB_REPOSITORY.strip().removesuffix(".git").rstrip("/")
    parts = [part for part in clean.split("/") if part]
    if len(parts) < 2:
        raise ValueError(f"Unsupported GitHub repository URL: {GITHUB_REPOSITORY}")
    return parts[-2], parts[-1]


def _latest_commit() -> tuple[str, str]:
    owner, name = _repository_parts()
    request = Request(
        f"https://api.github.com/repos/{owner}/{name}/commits/{GITHUB_BRANCH}",
        headers={
            "User-Agent": "DowFlow-Updater",
            "Accept": "application/vnd.github+json",
        },
    )
    with urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    commit = str(payload["sha"]).strip()
    if not commit:
        raise ValueError("GitHub did not return the latest commit.")
    message = str(payload["commit"]["message"]).splitlines()
    return commit, (message[0].strip() if message else "New project update")


def _download_archive(root: Path, destination: Path) -> None:
    owner, name = _repository_parts()
    url = f"https://codeload.github.com/{owner}/{name}/zip/refs/heads/{GITHUB_BRANCH}"
    request = Request(url, headers={"User-Agent": "DowFlow-Updater"})
    with urlopen(request, timeout=120) as response, destination.open("wb") as handle:
        shutil.copyfileobj(response, handle)


def _safe_extract(bundle: zipfile.ZipFile, destination: Path) -> None:
    base = destination.resolve()
    for member in bundle.namelist():
        target = (destination / member).resolve()
        if base != target and base not in target.parents:
            raise ValueError(f"Unsafe path in the GitHub archive: {member}")
    bundle.extractall(destination)


def _is_preserved(relative: str) -> bool:
    lowered = relative.casefold()
    top = lowered.split("/")[0]
    if top in PRESERVED_NAMES or lowered.startswith(PRESERVED_PATHS):
        return True
    # Backups written by the addon installer: film-library.json.dowflow-backup-*
    return top.startswith("film-library.json.dowflow-backup-")


def _file_map(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    if not root.is_dir():
        return files
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if _is_preserved(relative):
            continue
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError:
            continue
        files[relative] = digest.hexdigest()
    return files


def _same_project_files(current: Path, archive: Path) -> bool:
    current_files = _file_map(current)
    archive_files = _file_map(archive)
    return current_files == archive_files


def _copy_project_files(source: Path, destination: Path) -> None:
    source_files = _file_map(source)

    for path in destination.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(destination).as_posix()
        if _is_preserved(relative) or relative in source_files:
            continue
        try:
            path.unlink()
        except OSError:
            pass

    for relative in source_files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)


def _update_from_zip(root: Path) -> bool:
    _log("[UPDATE] Checking GitHub for the latest commit...")
    try:
        latest, subject = _latest_commit()
    except (OSError, ValueError, KeyError, TimeoutError) as error:
        _log(f"[UPDATE] Unable to contact GitHub: {error}")
        _log("[UPDATE] Project update skipped.")
        return False

    marker = root / UPDATE_MARKER
    local_marker = ""
    if marker.is_file():
        try:
            local_marker = marker.read_text(encoding="ascii", errors="ignore").strip()
        except OSError:
            local_marker = ""

    if local_marker == latest:
        _log(f"[UPDATE] Project is up to date ({latest[:7]}).")
        return False

    temporary = Path(tempfile.mkdtemp(prefix="dowflow-zip-update-"))
    try:
        archive = temporary / "latest.zip"
        extracted = temporary / "extracted"
        extracted.mkdir()
        _download_archive(root, archive)
        with zipfile.ZipFile(archive) as bundle:
            _safe_extract(bundle, extracted)
        roots = [path for path in extracted.iterdir() if path.is_dir()]
        if not roots:
            _log("[UPDATE] The GitHub ZIP did not contain a project folder.")
            return False
        archive_root = roots[0]

        if not local_marker and _same_project_files(root, archive_root):
            marker.write_text(latest, encoding="ascii")
            _log(f"[UPDATE] Project is up to date ({latest[:7]}).")
            return False

        _log("")
        _log("A new DowFlow ZIP update is available:")
        _log(f"  Commit:  {latest[:7]}")
        _log(f"  Changes: {subject}")
        if not _confirm("Would you like to download and install this update? [y/N] "):
            _log("[UPDATE] Project update skipped. Local files are preserved.")
            return False

        _copy_project_files(archive_root, root)
        marker.write_text(latest, encoding="ascii")
        _log("[UPDATE] Project ZIP update installed.")
        return True
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _run_project_update(root: Path) -> bool:
    # Never let Git walk into a parent directory for a ZIP install.
    if (root / ".git").exists() and not (root / UPDATE_MARKER).exists():
        if shutil.which("git") is not None:
            return _update_from_git(root)
        # A missing Git must not stop the commit check: the GitHub download
        # works without Git and leaves the .git folder untouched.
        _log("[UPDATE] Git is unavailable: using the GitHub download for updates.")
    return _update_from_zip(root)


# ── Virtual environment and dependencies ─────────────────────────────────────

def _venv_python(root: Path) -> Path | None:
    for candidate in (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    ):
        if candidate.is_file():
            return candidate
    return None


def _restart_inside_venv(root: Path) -> int | None:
    """Re-run this launcher with the project interpreter so imports resolve."""
    if os.environ.get("DOWFLOW_LAUNCHER_VENV") == "1":
        return None

    python = _venv_python(root)
    if python is None:
        _log("[SETUP] Creating the virtual environment (first launch)...")
        created = _setup_command(
            [sys.executable, "-m", "venv", str(root / ".venv")],
            root,
            "Creating the Python virtual environment",
        )
        if created.returncode != 0:
            _log("[ERROR] Could not create .venv. Install Python 3.10+ in PATH and retry.")
            return 1
        python = _venv_python(root)

    if python is None:
        _log("[ERROR] The virtual environment is incomplete (.venv\\Scripts\\python.exe missing).")
        return 1

    if Path(sys.executable).resolve() == python.resolve():
        return None

    environment = os.environ.copy()
    environment["DOWFLOW_LAUNCHER_VENV"] = "1"
    # A child process, not os.execve: on Windows with Python 3.14 the exec call
    # that also receives an environment dies with 0xC0000005 (access
    # violation), so a first launch created .venv and then stopped without any
    # message.  The child keeps the same console, and its exit code comes back.
    try:
        completed = subprocess.run(
            [str(python), str(Path(__file__).resolve()), *sys.argv[1:]],
            cwd=str(root),
            env=environment,
            check=False,
        )
    except OSError as error:
        _log(f"[ERROR] Could not restart inside the virtual environment: {error}")
        return 1
    return completed.returncode


def _chromium_is_available() -> bool:
    script = (
        "from playwright.sync_api import sync_playwright as s; "
        "p = s().start(); b = p.chromium.launch(headless=True); b.close(); p.stop()"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _chromium_is_installed() -> bool:
    """True when the Chromium build of the installed Playwright is on disk.

    This runs on every launch, so it must stay cheap: it reads the browser
    path instead of starting a browser.  Playwright shares one cache per user,
    so an existing build is reused and the 160 MB download only happens when
    the pinned version has no build there yet.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
    except Exception:  # a broken driver must not stop DowFlow from starting
        return False
    return executable.is_file()


def _requirements_file(root: Path) -> Path:
    """Requirements file for this platform (Android has its own set)."""
    android_file = root / "requirements-android.txt"
    if is_android() and android_file.is_file():
        return android_file
    return root / "requirements.txt"


def _requirements_fingerprint(root: Path) -> str:
    """Hash of the pinned requirements; a change means the venv must update."""
    try:
        return hashlib.sha256(_requirements_file(root).read_bytes()).hexdigest()
    except OSError:
        return ""


def _a2wsgi_available() -> bool:
    try:
        import a2wsgi  # noqa: F401  (probe the WSGI bridge needed by the local server)
    except ImportError:
        return False
    return True


def _invalidate_dependencies(root: Path) -> None:
    """Make the next dependency check use the updated requirements."""
    try:
        (root / ".venv" / DEPS_FLAG).unlink()
    except OSError:
        pass


def _pip_command(*arguments: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "-q",
        *arguments,
    ]


def _ensure_dependencies(root: Path) -> None:
    flag = root / ".venv" / DEPS_FLAG
    fingerprint = _requirements_fingerprint(root)
    try:
        flag_fingerprint = flag.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        flag_fingerprint = ""
    try:
        flag_age: float | None = time.time() - flag.stat().st_mtime
    except OSError:
        flag_age = None

    # Only the pinned requirements that changed force a full reinstall.  The
    # old check repeated it every 24 hours, so a normal launch looked like a
    # first install; yt-dlp still updates daily because sites keep changing.
    install_requirements = flag_fingerprint != fingerprint or not _a2wsgi_available()
    update_yt_dlp = (
        install_requirements
        or flag_age is None
        or flag_age >= DEPS_MAX_AGE_SECONDS
    )
    android = is_android()
    # Android uses the phone browser/APK WebView: no Playwright Chromium.
    chromium_installed = True if android else _chromium_is_installed()
    if not install_requirements and not update_yt_dlp and chromium_installed:
        return

    _log("[SETUP] Checking dependencies...")
    failed = False
    if install_requirements:
        installed = _setup_command(
            _pip_command("-r", _requirements_file(root).name),
            root,
            "Installing Python dependencies",
        )
        if installed.returncode != 0:
            failed = True
            detail = _last_output_line(installed)
            if detail:
                _log(f"[WARNING] Python dependencies could not be installed: {detail}")
        # A fresh venv has no Playwright when the probe above runs, and a new
        # version needs another Chromium build: the answer is only reliable
        # once pip has installed the pinned requirements.
        if not android:
            chromium_installed = _chromium_is_installed()
    if update_yt_dlp:
        updated = _setup_command(
            _pip_command("-U", "yt-dlp"), root, "Updating yt-dlp"
        )
        if updated.returncode != 0 and not failed:
            # Offline or PyPI down: the installed yt-dlp still works, so the
            # flag is kept and the next launch does not warn again.
            _log("[WARNING] yt-dlp could not be updated; the installed version is kept.")

    if not android and not chromium_installed:
        _log("[SETUP] Installing Playwright Chromium (once per Playwright version)...")
        playwright_install = _setup_command(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            root,
            "Downloading and installing Playwright Chromium",
        )
        if playwright_install.returncode != 0:
            detail = _last_output_line(playwright_install)
            if detail:
                _log(f"[WARNING] Playwright Chromium could not be installed: {detail}")
            failed = True
        elif not _chromium_is_available():
            failed = True

    if failed:
        _log("[WARNING] Dependency verification failed; DowFlow will try to start anyway.")
        return
    try:
        flag.write_text(fingerprint, encoding="utf-8")
    except OSError:
        pass


def _stop_film_services() -> None:
    """Stop the Movies / Series services this launch started.

    Closing DowFlow left the Stremio dev server, Comet and the Streaming
    Server running on their ports; they belong to DowFlow and go with it.
    """
    try:
        from film_service import stop_services
    except Exception as error:  # the module may be missing in a stripped build
        _log(f"[WARNING] Movies / Series cleanup skipped: {error}")
        return
    try:
        stopped = stop_services(timeout=5.0)
    except Exception as error:
        _log(f"[WARNING] Movies / Series services could not be stopped: {error}")
        return
    if stopped:
        _log(f"[INFO] Stopped Movies / Series services: {', '.join(stopped)}")


def _ensure_system_dependencies(root: Path) -> None:
    """Check Git, Node.js, pnpm, uv and FFmpeg, and offer to install them.

    A fresh Windows profile has none of these tools: without this check the
    Movies / Series setup failed later with an obscure FileNotFoundError and
    the Video page only showed "FFmpeg: not installed".
    """
    del root
    try:
        from system_dependencies import ensure_system_dependencies
    except Exception as error:  # never block DowFlow on this check
        _log(f"[WARNING] Tool check skipped: {error}")
        return
    try:
        ensure_system_dependencies(_log, _confirm)
    except Exception as error:
        _log(f"[WARNING] Tool check failed: {error}")


def _ensure_film_runtime(root: Path) -> None:
    """Check the Movies / Series projects, install them on a first launch.

    They stay two independent services started later from the menu; this only
    makes sure their own dependencies exist before DowFlow opens.
    """
    if not (root / "film_service.py").is_file():
        return
    try:
        from film_service import ensure_runtime
    except Exception as error:  # never block DowFlow on this check
        _log(f"[WARNING] Movies / Series check skipped: {error}")
        return
    _log("[SETUP] Checking Movies / Series (Stremio + Comet)...")
    try:
        problems = ensure_runtime(_log)
    except Exception as error:
        _log(f"[WARNING] Movies / Series check failed: {error}")
        return
    for problem in problems:
        _log(f"[WARNING] {problem}")
    if not problems:
        _log("[OK] Movies / Series dependencies are ready.")


def _augment_path_with_ffmpeg(environment: dict[str, str]) -> None:
    local_app_data = environment.get("LOCALAPPDATA")
    if not local_app_data:
        return
    packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
    try:
        candidates = sorted(packages.glob("Gyan.FFmpeg*"))
    except OSError:
        return
    for package in candidates:
        for folder in sorted(package.glob("ffmpeg-*")):
            binary = folder / "bin" / "ffmpeg.exe"
            if binary.is_file():
                environment["PATH"] = f"{binary.parent}{os.pathsep}{environment.get('PATH', '')}"
                return


# ── Server discovery and log tailing ─────────────────────────────────────────

def _port_is_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.15):
            return True
    except OSError:
        return False


def _dowflow_server_status(host: str, port: int) -> dict | None:
    """Status payload of the DowFlow server on that port, if any."""
    try:
        with urlopen(f"http://{host}:{port}/api/status", timeout=0.5) as response:
            status = response.status
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, TimeoutError):
        return None
    if (
        status != 200
        or not isinstance(payload, dict)
        or payload.get("ready") is not True
        or payload.get("service") != "DowFlow"
    ):
        return None
    return payload


def _current_build_id() -> str:
    from config import get_runtime_build_id

    return get_runtime_build_id()


def _is_dowflow_server(host: str, port: int) -> bool:
    """Return True only for a live DowFlow instance running the current build."""
    payload = _dowflow_server_status(host, port)
    if payload is None:
        return False
    return payload.get("build_id") == _current_build_id()


def _stop_server_pid(pid: int | None) -> bool:
    """Stop a DowFlow server this launcher did not start.

    A server left over from a previous build is a leftover process: attaching
    to it would silently keep the old code running, so it is stopped before the
    current build starts on the same port.
    """
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
                creationflags=SUBPROCESS_CREATION_FLAGS,
            )
            return completed.returncode == 0
        os.kill(pid, 15)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _listening_pid(port: int) -> int | None:
    """PID listening on that port, for servers whose status has no pid yet."""
    if os.name != "nt":
        return None
    try:
        completed = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            creationflags=SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # netstat writes in the console code page, which is not always decodable:
    # only the port and the PID are read, and both are ASCII.
    output = (completed.stdout or b"").decode("ascii", errors="replace")
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 5 or "LISTENING" not in line:
            continue
        if fields[1].rsplit(":", 1)[-1] != str(port):
            continue
        try:
            return int(fields[-1])
        except ValueError:
            continue
    return None


def _wait_for_closed_port(host: str, port: int, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _port_is_open(host, port):
            return
        time.sleep(0.2)


def _next_available_port(host: str, port: int, attempts: int = PORT_ATTEMPTS) -> int | None:
    final_port = min(65535, port + attempts)
    for candidate in range(port + 1, final_port + 1):
        if not _port_is_open(host, candidate):
            return candidate
    return None


def _plain(line: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", line).strip()


def _is_redundant_server_line(line: str) -> bool:
    plain = _plain(line)
    if plain.startswith("* Running on http://"):
        return True
    match = _LOG_ENTRY_RE.match(plain)
    logger = match["logger"].strip() if match else "werkzeug"
    message = match["message"].strip() if match else plain
    if logger != "werkzeug":
        return False
    if message.lower().startswith(("* running on http://", "press ctrl+c to quit")):
        return True
    return _HTTP_ACCESS_RE.match(message) is not None


def _format_file_log_line(line: str) -> str | None:
    match = _FILE_LOG_ENTRY_RE.match(line.strip())
    if not match:
        return None
    return (
        f"{match['time']} | {match['level']} | {match['logger'].strip()} | "
        f"{match['message']}"
    )


def _is_startup_file_log(line: str) -> bool:
    plain = _plain(line)
    match = _LOG_ENTRY_RE.match(plain)
    if not match:
        return plain.startswith(("* Serving Flask app", "* Debug mode:"))
    logger = match["logger"].strip()
    message = match["message"]
    if logger == "app":
        return message.startswith(
            (
                "DowFlow — Multi-Site Media Downloader",
                "Measuring network speed",
                "Server started at ",
                "Press Ctrl+C to stop",
                "Network speed detected:",
                "Network speed unavailable",
            )
        )
    if logger == "playlist":
        return message.startswith("[perf] Connection tier:")
    return logger == "werkzeug" and message.startswith(
        (
            "WARNING: This is a development server",
            "* Serving Flask app",
            "* Debug mode:",
            "* Running on http://",
            "Press CTRL+C to quit",
        )
    )


def _read_existing_server_logs(log_path: Path) -> tuple[list[str], int]:
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            file_size = handle.seek(0, os.SEEK_END)
            start_offset = max(0, file_size - 512 * 1024)
            handle.seek(start_offset)
            if start_offset:
                handle.readline()
            raw_lines = handle.readlines()
            offset = handle.tell()
    except OSError:
        return [], 0

    formatted = [
        _format_file_log_line(line) or line.rstrip("\r\n")
        for line in raw_lines
    ]
    start_index = next(
        (
            index
            for index in range(len(formatted) - 1, -1, -1)
            if (match := _LOG_ENTRY_RE.match(formatted[index]))
            and match["logger"].strip() == "app"
            and match["message"].startswith("DowFlow — Multi-Site Media Downloader")
        ),
        None,
    )
    if start_index is None:
        start_index = next(
            (
                index
                for index in range(len(formatted) - 1, -1, -1)
                if (match := _LOG_ENTRY_RE.match(formatted[index]))
                and match["logger"].strip() == "app"
                and match["message"].startswith("Server started at ")
            ),
            max(0, len(formatted) - 30),
        )
    lines = [
        line for line in formatted[start_index:]
        if _is_startup_file_log(line) and not _is_redundant_server_line(line)
    ]
    return lines, offset


def _read_appended_runtime_logs(log_path: Path, offset: int) -> tuple[list[str], int]:
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            if handle.seek(0, os.SEEK_END) < offset:
                offset = 0
            handle.seek(offset)
            appended = handle.readlines()
            next_offset = handle.tell()
    except OSError:
        return [], offset
    lines = []
    for raw_line in appended:
        line = _format_file_log_line(raw_line) or raw_line.rstrip("\r\n")
        if not _is_redundant_server_line(line):
            lines.append(line)
    return lines, next_offset


def _log_file_size(log_path: Path) -> int:
    try:
        return log_path.stat().st_size
    except OSError:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.touch(exist_ok=True)
            return log_path.stat().st_size
        except OSError:
            return 0


# ── Server and application window ────────────────────────────────────────────

def _stop_server(process: subprocess.Popen | None, timeout: float = 5.0) -> None:
    """Stop the Flask child together with the processes it spawned.

    On Windows the virtual-environment ``python.exe`` is a redirector that
    waits for the real interpreter: ``terminate()`` only kills the redirector
    and leaves the interpreter that owns the listening socket running as an
    orphan.
    """
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                creationflags=SUBPROCESS_CREATION_FLAGS,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _ensure_portable_download_folder() -> bool:
    """Create the download folder silently; the UI changes it later."""
    if not getattr(sys, "frozen", False):
        return True

    from config import configure_runtime_paths, get_download_path

    folder = get_download_path(required=False)
    if folder is None:
        return True
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        _log(f"[ERROR] Could not create the download folder: {error}")
        return False
    configure_runtime_paths(folder)
    return True


def _apply_windows_window_icon(icon_path: str) -> None:
    """Set the native window/taskbar icon for pywebview on Windows."""
    if os.name != "nt" or not os.path.isfile(icon_path):
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        try:
            shell32.SetCurrentProcessExplicitAppUserModelID("DowFlow.DowFlow")
        except (AttributeError, OSError):
            pass

        hwnd = 0
        for _ in range(30):
            hwnd = user32.FindWindowW(None, "DowFlow")
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        image_icon = 1  # IMAGE_ICON
        load_from_file = 0x00000010
        default_size = 0x00000040
        handle = user32.LoadImageW(
            None, icon_path, image_icon, 0, 0, load_from_file | default_size
        )
        if not handle:
            return
        wm_seticon = 0x0080
        icon_small = 0
        icon_big = 1
        user32.SendMessageW(hwnd, wm_seticon, icon_small, handle)
        user32.SendMessageW(hwnd, wm_seticon, icon_big, handle)
        # Also replace the class icon used by the title bar/taskbar when the
        # backend cached the Python process icon before WM_SETICON arrived.
        set_class_long_ptr = getattr(user32, "SetClassLongPtrW", None)
        if set_class_long_ptr is not None:
            set_class_long_ptr(hwnd, -34, handle)  # GCLP_HICON
            set_class_long_ptr(hwnd, -14, handle)  # GCLP_HICONSM
    except (AttributeError, OSError):
        return


def _allow_local_https_in_webview() -> None:
    """Let the DowFlow window load Stremio's self-signed https://localhost.

    The Movies / Series page embeds the Stremio fork, whose dev server serves
    HTTPS with a locally generated certificate. WebView2 refuses that frame
    with a certificate error unless the runtime is told to accept it.
    """
    if os.name != "nt":
        return
    arguments = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    if "--ignore-certificate-errors" in arguments:
        return
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"{arguments} --ignore-certificate-errors".strip()
    )


def _keep_webview_shortcuts() -> None:
    """Keep copy/paste shortcuts working inside the DowFlow window.

    pywebview switches WebView2's browser accelerator keys and its default
    context menus off outside debug mode, which leaves Ctrl+C, Ctrl+V and the
    right-click copy menu dead inside the app window. The switch happens while
    WebView2 initializes, so it is turned back on right after it.
    """
    if os.name != "nt":
        return
    try:
        from webview.platforms import edgechromium
    except ImportError:
        return

    original = getattr(edgechromium.EdgeChrome, "on_webview_ready", None)
    if original is None or getattr(original, "_dowflow_shortcuts", False):
        return

    def on_webview_ready(self, sender, args) -> None:
        original(self, sender, args)
        try:
            settings = sender.CoreWebView2.Settings
            settings.AreBrowserAcceleratorKeysEnabled = True
            settings.AreDefaultContextMenusEnabled = True
        except Exception:
            pass

    on_webview_ready._dowflow_shortcuts = True
    edgechromium.EdgeChrome.on_webview_ready = on_webview_ready


def _is_local_configuration_url(url: str) -> bool:
    """True for the local addon configuration pages Stremio asks to open."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return False
    return parsed.path.rstrip("/").endswith("/configure")


def _keep_addon_configuration_in_app() -> None:
    """Load Stremio's Configure page in the DowFlow window itself.

    Stremio opens an addon's configuration with ``window.open()``, and pywebview
    sends every new window to the default browser: clicking the DowFlow
    Extension gear therefore left DowFlow for Edge/Chrome. The configuration
    page is local, so it is loaded in the window instead (external links keep
    opening outside). Its "Retour à Stremio" button then comes back through the
    page history.
    """
    if os.name != "nt":
        return
    try:
        from webview.platforms import edgechromium
    except ImportError:
        return

    original = getattr(edgechromium.EdgeChrome, "on_new_window_request", None)
    if original is None or getattr(original, "_dowflow_local", False):
        return

    def on_new_window_request(self, sender, args) -> None:
        uri = str(args.get_Uri())
        if _is_local_configuration_url(uri):
            args.set_Handled(True)
            self.load_url(uri)
            return
        original(self, sender, args)

    on_new_window_request._dowflow_local = True
    edgechromium.EdgeChrome.on_new_window_request = on_new_window_request


def _prepare_windows_app_identity() -> None:
    """Give the launch a DowFlow taskbar identity before GUI creation."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DowFlow.DowFlow")
    except (AttributeError, OSError):
        return


def _show_native_error(message: str, *, force: bool = False) -> None:
    """Report a launch failure when no console is attached."""
    if os.name != "nt" or (not force and sys.stdout is not None):
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "DowFlow", 0x10)
    except (AttributeError, OSError):
        return


def _local_server_enabled() -> bool:
    """The central server is the default; ``0`` keeps the legacy rollback."""
    raw = os.environ.get("DOWFLOW_LOCAL_SERVER", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _desktop_session_token() -> str:
    """Per-launch secret shared with the server this launcher starts.

    It is generated here, handed to the child through its environment and
    never written to a log, a page or a URL: the lifecycle routes of the
    central server then answer only to this launcher, exactly like Electron.
    """
    return secrets.token_urlsafe(32)


def _server_environment(port: int, local_server: bool) -> dict[str, str]:
    """Environment of the server this launcher starts.

    ``DOWFLOW_DESKTOP_TOKEN`` is only set for the central server: the
    historical Flask entry point keeps its own Electron-only protection.
    """
    environment = os.environ.copy()
    environment.update(
        {
            "DOWFLOW_PORT": str(port),
            "DOWFLOW_PARENT_PID": str(os.getpid()),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    if local_server:
        environment["DOWFLOW_LOCAL_SERVER"] = "1"
        environment["DOWFLOW_LOCAL_SERVER_PORT"] = str(port)
        # Launcher mode used to leave the lifecycle routes open to any local
        # process; it now uses the same per-launch token as Electron.
        environment["DOWFLOW_DESKTOP_TOKEN"] = _desktop_session_token()
    return environment


def _run_console_session(root: Path, frozen: bool, *, headless: bool = False) -> int:
    # One Windows Job Object for this launch: when the launcher ends in any
    # way, the server and every engine it started end with it.
    contain_process_tree()
    host = os.environ.get("DOWFLOW_HOST", "127.0.0.1")
    local_server = _local_server_enabled()
    # Central mode has one address.  DOWFLOW_PORT belongs to the historical
    # Flask server; only the explicit local-server variable can move 8765.
    port = int(
        os.environ.get("DOWFLOW_LOCAL_SERVER_PORT", "8765")
        if local_server
        else os.environ.get("DOWFLOW_PORT", "5001")
    )
    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{probe_host}:{port}"

    process: subprocess.Popen | None = None
    existing_server = False
    notice: str | None = None
    requested_port = port

    if _port_is_open(probe_host, port):
        server = _dowflow_server_status(probe_host, port)
        if server is not None and server.get("build_id") == _current_build_id():
            existing_server = True
            notice = "Connected to the running DowFlow server."
        else:
            if server is not None:
                # Same application, previous code: its templates and its
                # launcher API are the old ones. Restart it instead of
                # attaching to it, otherwise the user keeps the old pages.
                _log("[INFO] An older DowFlow server is still running with a previous build.")
                _log("[INFO] Stopping it so the current code is the one served.")
                # The pid is in the status since this build; older servers are
                # found through the port they listen on.
                _stop_server_pid(server.get("pid") or _listening_pid(port))
                _wait_for_closed_port(probe_host, port)
            if _port_is_open(probe_host, port):
                # The central server has one public address.  Moving it to
                # 8766 would make Electron (which only knows 8765) miss it.
                if local_server:
                    _log(
                        f"[ERROR] Port {port} is already used by another service. "
                        "DowFlow did not stop it; close it and retry."
                    )
                    return 1
                available_port = _next_available_port(probe_host, port)
                if available_port is None:
                    _log(
                        f"[ERROR] Ports {requested_port} through "
                        f"{min(65535, requested_port + PORT_ATTEMPTS)} are already in use."
                    )
                    return 1
                port = available_port
                url = f"http://{probe_host}:{port}"
                notice = f"Port {requested_port} is busy; starting on {url}"
    if notice:
        _log(f"[INFO] {notice}")
    if existing_server:
        recent_lines, _ = _read_existing_server_logs(
            get_data_root() / "logs" / "dowflow.log"
        )
        for line in recent_lines[-30:]:
            _write(line)

    if not existing_server:
        if frozen:
            command = [sys.executable, "--server"]
        elif local_server:
            command = [sys.executable, "-m", "dowflow_local_server"]
        else:
            command = [sys.executable, str(root / "app.py")]
        environment = _server_environment(port, local_server)
        _augment_path_with_ffmpeg(environment)
        try:
            process = subprocess.Popen(
                command,
                cwd=str(root),
                env=environment,
                # Source mode inherits this console so the server logs are live.
                stdout=subprocess.DEVNULL if frozen else None,
                stderr=subprocess.STDOUT if frozen else None,
                creationflags=SUBPROCESS_CREATION_FLAGS if frozen else 0,
            )
        except OSError as error:
            _log(f"[ERROR] Could not start the Flask server: {error}")
            return 1

        timeout = 1800.0 if frozen else 60.0
        deadline = time.monotonic() + timeout
        while not _port_is_open(probe_host, port):
            if process.poll() is not None:
                _log(f"[ERROR] The server stopped during startup (code {process.returncode}).")
                _log("[ERROR] See logs\\dowflow.log for details.")
                return 1
            if time.monotonic() >= deadline:
                _log("[ERROR] The server did not respond in time.")
                _stop_server(process)
                return 1
            time.sleep(0.2)

    _log(f"[OK] DowFlow is running at {url}")
    _log("[INFO] Keep this window open: closing it stops the server.")
    _log("")
    # The server is up: the temporary update log is no longer needed.
    _delete_update_log()

    def stop_on_console_close() -> None:
        if process is not None:
            _stop_film_services()
        _stop_server(process)

    install_console_shutdown(stop_on_console_close)

    if headless:
        return _run_headless_session(process, url)
    return _run_application_window(root, url, process, existing_server)


def _run_headless_session(process: subprocess.Popen | None, url: str) -> int:
    """Keep the server alive without a desktop window (Android / Termux).

    Android has no pywebview: the APK WebView and the phone browser are the
    windows.  The server stays attached to this Termux session, so closing the
    terminal stops it cleanly like closing the Windows launcher console.
    """
    _log(f"[ANDROID] Open {url} in the DowFlow app or in the phone browser.")
    if open_in_browser(url):
        _log("[ANDROID] Browser opened.")
    try:
        if process is None:
            while True:
                time.sleep(1.0)
        while process.poll() is None:
            time.sleep(0.5)
    except KeyboardInterrupt:
        _log("")
        _log("[INFO] DowFlow stopped.")
        if process is not None:
            _stop_film_services()
            _stop_server(process)
        return 0
    code = process.returncode or 0
    _log("")
    if code:
        _log(f"[ERROR] The DowFlow server stopped unexpectedly (code {code}).")
    else:
        _log("[INFO] The DowFlow server stopped.")
    return code


def _webview_storage_path() -> Path | None:
    """Persistent WebView2 profile for the application window.

    pywebview starts in private mode unless told otherwise: WebView2 then gets
    a throwaway profile in %TEMP% and does not persist DOM storage, so the
    Stremio page inside the window lost its local library (``library_recent``,
    the only source of the Calendar), its addons and its settings on every
    launch. The window now keeps that data in DowFlow's own data folder.
    """
    directory = get_data_root() / "webview-data"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        _log(f"[WARN] Could not create the window profile folder: {error}")
        return None
    return directory


class _WindowControls:
    """Native window controls requested by the DowFlow page itself.

    WebView2 keeps an HTML fullscreen request inside its own webview: since the
    Stremio page embedded in the Movies / Series frame already fills the window,
    the fullscreen button of its navigation bar appeared to do nothing. The page
    forwards the request here instead, and the native window goes fullscreen.
    """

    def __init__(self, open_music=None) -> None:
        self._fullscreen = False
        self._open_music = open_music

    def open_music(self) -> dict:
        """Open Liner while keeping this menu and its server available."""
        if self._open_music is None:
            return {"success": False, "error": "DowFlow Music is not available."}
        return self._open_music()

    def set_fullscreen(self, fullscreen: bool) -> bool:
        """Enter or leave fullscreen and return the state actually applied."""
        target = bool(fullscreen)
        window = self._window()
        if window is None or target == self._fullscreen:
            return self._fullscreen
        try:
            window.toggle_fullscreen()
        except Exception as error:
            _log(f"[WARN] Could not change the fullscreen state: {error}")
            return self._fullscreen
        self._fullscreen = target
        return self._fullscreen

    def is_fullscreen(self) -> bool:
        return self._fullscreen

    @staticmethod
    def _window():
        try:
            import webview
        except ImportError:
            return None
        windows = getattr(webview, "windows", None) or []
        return windows[0] if windows else None


def _run_application_window(
    root: Path,
    url: str,
    process: subprocess.Popen | None,
    existing_server: bool,
) -> int:
    try:
        import webview
    except ImportError as error:
        _log(f"[ERROR] The native window is unavailable: {error}")
        _log(f"[INFO] Open {url} in your browser instead.")
        _stop_server(process)
        return 1

    exit_code = {"value": 0}
    closing = threading.Event()
    stop_tail = threading.Event()
    log_path = get_data_root() / "logs" / "dowflow.log"

    def open_music_from_menu() -> dict:
        """Open Liner beside this menu instead of replacing it.

        Liner attaches to the central server this menu already runs, so the
        menu and its other submenus stay usable while Music is open.
        """
        return _open_music_from_menu(root)

    window = webview.create_window(
        "DowFlow",
        url,
        width=1280,
        height=860,
        min_size=(900, 600),
        # The page asks for the native fullscreen state (see _WindowControls).
        js_api=_WindowControls(open_music_from_menu),
    )

    def watch_server() -> None:
        code = process.wait()
        if closing.is_set():
            return
        exit_code["value"] = code or 0
        _log("")
        if code:
            _log(f"[ERROR] The DowFlow server stopped unexpectedly (code {code}).")
            _log("[ERROR] See logs\\dowflow.log for details.")
        else:
            _log("[INFO] The DowFlow server stopped.")
        try:
            window.destroy()
        except Exception:
            pass

    def tail_runtime_logs(offset: int) -> None:
        while not stop_tail.wait(0.2):
            lines, offset = _read_appended_runtime_logs(log_path, offset)
            for line in lines:
                _write(line)

    if process is not None:
        threading.Thread(
            target=watch_server, name="dowflow-server-watch", daemon=True
        ).start()
    elif existing_server:
        threading.Thread(
            target=tail_runtime_logs,
            args=(_log_file_size(log_path),),
            name="dowflow-log-tail",
            daemon=True,
        ).start()

    bundle_root = Path(getattr(sys, "_MEIPASS", root))
    icon_path = bundle_root / "static" / "dowflow.ico"
    webview_storage = _webview_storage_path()
    try:
        _prepare_windows_app_identity()
        _keep_webview_shortcuts()
        _keep_addon_configuration_in_app()
        webview.start(
            _apply_windows_window_icon,
            args=(str(icon_path),),
            # The library, the addons and the settings of the Movies / Series
            # page live in that page's localStorage: it must survive a restart.
            private_mode=webview_storage is None,
            storage_path=str(webview_storage) if webview_storage is not None else None,
        )
    except Exception as error:
        _log(f"[ERROR] The DowFlow window could not be opened: {error}")
        _show_native_error(
            "The DowFlow window could not be opened.\n\n"
            f"{error}\n\n"
            "See logs\\dowflow.log for details."
        )
        if exit_code["value"] == 0:
            exit_code["value"] = 1
    finally:
        closing.set()
        stop_tail.set()

        def stop_services() -> None:
            if process is not None:
                # Only the instance that owns the server may stop its services:
                # an attached launch must not kill what another DowFlow started.
                _stop_film_services()
            _stop_server(process)

        # A stuck service must not keep the launcher (and its server) alive.
        run_cleanup_with_fallback(stop_services, timeout=8.0)

    _log("")
    _log("[INFO] DowFlow stopped.")
    return exit_code["value"]


# ── DowFlow Music (Liner) ────────────────────────────────────────────────────
# ``start.bat music`` used to launch any ``release\win-unpacked`` it found,
# however old, so a fixed app was never the one being tested. The packaged app
# lives in ``release-build`` now and only runs while it is newer than the
# sources it was built from; otherwise the sources run through Electron.
LINER_SOURCE_DIRS = ("src", "electron", "dist", "dist-electron")
LINER_BUILD_DIR = Path("release-build") / "win-unpacked"
LINER_PROFILE_DIR = "music-profile"


def liner_directory(root: Path) -> Path:
    return root / "desktop" / "liner"


def liner_executable(root: Path) -> Path:
    return liner_directory(root) / LINER_BUILD_DIR / "dowflow-music.exe"


def liner_profile_directory(root: Path) -> Path:
    """Electron profile used by the locally built Music app.

    Every packaged build used Electron's default profile (%APPDATA%\\DowFlow
    Music), so the installed exe and ``start.bat music`` shared one library:
    clearing the playlists or the cache inside the installed app emptied the
    local one too. The local build now gets its own profile; the installed
    edition keeps the default one.
    """
    profile = root / LINER_PROFILE_DIR
    try:
        profile.mkdir(parents=True, exist_ok=True)
    except OSError:
        return profile
    return profile


LINER_HOME_DEEPLINK = "liner://home"
LINER_ATTACH_MENU_FLAG = "--attach-dowflow-menu"


def liner_launcher_spec(
    *,
    frozen: bool,
    executable: Path,
    source_dir: Path,
    attach_to_menu: bool = False,
) -> tuple[list[str], Path] | None:
    """Return the command that opens the DowFlow Music (Liner) app.

    Both the local server's menu endpoint and the launcher's Music card need
    the same lookup: the installed editions keep Liner under
    ``submenus\\music`` while a source checkout uses its local build.  The
    attach flag is only added for the menu's own launch.
    """
    tail = [LINER_HOME_DEEPLINK]
    if attach_to_menu:
        tail.append(LINER_ATTACH_MENU_FLAG)
    if frozen:
        for candidate in (
            executable.parent / "dowflow-music.exe",
            executable.parent / "submenus" / "music" / "dowflow-music.exe",
            executable.parent.parent / "submenus" / "music" / "dowflow-music.exe",
        ):
            if candidate.is_file():
                return [str(candidate), *tail], candidate.parent
        return None
    app_dir = source_dir / "desktop" / "liner"
    if not (app_dir / "package.json").is_file():
        return None
    # The local build keeps its own Electron profile, so the installed edition
    # can never wipe its playlists or library.  An old package is not run: it
    # says nothing about the sources next to it, and launching it hid every fix
    # made after the build.  The freshness rule lives here, so the launch path
    # has one owner for the decision.
    packaged = app_dir / "release-build" / "win-unpacked" / "dowflow-music.exe"
    if packaged.is_file() and liner_build_is_current(source_dir):
        profile = liner_profile_directory(source_dir)
        return [
            str(packaged),
            f"--user-data-dir={profile}",
            *tail,
        ], app_dir
    electron_name = "electron.exe" if os.name == "nt" else "electron"
    electron_binary = app_dir / "node_modules" / "electron" / "dist" / electron_name
    if electron_binary.is_file() and liner_sources_are_built(app_dir):
        profile = liner_profile_directory(source_dir)
        return [
            str(electron_binary),
            str(app_dir),
            f"--user-data-dir={profile}",
            *tail,
        ], app_dir
    # No current source build yet: let launch_music rebuild the current
    # sources instead of silently opening a stale package.
    return None


_MUSIC_ERROR = ""


def music_start_error() -> str:
    """Reason the last Music launch failed, for the menu to show."""
    return _MUSIC_ERROR


def _music_failure(message: str) -> int:
    """Log a Music failure, keep its reason for the menu, and return 1."""
    global _MUSIC_ERROR
    _MUSIC_ERROR = message
    _log(f"[ERROR] {message}")
    return 1


def _music_output_tail(completed: subprocess.CompletedProcess) -> str:
    """One-line end of a command's output, for a readable error message."""
    detail = f"{completed.stdout or ''}{completed.stderr or ''}"
    detail = _ANSI_ESCAPE_RE.sub("", detail).strip()
    return " ".join(detail.split())[-300:]


def _node_for_music(root: Path) -> str:
    """The Node.js binary that runs the Music toolchain."""
    bundled = root / "build" / "tools" / "node" / "node.exe"
    return str(bundled) if bundled.is_file() else "node"


def _which_music_command(name: str) -> str | None:
    """Find a Music package-manager command even if PATHEXT omits .CMD."""
    found = shutil.which(name)
    if found or os.name != "nt":
        return found

    names = (name,)
    if not Path(name).suffix:
        names = tuple(
            f"{name}{suffix}"
            for suffix in (".com", ".exe", ".bat", ".cmd")
        )
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry:
            continue
        directory = Path(entry)
        for candidate_name in names:
            candidate = directory / candidate_name
            if candidate.is_file():
                return str(candidate)
    return None


def _music_install_command(root: Path) -> list[str] | None:
    """The command that installs the Music sources' dependencies.

    pnpm is the project's package manager; every Node.js install ships npm,
    so a machine without pnpm still gets a complete dependency tree.
    """
    has_node = _node_for_music(root) != "node" or shutil.which("node") is not None
    if not has_node:
        return None

    pnpm = _which_music_command("pnpm")
    if pnpm and _music_command_is_readable(pnpm):
        return [*shim_command(pnpm), "install"]

    # A detected .cmd can still be unreadable (for example, a protected
    # per-user shim). Bypass npm.cmd's global-prefix lookup and use the npm CLI
    # shipped beside Node instead; it remains available even when %APPDATA%\npm
    # is inaccessible.
    npm_cli = _npm_cli_install_command(root)
    if npm_cli:
        return npm_cli

    npm = _which_music_command("npm")
    if npm and _music_command_is_readable(npm):
        return [*shim_command(npm), "install", "--no-audit", "--no-fund"]
    return None


def _music_command_is_readable(command: str) -> bool:
    """A path can exist in PATH while Windows still denies reading its shim."""
    try:
        with open(command, "rb"):
            return True
    except OSError:
        return False


def _npm_cli_install_command(root: Path) -> list[str] | None:
    """Invoke the npm bundled beside Node without going through npm.cmd."""
    node = _node_for_music(root)
    if node == "node":
        node = shutil.which("node") or ""
    if not node:
        return None
    cli = Path(node).resolve().parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    try:
        with cli.open("rb"):
            pass
    except OSError:
        return None
    return [node, str(cli), "install", "--no-audit", "--no-fund"]


def _run_music_command(
    command: list[str], cwd: Path, timeout: float = 1800
) -> subprocess.CompletedProcess:
    """Run an install or build command with a cap, keeping its output."""
    return _run(command, cwd, timeout=timeout, env=child_environment())


def _ensure_electron_runtime(root: Path, liner: Path) -> None:
    """Download the Electron runtime when the install did not.

    pnpm blocks the postinstall scripts of packages it has not approved, so a
    fresh install can leave the Electron package without its binary.  The
    package's own install script fetches it without pnpm's approval.
    """
    electron = liner / "node_modules" / "electron"
    name = "electron.exe" if os.name == "nt" else "electron"
    if (electron / "dist" / name).is_file():
        return
    installer = electron / "install.js"
    if not installer.is_file():
        raise RuntimeError(
            "the Electron package is incomplete; delete "
            "desktop/liner/node_modules and click Music again"
        )
    _log("[MUSIC] Downloading the Electron runtime...")
    with console_progress.spinning("Downloading the Electron runtime"):
        completed = _run_music_command([_node_for_music(root), str(installer)], electron)
    detail = _music_output_tail(completed)
    if completed.returncode or not (electron / "dist" / name).is_file():
        raise RuntimeError(detail or "the Electron runtime could not be downloaded")


def _prepare_music_sources(root: Path) -> None:
    """Make the Music sources runnable: install once, then build the bundle.

    A fresh clone has neither ``node_modules`` nor ``dist``, so the Music card
    could only fail there.  The install and the TypeScript/Vite build happen
    on the first click; every later click starts Electron directly.
    """
    liner = liner_directory(root)
    toolchain = (
        liner / "node_modules" / "typescript" / "bin" / "tsc",
        liner / "node_modules" / "vite" / "bin" / "vite.js",
        liner / "node_modules" / "electron" / "install.js",
    )
    if not all(path.is_file() for path in toolchain):
        command = _music_install_command(root)
        if command is None:
            raise RuntimeError(
                "Node.js 20+ and pnpm or npm are required in a source checkout; "
                "install Node.js from nodejs.org and ensure it is on PATH, "
                "then click Music again"
            )
        _log(
            "[MUSIC] First run: installing the Music dependencies "
            "(this takes a few minutes)..."
        )
        with console_progress.spinning("Installing DowFlow Music dependencies"):
            completed = _run_music_command(command, liner)
        if completed.returncode:
            detail = _music_output_tail(completed)
            raise RuntimeError(detail or "the Music dependencies could not be installed")
    _ensure_electron_runtime(root, liner)
    from build_export import _liner_toolchain

    _log("[MUSIC] Building the Music sources...")
    with console_progress.spinning("Building DowFlow Music"):
        _liner_toolchain(root, liner)


MUSIC_SETUP_PROMPT = "Set up DowFlow Music now (dependencies and build)? [y/N] "


def music_sources_ready(root: Path) -> bool:
    """True when the Music card can open the app without installing anything."""
    liner = liner_directory(root)
    if not (liner / "package.json").is_file():
        return True
    if liner_executable(root).is_file() and liner_build_is_current(root):
        return True
    electron_name = "electron.exe" if os.name == "nt" else "electron"
    electron = liner / "node_modules" / "electron" / "dist" / electron_name
    return electron.is_file() and liner_sources_are_built(liner)


def _ensure_music_runtime(root: Path) -> None:
    """Offer the DowFlow Music setup on the first launch of a source checkout.

    The Music card installs its Node.js dependencies and builds the app only
    when it is first clicked.  Doing the same work before the server starts
    leaves Music ready from the first launch.  A skipped or failed setup never
    blocks DowFlow: the Music card keeps its one-click setup.
    """
    liner = liner_directory(root)
    if not (liner / "package.json").is_file():
        return
    if music_sources_ready(root):
        return
    _log("[SETUP] Checking DowFlow Music (Liner)...")
    if not _confirm(MUSIC_SETUP_PROMPT):
        _log(
            "[INFO] DowFlow Music setup skipped. "
            "The Music card will set it up on first use."
        )
        return
    try:
        _prepare_music_sources(root)
    except (RuntimeError, OSError) as error:
        _log(f"[WARNING] DowFlow Music could not be set up: {error}")
        return
    if music_sources_ready(root):
        _log("[OK] DowFlow Music is ready.")
    else:
        _log(
            "[WARNING] DowFlow Music setup finished without a runnable build; "
            "the Music card will retry on first use."
        )


def liner_build_is_current(root: Path) -> bool:
    """True when the packaged Music app is at least as new as its sources.

    Only the packaged app proves the current code is inside it: ``dist`` and
    ``dist-electron`` can be rebuilt on their own, which used to make an old
    executable look current and skip the rebuild it needed.
    """
    liner = liner_directory(root)
    executable = liner_executable(root)
    if not executable.is_file():
        return False
    sources = _newest_mtime(
        *(liner / name for name in LINER_SOURCE_DIRS),
        liner / "package.json",
        liner / "index.html",
    )
    packaged = executable.parent / "resources" / "app.asar"
    build = _newest_mtime(executable, packaged)
    return build >= sources


def launch_music(root: Path, *, attach_to_menu: bool = False) -> int:
    """Open DowFlow Music without closing the menu or stopping its server.

    Every launch uses this function: the native Music card, the browser
    fallback endpoint and ``--music``.  Only the menu passes
    ``attach_to_menu``, because it is the only launcher allowed to reuse the
    menu's already-running central server across builds.  A source checkout
    opens its current sources at once and never packages them during a click;
    a frozen install uses the installed edition.  The short liveness probe
    catches a binary that crashes at startup instead of reporting success with
    no Music window.
    """
    global _MUSIC_ERROR
    _MUSIC_ERROR = ""
    if getattr(sys, "frozen", False):
        spec = liner_launcher_spec(
            frozen=True,
            executable=Path(sys.executable).resolve(),
            source_dir=root,
            attach_to_menu=attach_to_menu,
        )
        if spec is None:
            return _music_failure("DowFlow Music (Liner) is not installed.")
        command, working_dir = spec
    else:
        liner = liner_directory(root)
        if not (liner / "package.json").is_file():
            return _music_failure(f"DowFlow Music is missing from {liner}.")
        # A menu click must open Music, not package it: Electron Builder takes
        # minutes.  A current package is used as is, and otherwise the sources
        # run directly.  A fresh clone has no dependencies and no bundle, so
        # the first click installs and builds them once; a checkout updated
        # from Git rebuilds its stale bundle on the first click too.
        def resolve() -> tuple[list[str], Path] | None:
            return liner_launcher_spec(
                frozen=False,
                executable=Path(sys.executable).resolve(),
                source_dir=root,
                attach_to_menu=attach_to_menu,
            )

        spec = resolve()
        if spec is None:
            try:
                _prepare_music_sources(root)
            except (RuntimeError, OSError) as error:
                return _music_failure(f"DowFlow Music could not be started: {error}")
            spec = resolve()
        if spec is None:
            return _music_failure("DowFlow Music is not built in desktop/liner.")
        command, working_dir = spec
        if not Path(command[0]).is_file():
            return _music_failure(f"DowFlow Music is missing: {command[0]}")
        if Path(command[0]).name != "dowflow-music.exe":
            _log("[MUSIC] Starting the current sources (no current package).")
    _log(f"[MUSIC] Opening {command[0]}")
    # Music is a separate desktop app: it leaves the launcher's Job Object so
    # it keeps running when the DowFlow menu closes.
    options = {
        "cwd": str(working_dir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    try:
        process = subprocess.Popen(
            command,
            creationflags=SUBPROCESS_CREATION_FLAGS | breakaway_flags(),
            **options,
        )
    except OSError as error:
        if not breakaway_flags():
            return _music_failure(f"DowFlow Music could not start: {error}")
        try:
            process = subprocess.Popen(
                command,
                creationflags=SUBPROCESS_CREATION_FLAGS,
                **options,
            )
        except OSError as retry_error:
            return _music_failure(f"DowFlow Music could not start: {retry_error}")
    try:
        exit_code = process.wait(timeout=0.75)
    except subprocess.TimeoutExpired:
        return 0
    if exit_code != 0:
        return _music_failure(
            f"DowFlow Music stopped while starting (code {exit_code})."
        )
    return 0


def _open_music_from_menu(root: Path) -> dict:
    """Open Music without closing the menu window or its server."""
    global _MUSIC_ERROR
    _MUSIC_ERROR = ""
    code = launch_music(root, attach_to_menu=True)
    if code != 0:
        return {
            "success": False,
            "error": music_start_error() or "DowFlow Music could not be started.",
        }
    return {"success": True}


def _headless_requested() -> bool:
    """True on Android/Termux or with the explicit ``--android`` flag."""
    return "--android" in sys.argv or is_android()


def main() -> int:
    root = project_root()
    frozen = getattr(sys, "frozen", False)
    headless = _headless_requested()
    console_progress.disable_quick_edit()
    _allow_local_https_in_webview()

    _write("")
    _write(f" DOWFLOW {APP_VERSION}")
    _write("=" * 42)
    if headless:
        _write(" Mode: Android / Termux (no desktop window)")

    if frozen:
        if not _ensure_portable_download_folder():
            return 0
    else:
        environment_code = _restart_inside_venv(root)
        if environment_code is not None:
            return environment_code
        _ensure_dependencies(root)
        if not headless:
            # These install Windows desktop tools (WinGet, Stremio, Electron).
            _ensure_system_dependencies(root)
            _ensure_film_runtime(root)

    _start_update_log()
    try:
        if not frozen and not headless and _run_project_update(root):
            _log("[UPDATE] Starting the updated version...")
            _invalidate_dependencies(root)
            _ensure_dependencies(root)
            _ensure_system_dependencies(root)
            _ensure_film_runtime(root)
        if not frozen and not headless:
            _ensure_music_runtime(root)
        try:
            if headless:
                return _run_console_session(root, frozen, headless=True)
            return _run_console_session(root, frozen)
        except KeyboardInterrupt:
            _log("")
            _log("[INFO] DowFlow stopped.")
            return 0
    finally:
        _delete_update_log()


if __name__ == "__main__":
    if "--build-id" in sys.argv:
        # The Electron shell asks the exact backend it is about to use for its
        # build id.  Never attach to an already-running server without it.
        from config import get_runtime_build_id

        print(get_runtime_build_id())
        raise SystemExit(0)
    if "--music" in sys.argv:
        root = project_root()
        if not getattr(sys, "frozen", False):
            # ``start.bat music`` runs before the normal setup, so a fresh
            # clone opened Music with a Python that has no backend.  Create
            # the project environment and its dependencies first, like the
            # menu does, then launch with that interpreter in place.
            code = _restart_inside_venv(root)
            if code is not None:
                raise SystemExit(code)
            _ensure_dependencies(root)
        raise SystemExit(launch_music(root))
    if getattr(sys, "frozen", False) and "--choose-folder" in sys.argv:
        from folder_picker import main as folder_picker_main

        raise SystemExit(folder_picker_main(sys.argv[2:]))
    if getattr(sys, "frozen", False) and "--server" in sys.argv:
        if _local_server_enabled():
            from dowflow_local_server.__main__ import run as run_local_server

            run_local_server()
        else:
            from app import run_server

            run_server()
    else:
        raise SystemExit(main())
