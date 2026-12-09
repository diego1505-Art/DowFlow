"""DowFlow Music must open the current code, in one click.

The menu used to run ``release-build/win-unpacked/dowflow-music.exe`` without
checking that the file existed.  A failed package build left only its
``app.asar``, so every click started nothing.  A stale package had the opposite
fault: it existed and hid every fix made after the build.  The rule is now one
decision, made in ``liner_launcher_spec``: the package only while it is newer
than its sources, the sources through Electron otherwise.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher

ELECTRON = "electron.exe" if os.name == "nt" else "electron"
# Sources are stamped this many seconds before a fresh package, so the
# comparison cannot depend on the file-system clock.
_SOURCE_AGE_SECONDS = 10.0


def _liner_tree(
    root: Path,
    *,
    packaged: bool = False,
    package_age: float = 0.0,
) -> Path:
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
        now = time.time()
        # The file-system clock on Windows is coarse, and a fast disk can give
        # the freshly written sources the same tick as the package.  The
        # comparison would then see an equal age and call the package stale.
        # The sources are stamped well before `now` so the intent is explicit
        # and the test cannot depend on how fast the disk is.
        for path in (
            app / "package.json",
            app / "dist" / "index.html",
            app / "dist-electron" / "main.js",
        ):
            stamp = now - _SOURCE_AGE_SECONDS
            os.utime(path, (stamp, stamp))
        stamp = now - package_age
        os.utime(executable, (stamp, stamp))
    return app


def _process() -> MagicMock:
    process = MagicMock()
    process.wait.side_effect = subprocess.TimeoutExpired("dowflow-music", 1)
    return process


def test_launch_music_opens_the_sources_without_packaging_them(tmp_path: Path) -> None:
    """Electron Builder takes minutes; a click must open the window now."""
    _liner_tree(tmp_path)
    process = _process()

    with (
        patch("build_export.build_liner_app") as builder,
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        code = launcher.launch_music(tmp_path, attach_to_menu=True)

    assert code == 0
    builder.assert_not_called()
    started = popen.call_args.args[0]
    assert Path(started[0]).name == ELECTRON
    assert Path(started[0]).is_file()


def test_launch_music_does_not_run_a_stale_package(tmp_path: Path) -> None:
    """An old exe must not hide the fixes made after it was built."""
    _liner_tree(tmp_path, packaged=True, package_age=600)
    process = _process()

    with patch.object(launcher.subprocess, "Popen", return_value=process) as popen:
        code = launcher.launch_music(tmp_path)

    assert code == 0
    assert Path(popen.call_args.args[0][0]).name == ELECTRON


def test_launch_music_treats_a_newer_bundle_as_a_stale_package(tmp_path: Path) -> None:
    """Rebuilding dist/ by hand must not leave the old exe in charge."""
    app = _liner_tree(tmp_path, packaged=True, package_age=5)
    bundle = app / "dist" / "index.html"
    now = time.time()
    os.utime(bundle, (now, now))
    process = _process()

    with patch.object(launcher.subprocess, "Popen", return_value=process) as popen:
        code = launcher.launch_music(tmp_path)

    assert code == 0
    assert Path(popen.call_args.args[0][0]).name == ELECTRON


def test_launch_music_uses_a_current_package(tmp_path: Path) -> None:
    _liner_tree(tmp_path, packaged=True, package_age=0)
    process = _process()

    with patch.object(launcher.subprocess, "Popen", return_value=process) as popen:
        code = launcher.launch_music(tmp_path)

    assert code == 0
    assert Path(popen.call_args.args[0][0]).name == "dowflow-music.exe"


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
