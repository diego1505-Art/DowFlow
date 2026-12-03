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


def _read_profile(profile_path: Path) -> dict:
    """Load the Stremio profile, or start an empty one for a fresh install."""
    if not profile_path.is_file():
        return {"profile": {"addons": []}}
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    if not isinstance(profile, dict):
        raise RuntimeError(f"{profile_path} is not a Stremio profile")
    return profile


def _addons(profile: dict) -> list:
    block = profile.setdefault("profile", {})
    if not isinstance(block, dict):
        raise RuntimeError("profile is not an object")
    addons = block.setdefault("addons", [])
    if not isinstance(addons, list):
        raise RuntimeError("profile.addons is not a list")
    return addons


def _descriptor(manifest: dict, manifest_url: str) -> dict:
    return {
        "manifest": manifest,
        "transportUrl": manifest_url,
        "flags": {"official": False, "protected": False},
    }


def _manifest_id(addon: object) -> str:
    if not isinstance(addon, dict):
        return ""
    return str((addon.get("manifest") or {}).get("id") or "")


def _upsert(addons: list, manifest: dict, manifest_url: str, keep_comet: bool) -> tuple[bool, bool]:
    """Replace every DowFlow descriptor by exactly one at ``manifest_url``.

    Returns ``(comet_removed, changed)``.  The comparison is made on the whole
    addon list, so a second call on an already migrated profile writes nothing:
    the migration is idempotent and never grows duplicate entries.
    """
    remove_ids = {ADDON_ID} if keep_comet else {ADDON_ID, COMET_ADDON_ID}
    removed_comet = not keep_comet and any(
        _manifest_id(addon) == COMET_ADDON_ID for addon in addons
    )
    before = json.dumps(addons, sort_keys=True, ensure_ascii=False)
    positions = [
        index
        for index, addon in enumerate(addons)
        if _manifest_id(addon) in remove_ids
    ]
    insert_at = positions[0] if positions else len(addons)
    remaining = [
        addon for addon in addons if _manifest_id(addon) not in remove_ids
    ]
    remaining.insert(min(insert_at, len(remaining)), _descriptor(manifest, manifest_url))
    addons[:] = remaining
    changed = json.dumps(addons, sort_keys=True, ensure_ascii=False) != before
    return removed_comet, changed


def _write_profile(profile_path: Path, profile: dict) -> None:
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    if profile_path.is_file():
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


def install(
    profile_path: Path,
    manifest_url: str,
    keep_comet: bool = False,
) -> tuple[bool, bool]:
    """Install (or repair) the addon descriptor in the Stremio profile.

    A missing profile is created: a fresh DowFlow install has no
    ``film-library.json`` yet, and asking the user to produce one first made
    the install button fail with a 500.
    """
    response = httpx.get(manifest_url, timeout=15.0)
    response.raise_for_status()
    manifest = response.json()
    if not isinstance(manifest, dict) or manifest.get("id") != ADDON_ID:
        raise RuntimeError(f"unexpected manifest from {manifest_url}: {manifest!r}")

    profile = _read_profile(profile_path)
    addons = _addons(profile)
    removed_comet, changed = _upsert(addons, manifest, manifest_url, keep_comet)
    if changed:
        _write_profile(profile_path, profile)
    return (removed_comet, True)


def migrate(
    profile_path: Path,
    manifest_url: str,
    manifest: dict,
    keep_comet: bool = True,
) -> bool:
    """Move an existing addon entry to the URL currently served.

    The old standalone addon listened on 8090, which central mode never starts:
    a profile installed before P2.2 kept an unreachable transport and Stremio
    answered "No addons were requested for streams!".  The manifest is passed
    in memory, so this runs at startup without any network request.
    """
    if not profile_path.is_file():
        return False
    try:
        profile = _read_profile(profile_path)
        addons = _addons(profile)
    except (OSError, ValueError, RuntimeError):
        return False
    if not any(_manifest_id(addon) == ADDON_ID for addon in addons):
        return False
    _removed, changed = _upsert(addons, manifest, manifest_url, keep_comet)
    if changed:
        _write_profile(profile_path, profile)
    return changed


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
