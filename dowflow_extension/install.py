"""Install DowFlow Extension in the local Stremio profile.

The Comet *engine* is left running.  Only its addon descriptor is replaced so
Stremio shows one DowFlow addon instead of two sources of the same streams.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path

import httpx

from . import ADDON_ID
from .settings import ROOT, load_settings

COMET_ADDON_ID = "stremio.comet.fast"


def install(
    profile_path: Path,
    manifest_url: str,
    keep_comet: bool = False,
) -> tuple[bool, bool]:
    if not profile_path.is_file():
        raise FileNotFoundError(profile_path)

    response = httpx.get(manifest_url, timeout=15.0)
    response.raise_for_status()
    manifest = response.json()
    if not isinstance(manifest, dict) or manifest.get("id") != ADDON_ID:
        raise RuntimeError(f"unexpected manifest from {manifest_url}: {manifest!r}")

    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    addons = profile.setdefault("profile", {}).setdefault("addons", [])
    if not isinstance(addons, list):
        raise RuntimeError("profile.addons is not a list")

    remove_ids = {ADDON_ID}
    if not keep_comet:
        remove_ids.add(COMET_ADDON_ID)

    positions = [
        index
        for index, addon in enumerate(addons)
        if isinstance(addon, dict)
        and (addon.get("manifest") or {}).get("id") in remove_ids
    ]
    insert_at = positions[0] if positions else len(addons)
    remaining = [
        addon
        for addon in addons
        if not (
            isinstance(addon, dict)
            and (addon.get("manifest") or {}).get("id") in remove_ids
        )
    ]
    descriptor = {
        "manifest": manifest,
        "transportUrl": manifest_url,
        "flags": {"official": False, "protected": False},
    }
    remaining.insert(min(insert_at, len(remaining)), descriptor)
    profile["profile"]["addons"] = remaining

    backup = profile_path.with_name(
        f"{profile_path.name}.dowflow-backup-{time.strftime('%Y%m%d-%H%M%S')}"
    )
    shutil.copy2(profile_path, backup)

    temporary = profile_path.with_name(f"{profile_path.name}.dowflow-tmp")
    temporary.write_text(
        json.dumps(profile, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, profile_path)
    return (COMET_ADDON_ID in remove_ids, True)


def addon_state(profile_path: Path, manifest_url: str = "") -> dict:
    """Describe whether our addon is present in the Stremio profile.

    Read-only: the configuration page shows the real state instead of asking
    the user to guess why the addon is missing from Stremio's source list.
    """
    state: dict = {
        "installed": False,
        "url": "",
        "profile": str(profile_path),
        "profile_exists": profile_path.is_file(),
        "expected_url": manifest_url,
        "url_matches": False,
    }
    if not state["profile_exists"]:
        return state
    try:
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    addons = (profile.get("profile") or {}).get("addons") if isinstance(profile, dict) else None
    for addon in addons if isinstance(addons, list) else []:
        if not isinstance(addon, dict):
            continue
        if (addon.get("manifest") or {}).get("id") != ADDON_ID:
            continue
        state["installed"] = True
        state["url"] = str(addon.get("transportUrl") or "")
        state["url_matches"] = bool(manifest_url) and state["url"] == manifest_url
    return state


def main() -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Install DowFlow Extension in Stremio")
    parser.add_argument(
        "--profile",
        type=Path,
        default=ROOT / "film-library.json",
        help="Path to film-library.json",
    )
    parser.add_argument(
        "--manifest-url",
        default=settings.manifest_url,
        help="URL of the running DowFlow Extension manifest",
    )
    parser.add_argument(
        "--keep-comet",
        action="store_true",
        help="Keep the Comet addon entry (not recommended: duplicate streams)",
    )
    args = parser.parse_args()
    removed_comet, installed = install(args.profile, args.manifest_url, args.keep_comet)
    print(f"Profile: {args.profile}")
    print(f"Comet addon removed: {removed_comet}")
    print(f"DowFlow Extension installed: {installed}")
    print("Reload Stremio (Ctrl+R) to refresh the addon list.")


if __name__ == "__main__":
    main()
