"""DowFlow Music must open from its sources when the package is missing.

The menu used to run ``release-build/win-unpacked/dowflow-music.exe`` without
checking that the file existed.  A failed package build left only its
``app.asar``, so every click on the Music card started nothing at all.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher

ELECTRON = "electron.exe" if os.name == "nt" else "electron"


def _liner_tree(root: Path, *, packaged: bool) -> Path:
    app = root / "desktop" / "liner"
    (app / "dist").mkdir(parents=True)
    (app / "dist-electron").mkdir(parents=True)
    (app / "node_modules" / "electron" / "dist").mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")
    (app / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    (app / "dist-electron" / "main.js").write_text("", encoding="utf-8")
    (app / "node_modules" / "electron" / "dist" / ELECTRON).write_text("", encoding="utf-8")
    if packaged:
        executable = app / "release-build" / "win-unpacked" / "dowflow-music.exe"
        executable.parent.mkdir(parents=True)
        executable.write_text("", encoding="utf-8")
    return app


def test_launch_command_uses_the_sources_when_the_package_is_missing(tmp_path: Path) -> None:
    app = _liner_tree(tmp_path, packaged=False)

    command = launcher.liner_launch_command(tmp_path, attach_to_menu=True)

    assert Path(command[0]).is_file()
    assert Path(command[0]).name == ELECTRON
    assert str(app) in command
    assert launcher.LINER_ATTACH_MENU_FLAG in command


def test_launch_command_prefers_the_packaged_app(tmp_path: Path) -> None:
    _liner_tree(tmp_path, packaged=True)

    command = launcher.liner_launch_command(tmp_path)

    assert Path(command[0]).name == "dowflow-music.exe"


def test_launch_music_opens_the_sources_without_packaging_them(tmp_path: Path) -> None:
    """A click must open Music; electron-builder takes minutes."""
    _liner_tree(tmp_path, packaged=False)
    process = MagicMock()
    process.wait.side_effect = subprocess.TimeoutExpired("dowflow-music", 1)

    with (
        patch.object(launcher, "liner_build_is_current", return_value=False),
        patch("build_export.build_liner_app") as builder,
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        code = launcher.launch_music(tmp_path, attach_to_menu=True)

    assert code == 0
    builder.assert_not_called()
    started = popen.call_args.args[0]
    assert Path(started[0]).is_file()
    assert Path(started[0]).name == ELECTRON


def test_launch_music_reports_a_missing_build(tmp_path: Path) -> None:
    (tmp_path / "desktop" / "liner").mkdir(parents=True)
    (tmp_path / "desktop" / "liner" / "package.json").write_text("{}", encoding="utf-8")

    with (
        patch.object(launcher, "_liner_build_attempt_allowed", return_value=True),
        patch("build_export.build_liner_app", side_effect=RuntimeError("no builder")),
        patch.object(launcher.subprocess, "Popen") as popen,
    ):
        code = launcher.launch_music(tmp_path)

    assert code == 1
    popen.assert_not_called()


if __name__ == "__main__":
    sys.exit(0)
