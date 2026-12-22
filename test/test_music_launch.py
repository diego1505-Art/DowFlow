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
import pytest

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


def test_launch_music_rebuilds_an_outdated_bundle(tmp_path: Path) -> None:
    """A checkout updated by git pull must not keep showing the old interface."""
    app = _liner_tree(tmp_path)
    for relative in (
        "node_modules/typescript/bin/tsc",
        "node_modules/vite/bin/vite.js",
        "node_modules/electron/install.js",
    ):
        path = app / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    source = app / "src" / "App.tsx"
    source.parent.mkdir(parents=True)
    source.write_text("export default function App() { return null; }\n")
    later = time.time() + _SOURCE_AGE_SECONDS
    os.utime(source, (later, later))
    process = _process()
    rebuilt: list[Path] = []

    def toolchain(_root, liner):
        rebuilt.append(liner)
        for relative in ("dist/index.html", "dist-electron/main.js"):
            path = liner / relative
            path.write_text("", encoding="utf-8")
            os.utime(path, (later + 1, later + 1))

    with (
        patch("build_export._liner_toolchain", side_effect=toolchain),
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        code = launcher.launch_music(tmp_path)

    assert code == 0
    assert rebuilt == [app]
    assert Path(popen.call_args.args[0][0]).name == ELECTRON


def test_launch_music_rebuilds_sources_instead_of_running_a_stale_package(
    tmp_path: Path,
) -> None:
    """A stale package must not hide the current sources after a Git update."""
    app = _liner_tree(tmp_path, packaged=True, package_age=600)
    for relative in (
        "node_modules/typescript/bin/tsc",
        "node_modules/vite/bin/vite.js",
        "node_modules/electron/install.js",
    ):
        path = app / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    source = app / "src" / "App.tsx"
    source.parent.mkdir(parents=True)
    source.write_text(
        "export default function App() { return null; }\n", encoding="utf-8"
    )
    later = time.time() + _SOURCE_AGE_SECONDS
    os.utime(source, (later, later))
    process = _process()
    rebuilt: list[Path] = []

    def toolchain(_root, liner):
        rebuilt.append(liner)
        for relative in ("dist/index.html", "dist-electron/main.js"):
            path = liner / relative
            path.write_text("", encoding="utf-8")
            os.utime(path, (later + 1, later + 1))

    with (
        patch("build_export._liner_toolchain", side_effect=toolchain),
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        code = launcher.launch_music(tmp_path, attach_to_menu=True)

    assert code == 0
    assert rebuilt == [app]
    started = popen.call_args.args[0]
    assert Path(started[0]).name == ELECTRON


def _install_result(*_args, **_kwargs) -> MagicMock:
    """Stand-in for a successful pnpm install: it creates the toolchain."""
    return MagicMock(returncode=0, stdout="", stderr="")


@pytest.mark.skipif(os.name != "nt", reason="Windows command shims are .cmd files")
def test_music_installer_finds_npm_cmd_when_pathext_omits_cmd(
    monkeypatch, tmp_path: Path
) -> None:
    node_dir = tmp_path / "nodejs"
    node_dir.mkdir()
    node = node_dir / "node.exe"
    npm = node_dir / "npm.cmd"
    node.write_text("", encoding="utf-8")
    npm.write_text("", encoding="utf-8")
    monkeypatch.setenv("PATH", str(node_dir))
    monkeypatch.setenv("PATHEXT", ".EXE")
    monkeypatch.setattr(
        launcher.shutil,
        "which",
        lambda name: str(node) if name == "node" else None,
    )

    command = launcher._music_install_command(tmp_path)

    assert command == ["cmd", "/c", str(npm), "install", "--no-audit", "--no-fund"]


@pytest.mark.skipif(os.name != "nt", reason="PATHEXT only exists on Windows")
def test_music_install_repairs_pathext_for_child_process(monkeypatch, tmp_path: Path) -> None:
    observed: dict[str, str] = {}

    def capture_environment(command, cwd, timeout, env):
        observed.update(env)
        return _install_result()

    monkeypatch.setenv("PATHEXT", ".EXE")
    monkeypatch.setattr(launcher, "_run", capture_environment)

    launcher._run_music_command(["cmd", "/c", "npm.cmd", "install"], tmp_path)

    assert ".CMD" in observed["PATHEXT"].upper()
    assert os.environ["PATHEXT"] == ".EXE"


def test_music_installer_uses_bundled_npm_when_pnpm_shim_is_unreadable(
    monkeypatch, tmp_path: Path
) -> None:
    node = tmp_path / "node.exe"
    node.write_text("", encoding="utf-8")
    pnpm = tmp_path / "pnpm.cmd"
    pnpm.write_text("", encoding="utf-8")
    npm_cli = tmp_path / "node_modules" / "npm" / "bin" / "npm-cli.js"
    npm_cli.parent.mkdir(parents=True)
    npm_cli.write_text("", encoding="utf-8")

    monkeypatch.setattr(launcher, "_node_for_music", lambda _root: str(node))
    monkeypatch.setattr(
        launcher,
        "_which_music_command",
        lambda name: str(pnpm) if name == "pnpm" else None,
    )
    monkeypatch.setattr(launcher, "_music_command_is_readable", lambda _path: False)

    assert launcher._music_install_command(tmp_path) == [
        str(node),
        str(npm_cli.resolve()),
        "install",
        "--no-audit",
        "--no-fund",
    ]


def test_launch_music_installs_a_fresh_checkout_then_opens_it(
    tmp_path: Path,
) -> None:
    """A blank clone has no dependencies: the first click sets them up."""
    app = tmp_path / "desktop" / "liner"
    app.mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")
    process = _process()

    def install(*_args, **_kwargs):
        (app / "node_modules" / "typescript" / "bin").mkdir(parents=True)
        (app / "node_modules" / "typescript" / "bin" / "tsc").write_text("")
        (app / "node_modules" / "vite" / "bin").mkdir(parents=True)
        (app / "node_modules" / "vite" / "bin" / "vite.js").write_text("")
        (app / "node_modules" / "electron" / "dist").mkdir(parents=True)
        (app / "node_modules" / "electron" / "dist" / ELECTRON).write_text("")
        return _install_result()

    def toolchain(_root, liner):
        (liner / "dist").mkdir(exist_ok=True)
        (liner / "dist" / "index.html").write_text("")
        (liner / "dist-electron").mkdir(exist_ok=True)
        (liner / "dist-electron" / "main.js").write_text("")

    with (
        patch.object(
            launcher, "_music_install_command", return_value=["pnpm", "install"]
        ),
        patch.object(launcher, "_run_music_command", side_effect=install) as run,
        patch("build_export._liner_toolchain", side_effect=toolchain),
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
        patch("build_export.build_liner_app") as builder,
    ):
        code = launcher.launch_music(tmp_path)

    assert code == 0
    assert run.call_args.args[0] == ["pnpm", "install"]
    builder.assert_not_called()
    assert Path(popen.call_args.args[0][0]).name == ELECTRON


def test_launch_music_reports_a_failed_install(tmp_path: Path) -> None:
    app = tmp_path / "desktop" / "liner"
    app.mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")
    failed = MagicMock(returncode=1, stdout="", stderr="ERR_PNPM_FETCH_404 no network")

    with (
        patch.object(
            launcher, "_music_install_command", return_value=["pnpm", "install"]
        ),
        patch.object(launcher, "_run", return_value=failed),
        patch.object(launcher.subprocess, "Popen") as popen,
    ):
        assert launcher.launch_music(tmp_path) == 1

    popen.assert_not_called()
    assert "no network" in launcher.music_start_error()


def test_launch_music_downloads_electron_after_a_blocked_postinstall(
    tmp_path: Path,
) -> None:
    """pnpm skips dependency postinstalls, so the runtime needs a second step."""
    app = tmp_path / "desktop" / "liner"
    app.mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")
    for relative in (
        "node_modules/typescript/bin/tsc",
        "node_modules/vite/bin/vite.js",
        "node_modules/electron/install.js",
    ):
        path = app / relative
        path.parent.mkdir(parents=True)
        path.write_text("")
    process = _process()
    commands: list[list[str]] = []

    def run(command, _cwd, timeout=1800, **_kwargs):
        commands.append(command)
        dist = app / "node_modules" / "electron" / "dist"
        dist.mkdir(parents=True, exist_ok=True)
        (dist / ELECTRON).write_text("")
        return _install_result()

    def toolchain(_root, liner):
        (liner / "dist").mkdir(exist_ok=True)
        (liner / "dist" / "index.html").write_text("")
        (liner / "dist-electron").mkdir(exist_ok=True)
        (liner / "dist-electron" / "main.js").write_text("")

    with (
        patch.object(launcher, "_run", side_effect=run),
        patch("build_export._liner_toolchain", side_effect=toolchain),
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        assert launcher.launch_music(tmp_path) == 0

    assert len(commands) == 1
    assert Path(commands[0][1]).name == "install.js"
    assert Path(popen.call_args.args[0][0]).name == ELECTRON


def _music_sources_without_dependencies(tmp_path: Path) -> Path:
    app = tmp_path / "desktop" / "liner"
    app.mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")
    return app


def test_first_launch_offers_the_music_setup(tmp_path: Path, monkeypatch) -> None:
    """A fresh checkout can install Music before the first Music click."""
    _music_sources_without_dependencies(tmp_path)
    events: list[str] = []
    monkeypatch.setattr(launcher, "_log", lambda message="": events.append(str(message)))
    monkeypatch.setattr(
        launcher, "_confirm", lambda prompt: events.append(prompt) or True
    )
    monkeypatch.setattr(
        launcher, "_prepare_music_sources", lambda root: events.append("prepared")
    )

    launcher._ensure_music_runtime(tmp_path)

    assert launcher.MUSIC_SETUP_PROMPT in events
    assert "prepared" in events


def test_first_launch_skips_the_music_setup_when_declined(
    tmp_path: Path, monkeypatch
) -> None:
    _music_sources_without_dependencies(tmp_path)
    prepare = MagicMock()
    monkeypatch.setattr(launcher, "_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(launcher, "_confirm", lambda prompt: False)
    monkeypatch.setattr(launcher, "_prepare_music_sources", prepare)

    launcher._ensure_music_runtime(tmp_path)

    prepare.assert_not_called()


def test_first_launch_does_not_offer_music_setup_when_ready(
    tmp_path: Path, monkeypatch
) -> None:
    _liner_tree(tmp_path)
    confirm = MagicMock(return_value=True)
    prepare = MagicMock()
    monkeypatch.setattr(launcher, "_confirm", confirm)
    monkeypatch.setattr(launcher, "_prepare_music_sources", prepare)

    launcher._ensure_music_runtime(tmp_path)

    confirm.assert_not_called()
    prepare.assert_not_called()


def test_a_failed_music_setup_does_not_stop_the_launch(
    tmp_path: Path, monkeypatch
) -> None:
    _music_sources_without_dependencies(tmp_path)
    lines: list[str] = []
    monkeypatch.setattr(launcher, "_log", lambda message="": lines.append(str(message)))
    monkeypatch.setattr(launcher, "_confirm", lambda prompt: True)

    def fail(_root) -> None:
        raise RuntimeError("no network")

    monkeypatch.setattr(launcher, "_prepare_music_sources", fail)

    launcher._ensure_music_runtime(tmp_path)

    assert any("no network" in line for line in lines)


def test_a_second_click_does_not_install_again(tmp_path: Path) -> None:
    _liner_tree(tmp_path)
    process = _process()

    with (
        patch.object(launcher, "_run") as run,
        patch.object(launcher.subprocess, "Popen", return_value=process),
    ):
        assert launcher.launch_music(tmp_path) == 0

    run.assert_not_called()


def test_launch_music_explains_a_checkout_without_node(tmp_path: Path) -> None:
    app = tmp_path / "desktop" / "liner"
    app.mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")

    with (
        patch.object(launcher, "_music_install_command", return_value=None),
        patch.object(launcher.subprocess, "Popen") as popen,
    ):
        code = launcher.launch_music(tmp_path)

    assert code == 1
    popen.assert_not_called()
    assert "Node.js" in launcher.music_start_error()
