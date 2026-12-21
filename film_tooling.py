"""Tooling shared by every Movies / Series setup step.

The first launch builds the Stremio fork with pnpm.  Things that broke that
build on Windows and are fixed here, once for the launcher and once for the
build script:

* a user-level ``PATHEXT`` without ``.CMD`` hides every npm shim from
  ``cmd.exe``, so ``pnpm run build`` failed with "'webpack' is not
  recognized";
* ``shutil.which`` uses that same ``PATHEXT``, so a pnpm that works in a
  terminal was reported as missing;
* pnpm 11 switches itself to the version pinned in the project's
  ``packageManager`` field, and that switch fails on Windows with ``ENOENT``
  (exit code 4294963238).  DowFlow turns it off and uses its own pnpm 11.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

# Extensions a Windows command needs; anything missing is added to the child.
REQUIRED_EXTENSIONS = (".COM", ".BAT", ".CMD")
# Written into the Stremio bundle by the build script, read by film_service.
STREMIO_PATCH_STAMP = ".dowflow-patch-sha256"
# Stremio's package.json requires pnpm 11 or newer (engines.pnpm).
MIN_PNPM_MAJOR = 11


def child_environment() -> dict[str, str]:
    """A copy of this environment with the usual executable extensions.

    Only the child gets the repaired value: the user's own setting is never
    modified.
    """
    environment = os.environ.copy()
    # Stremio pins pnpm@11.8.0 in its packageManager field.  When the running
    # pnpm differs, pnpm 11 downloads and re-runs that exact version, and the
    # switch fails on Windows with ENOENT (exit code 4294963238).  DowFlow
    # installs pnpm 11 itself, so it skips the switch.
    environment["pnpm_config_pm_on_fail"] = "ignore"
    if os.name != "nt":
        return environment
    current = environment.get("PATHEXT", "").upper()
    missing = [item for item in REQUIRED_EXTENSIONS if item not in current]
    if missing:
        environment["PATHEXT"] = ";".join(
            part for part in (environment.get("PATHEXT", "").strip(";"), *missing) if part
        )
    return environment


def known_pnpm() -> str | None:
    """pnpm in the folders npm and its standalone installer use on Windows."""
    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        candidates.append(Path(appdata) / "npm" / "pnpm.cmd")
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "pnpm" / "pnpm.exe")
        candidates.append(Path(local_app_data) / "pnpm" / "pnpm.cmd")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def shim_command(command: str) -> list[str]:
    """Run a Windows .cmd shim through cmd.exe; run other files directly."""
    if os.name == "nt" and not command.lower().endswith(".exe"):
        return ["cmd", "/c", command]
    return [command]


def pnpm_major_version(command: list[str]) -> int | None:
    """The major version a pnpm command reports, or None when it cannot run."""
    try:
        result = subprocess.run(
            [*command, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
            env=child_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in reversed((result.stdout or "").splitlines()):
        match = re.match(r"^\s*(\d+)\.\d+", line)
        if match:
            return int(match.group(1))
    return None


def pnpm_version_problem(command: list[str]) -> str | None:
    """A clear message when a found pnpm is too old for Stremio (v11+)."""
    if any(
        Path(part).name.casefold() in {"corepack", "corepack.cmd"}
        for part in command
    ):
        # Corepack runs the version the project declares.
        return None
    major = pnpm_major_version(command)
    if major is None or major >= MIN_PNPM_MAJOR:
        return None
    return (
        f"Stremio needs pnpm {MIN_PNPM_MAJOR} or newer (found {major}); "
        f"run `npm install -g pnpm@{MIN_PNPM_MAJOR}` and launch again."
    )


def pnpm_command() -> list[str] | None:
    """The command that runs pnpm, or None when it is not installed.

    A pnpm 11+ install wins over an older one left earlier on PATH: Stremio
    refuses to install with pnpm 10.
    """
    candidates: list[str] = []
    for name in ("pnpm", "pnpm.cmd"):
        found = shutil.which(name)
        if found and found not in candidates:
            candidates.append(found)
    known = known_pnpm()
    if known and known not in candidates:
        candidates.append(known)
    for candidate in candidates:
        command = shim_command(candidate)
        major = pnpm_major_version(command)
        if major is not None and major >= MIN_PNPM_MAJOR:
            return command
    if candidates:
        return shim_command(candidates[0])
    corepack = shutil.which("corepack") or shutil.which("corepack.cmd")
    if corepack is None:
        node = shutil.which("node")
        if node:
            beside_node = Path(node).with_name("corepack.cmd")
            corepack = str(beside_node) if beside_node.is_file() else None
    if corepack:
        # corepack ships with Node and knows the packageManager pinned above.
        return [*shim_command(corepack), "pnpm"]
    return None
