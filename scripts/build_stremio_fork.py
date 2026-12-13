#!/usr/bin/env python3
"""Rebuild DowFlow's Stremio fork from its pinned upstream commit.

The versioned definition of the fork lives in ``stremio/``: a pinned upstream
commit, a patch and its checksum.  ``films/stremio-web`` is only a checkout
produced from them, so this script can recreate it on any machine.

    python scripts/build_stremio_fork.py --check   # verify only
    python scripts/build_stremio_fork.py           # verify, install, build
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TextIO

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FORK_DIR = PROJECT_ROOT / "films" / "stremio-web"
UPSTREAM_FILE = PROJECT_ROOT / "stremio" / "UPSTREAM.json"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from film_tooling import child_environment, pnpm_command  # noqa: E402


def upstream() -> dict:
    data = json.loads(UPSTREAM_FILE.read_text(encoding="utf-8"))
    for key in ("repository", "commit", "patch", "patch_sha256"):
        if not data.get(key):
            raise SystemExit(f"{UPSTREAM_FILE} has no {key!r}")
    return data


def patch_path(data: dict) -> Path:
    path = PROJECT_ROOT / "stremio" / data["patch"]
    if not path.is_file():
        raise SystemExit(f"The fork patch is missing: {path}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != data["patch_sha256"]:
        raise SystemExit(
            "The fork patch does not match UPSTREAM.json "
            f"({digest} != {data['patch_sha256']}). "
            "Update patch_sha256 after regenerating the patch."
        )
    return path


def run(
    command: list[str],
    cwd: Path,
    *,
    capture: bool = False,
    log: "TextIO | None" = None,
) -> subprocess.CompletedProcess:
    """Run one command, captured, raised on failure, or written to a log."""
    if log is not None:
        # the whole output: a webpack failure says why, its last lines do not
        log.write(f"\n$ {' '.join(command)}\n")
        log.flush()
        result = subprocess.run(
            command,
            cwd=str(cwd),
            text=True,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
            env=child_environment(),
        )
        log.write(f"\n[exit {result.returncode}]\n")
        log.flush()
        return result
    result = subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        capture_output=capture,
        check=False,
        env=child_environment(),
    )
    if result.returncode != 0 and not capture:
        raise SystemExit(f"Command failed ({result.returncode}): {' '.join(command)}")
    return result


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return run(["git", *args], cwd, capture=True)


def checkout_exists() -> bool:
    return (FORK_DIR / ".git").exists() and (FORK_DIR / "package.json").is_file()


def clone_pinned(data: dict) -> None:
    """Fetch only the pinned commit into ``films/stremio-web``.

    A full clone downloads the whole history: 400 MB and still running after
    20 minutes on a 4 Mbps link.  The shallow fetch of that one commit took
    29 seconds and 24 MB, so a first launch no longer waits on unused commits.
    """
    FORK_DIR.parent.mkdir(parents=True, exist_ok=True)
    if FORK_DIR.exists() and any(FORK_DIR.iterdir()):
        if (FORK_DIR / ".git").is_dir() and not (FORK_DIR / "package.json").is_file():
            # A first launch stopped after `git init` leaves this: DowFlow made
            # the folder, so it removes it instead of blocking every launch.
            print(f"Removing the incomplete checkout {FORK_DIR} ...")
            shutil.rmtree(FORK_DIR, ignore_errors=True)
        if FORK_DIR.exists() and any(FORK_DIR.iterdir()):
            raise SystemExit(
                f"{FORK_DIR} exists but is not a Git checkout; move it away first."
            )
    print(f"Fetching the pinned commit {data['commit'][:7]} of {data['repository']} ...")
    init = run(["git", "init", "--quiet", str(FORK_DIR)], PROJECT_ROOT, capture=True)
    if init.returncode != 0:
        raise SystemExit(f"Could not create {FORK_DIR}: {init.stderr.strip()}")
    remote = run(
        ["git", "remote", "add", "origin", data["repository"]],
        FORK_DIR,
        capture=True,
    )
    if remote.returncode != 0:
        raise SystemExit(f"Could not add the Stremio remote: {remote.stderr.strip()}")
    fetched = run(
        ["git", "fetch", "--depth", "1", "origin", data["commit"]],
        FORK_DIR,
        capture=True,
    )
    if fetched.returncode != 0:
        # A server that refuses a bare commit still gets the full clone.
        print("The shallow fetch failed; cloning the whole repository instead ...")
        shutil.rmtree(FORK_DIR, ignore_errors=True)
        run(["git", "clone", "--no-checkout", data["repository"], str(FORK_DIR)], PROJECT_ROOT)
    else:
        run(["git", "checkout", "--detach", "FETCH_HEAD"], FORK_DIR)
    if not (FORK_DIR / "package.json").is_file():
        run(["git", "checkout", "--detach", data["commit"]], FORK_DIR)


def ensure_checkout(data: dict, *, allow_clone: bool) -> None:
    """Create or repair ``films/stremio-web`` at the pinned commit, patched."""
    if not checkout_exists():
        if not allow_clone:
            raise SystemExit(
                f"{FORK_DIR} is not a Stremio checkout. "
                "Run this script without --check to clone it."
            )
        clone_pinned(data)

    head = git(FORK_DIR, "rev-parse", "HEAD")
    if head.returncode != 0:
        raise SystemExit(f"{FORK_DIR} is not a usable Git repository")
    current = head.stdout.strip()
    if current != data["commit"]:
        print(f"Checking out the pinned commit {data['commit']} ...")
        fetched = git(FORK_DIR, "fetch", "origin", data["commit"], "--quiet")
        if fetched.returncode != 0:
            fetched = git(FORK_DIR, "fetch", "origin", "--quiet")
        checked_out = git(FORK_DIR, "checkout", "--detach", data["commit"])
        if fetched.returncode != 0 or checked_out.returncode != 0:
            raise SystemExit(
                f"{FORK_DIR} is at {current}, not at the pinned {data['commit']}, "
                "and the pinned commit could not be checked out."
            )


def apply_patch(data: dict) -> None:
    patch = patch_path(data)
    applied = run(
        ["git", "apply", "--reverse", "--check", str(patch)],
        FORK_DIR,
        capture=True,
    )
    if applied.returncode == 0:
        print("The DowFlow patch is already applied.")
        return
    check = run(["git", "apply", "--check", str(patch)], FORK_DIR, capture=True)
    if check.returncode != 0:
        raise SystemExit(
            "The DowFlow patch does not apply to this checkout:\n"
            f"{check.stderr.strip() or check.stdout.strip()}"
        )
    run(["git", "apply", str(patch)], FORK_DIR)
    print("Applied stremio/patches/0001-dowflow-web-fork.patch.")


def package_manager() -> list[str]:
    command = pnpm_command()
    if command is None:
        raise SystemExit(
            "pnpm is required to build the Stremio fork: install pnpm 11 or enable "
            "corepack (`corepack enable`)."
        )
    return command


def build() -> None:
    manager = package_manager()
    log_path = PROJECT_ROOT / "logs" / "stremio-fork-build.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Install and build output: {log_path}")
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        print("Installing the pinned dependencies ...")
        code = run([*manager, "install", "--frozen-lockfile"], FORK_DIR, log=log).returncode
        if code != 0:
            raise SystemExit(f"pnpm install failed ({code}); see {log_path}")
        print("Building the web application ...")
        code = run([*manager, "run", "build"], FORK_DIR, log=log).returncode
        if code != 0:
            raise SystemExit(f"pnpm run build failed ({code}); see {log_path}")
    index = FORK_DIR / "build" / "index.html"
    if not index.is_file():
        raise SystemExit(f"The build did not produce {index}")
    print(f"Stremio bundle ready: {index.parent}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the pinned checkout and the patch, without building",
    )
    args = parser.parse_args()

    data = upstream()
    patch_path(data)
    ensure_checkout(data, allow_clone=not args.check)
    apply_patch(data)
    if args.check:
        print(f"Fork definition verified: {data['commit'][:7]} + DowFlow patch.")
        return 0
    build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
