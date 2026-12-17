"""Build the four limited DowFlow setups into ``dist-limitee/``.

The limited drop installs under ``%LOCALAPPDATA%\\DowFlow-Limitee``, so it
never reuses the playlists, watch history and configuration of a normal
``%LOCALAPPDATA%\\DowFlow`` install.  The four setups share that root and its
``data`` folder: the menu setup also brings Music, and the three single
editions add only their own submenu.

Run it from the project checkout with the build virtual environment::

    PYTHONUTF8=1 .venv/Scripts/python.exe scripts/build_dist_limitee.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build_export  # noqa: E402

OUTPUT = ROOT / "dist-limitee"
INSTALL_DIR = r"{localappdata}\DowFlow-Limitee"
APP_IDS = {
    "all": "DowFlow.Limitee.Menu",
    "video": "DowFlow.Limitee.Video",
    "film": "DowFlow.Limitee.Film",
    "music": "DowFlow.Limitee.Music",
}
ORDER = ("all", "video", "film", "music")


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for item in OUTPUT.iterdir():
        if item.is_file():
            item.unlink()
    # Force a fresh Music backend: the menu setup embeds it in Liner.
    shutil.rmtree(ROOT / "build" / "out" / "DowFlow-Music", ignore_errors=True)
    for scope in ORDER:
        edition = build_export.EDITIONS[scope]
        print(f"=== {edition['name']} ===", flush=True)
        result = build_export.build_executable(
            scope,
            str(edition["name"]),
            ROOT,
            installer=True,
            output_dir=OUTPUT,
            install_dir=INSTALL_DIR,
            app_id=APP_IDS[scope],
        )
        print(result, flush=True)
    setups = sorted(path.name for path in OUTPUT.iterdir() if path.is_file())
    print("Setups:", ", ".join(setups), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
