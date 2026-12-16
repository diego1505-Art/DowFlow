"""Tooling shared by every Movies / Series setup step.

The first launch builds the Stremio fork with pnpm.  Two things broke that
build on Windows and are fixed here, once for the launcher and once for the
build script:

* a user-level ``PATHEXT`` without ``.CMD`` hides every npm shim from
  ``cmd.exe``, so ``pnpm run build`` failed with "'webpack' is not
  recognized";
* ``shutil.which`` uses that same ``PATHEXT``, so a pnpm that works in a
  terminal was reported as missing.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# Extensions a Windows command needs; anything missing is added to the child.
REQUIRED_EXTENSIONS = (".COM", ".BAT", ".CMD")
# Written into the Stremio bundle by the build script, read by film_service.
STREMIO_PATCH_STAMP = ".dowflow-patch-sha256"


def child_environment() -> dict[str, str]:
    """A copy of this environment with the usual executable extensions.

    Only the child gets the repaired value: the user's own setting is never
    modified.
    """
    environment = os.environ.copy()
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


def pnpm_command() -> list[str] | None:
    """The command that runs pnpm, or None when it is not installed."""
    pnpm = shutil.which("pnpm") or shutil.which("pnpm.cmd") or known_pnpm()
    if pnpm:
        return shim_command(pnpm)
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
