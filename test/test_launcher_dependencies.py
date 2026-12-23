"""Tests for launcher dependency provisioning."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import types
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher


def _fresh_flag(root: Path, fingerprint: str = "") -> Path:
    requirements = root / "requirements.txt"
    if not requirements.exists():
        requirements.write_text("Flask>=3.0,<4\n", encoding="utf-8")
    flag = root / ".venv" / launcher.DEPS_FLAG
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(fingerprint or launcher._requirements_fingerprint(root), encoding="utf-8")
    return flag


def test_confirm_accepts_o_for_oui(monkeypatch) -> None:
    monkeypatch.setattr(launcher, "_write", lambda *args, **kwargs: None)
    answers = iter(["O", "o", "oui", "y", "yes", "n", "", "non"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    results = [launcher._confirm("Install Git now? [O/n] ") for _ in range(8)]

    assert results == [True, True, True, True, True, False, False, False]


def test_fresh_flag_without_a2wsgi_runs_requirements_install(
    tmp_path, monkeypatch
) -> None:
    flag = _fresh_flag(tmp_path)
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: False)
    monkeypatch.setattr(launcher, "_chromium_is_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert flag.is_file()
    assert any("requirements.txt" in command for command in commands)


def test_matching_pins_do_not_reinstall_requirements(tmp_path, monkeypatch) -> None:
    _fresh_flag(tmp_path)
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_available", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert not any("requirements.txt" in command for command in commands)


def test_changed_pins_reinstall_requirements(tmp_path, monkeypatch) -> None:
    flag = _fresh_flag(tmp_path, fingerprint="outdated")
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert any("requirements.txt" in command for command in commands)
    assert flag.read_text(encoding="utf-8").strip() == launcher._requirements_fingerprint(
        tmp_path
    )


def test_old_flag_updates_yt_dlp_only(tmp_path, monkeypatch) -> None:
    flag = _fresh_flag(tmp_path)
    old = flag.stat().st_mtime - launcher.DEPS_MAX_AGE_SECONDS - 60
    os.utime(flag, (old, old))
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert not any("requirements.txt" in command for command in commands)
    assert any("yt-dlp" in command for command in commands)


def test_a_fresh_venv_reuses_the_cached_chromium(tmp_path, monkeypatch) -> None:
    """pip installs Playwright first; the shared browser cache is read after."""
    _fresh_flag(tmp_path, fingerprint="outdated")
    commands: list[list[str]] = []
    probes = iter([False, True])  # no Playwright yet, then the cached build

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: next(probes))
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert any("requirements.txt" in command for command in commands)
    assert not any("playwright" in command for command in commands), commands


def test_a_missing_chromium_is_installed(tmp_path, monkeypatch) -> None:
    _fresh_flag(tmp_path)
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: False)
    monkeypatch.setattr(launcher, "_chromium_is_available", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert any("chromium" in command for command in commands), commands


def test_a_failed_yt_dlp_update_still_writes_the_flag(tmp_path, monkeypatch) -> None:
    flag = _fresh_flag(tmp_path)
    old = flag.stat().st_mtime - launcher.DEPS_MAX_AGE_SECONDS - 60
    os.utime(flag, (old, old))

    def fake_run(command, **kwargs):
        return mock.Mock(returncode=1 if "yt-dlp" in command else 0)

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    launcher._ensure_dependencies(tmp_path)

    assert time.time() - flag.stat().st_mtime < 60


def test_fresh_flag_with_a2wsgi_skips_install(tmp_path, monkeypatch) -> None:
    _fresh_flag(tmp_path)
    run = mock.Mock()

    monkeypatch.setattr(launcher, "_a2wsgi_available", lambda: True)
    monkeypatch.setattr(launcher, "_chromium_is_installed", lambda: True)
    monkeypatch.setattr(launcher.subprocess, "run", run)

    launcher._ensure_dependencies(tmp_path)

    run.assert_not_called()


def test_first_launch_after_an_old_launcher_installs_a2wsgi(monkeypatch) -> None:
    from dowflow_local_server import __main__ as server_main

    available = iter([False, True])
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return mock.Mock(returncode=0)

    monkeypatch.setattr(server_main, "_a2wsgi_available", lambda: next(available))
    monkeypatch.setattr(server_main.subprocess, "run", fake_run)

    server_main._ensure_wsgi_bridge()

    assert any("a2wsgi>=1.10,<2" in command for command in commands)


def test_old_launcher_bootstrap_in_real_subprocess(tmp_path) -> None:
    shim = tmp_path / "shim"
    (shim / "pip").mkdir(parents=True)
    (shim / "sitecustomize.py").write_text(
        "import importlib.abc\n"
        "import sys\n"
        "from pathlib import Path\n"
        "MARKER = Path(__file__).with_name('a2wsgi-allowed')\n"
        "class Blocker(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'a2wsgi' and not MARKER.exists():\n"
        "            raise ImportError('a2wsgi blocked')\n"
        "        return None\n"
        "sys.meta_path.insert(0, Blocker())\n",
        encoding="utf-8",
    )
    (shim / "pip" / "__init__.py").write_text("", encoding="utf-8")
    (shim / "pip" / "__main__.py").write_text(
        "from pathlib import Path\n"
        "Path(__file__).resolve().parent.parent.joinpath('a2wsgi-allowed').write_text('yes')\n",
        encoding="utf-8",
    )
    project_root = Path(__file__).resolve().parent.parent
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(shim), str(project_root), environment.get("PYTHONPATH", ""))
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import dowflow_local_server.__main__ as server_main\n"
            "server_main._ensure_wsgi_bridge()\n"
            "import uvicorn\n"
            "from fastapi.testclient import TestClient\n"
            "from dowflow_local_server.app import create_local_server\n"
            "app = create_local_server(\n"
            "    allowed_hosts={'testserver'},\n"
            "    allowed_origins={'http://testserver'},\n"
            ")\n"
            "with TestClient(app) as client:\n"
            "    assert client.get('/api/status').status_code == 200\n"
            "print('bridge-ok')\n",
        ],
        check=False,
        cwd=project_root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "bridge-ok" in result.stdout


def test_local_server_run_heals_before_loading_app(monkeypatch) -> None:
    from dowflow_local_server import __main__ as server_main
    from dowflow_local_server import app as app_module

    events: list[str] = []
    fake_app = types.SimpleNamespace(state=types.SimpleNamespace(registry=object()))
    legacy = types.SimpleNamespace(_start_network_detection=lambda: None)

    class FakeConfig:
        def __init__(self, *args, **kwargs) -> None:
            pass

    class FakeServer:
        def __init__(self, config) -> None:
            pass

        def run(self) -> None:
            events.append("run")

    monkeypatch.setattr(server_main, "contain_process_tree", lambda: False)
    monkeypatch.setattr(server_main, "_ensure_wsgi_bridge", lambda: events.append("bridge"))
    monkeypatch.setattr(server_main, "_watch_parent", lambda registry: None)
    monkeypatch.setattr(server_main, "configure_shutdown", lambda application, server: None)
    monkeypatch.setattr(
        app_module,
        "create_local_server",
        lambda **kwargs: events.append("app") or fake_app,
    )
    import uvicorn

    monkeypatch.setitem(sys.modules, "app", legacy)
    monkeypatch.setattr(uvicorn, "Config", FakeConfig)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)

    server_main.run(host="127.0.0.1", port=8765)

    assert events.index("bridge") < events.index("app")


def test_zip_update_keeps_user_data_and_local_installs(tmp_path) -> None:
    archive = tmp_path / "archive"
    destination = tmp_path / "project"
    (archive / "app.py").parent.mkdir(parents=True)
    (archive / "app.py").write_text("new", encoding="utf-8")
    (archive / "desktop/liner/src/app.ts").parent.mkdir(parents=True)
    (archive / "desktop/liner/src/app.ts").write_text("new", encoding="utf-8")
    destination.mkdir(parents=True)
    (destination / "app.py").write_text("old", encoding="utf-8")
    (destination / "removed.py").write_text("old", encoding="utf-8")
    (destination / "desktop/liner/src/app.ts").parent.mkdir(parents=True)
    (destination / "desktop/liner/src/app.ts").write_text("old", encoding="utf-8")
    (destination / "desktop/liner/src/stale.ts").write_text("old", encoding="utf-8")
    keep = (
        "films/stremio-web/package.json",
        # FFmpeg libraries of the Streaming Server: deleting them forces a new
        # download and a server restart on every ZIP update.
        "stremio-ffmpeg/avcodec-58.dll",
        "data/dowflow-extension.json",
        "film-library.json",
        "dowflow-sources.db",
        "webview-data/Cookies",
        # Music dependencies and build: a ZIP update must not delete them, or
        # the next start reinstalls everything from scratch.
        "desktop/liner/node_modules/electron/dist/electron.exe",
        "desktop/liner/dist/index.html",
        "desktop/liner/dist-electron/main.js",
        "desktop/liner/release-build/win-unpacked/dowflow-music.exe",
    )
    for relative in keep:
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("keep", encoding="utf-8")

    launcher._copy_project_files(archive, destination)

    assert (destination / "app.py").read_text(encoding="utf-8") == "new"
    assert (destination / "desktop/liner/src/app.ts").read_text(encoding="utf-8") == "new"
    assert not (destination / "removed.py").exists()
    assert not (destination / "desktop/liner/src/stale.ts").exists()
    for relative in keep:
        assert (destination / relative).read_text(encoding="utf-8") == "keep"


def test_a_git_checkout_without_git_checks_github_without_git(
    tmp_path, monkeypatch
) -> None:
    (tmp_path / ".git").mkdir()
    calls: list[str] = []
    monkeypatch.setattr(launcher.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        launcher, "_update_from_git", lambda root: calls.append("git") or True
    )
    monkeypatch.setattr(
        launcher, "_update_from_zip", lambda root: calls.append("zip") or True
    )

    assert launcher._run_project_update(tmp_path) is True
    assert calls == ["zip"]


def test_a_git_checkout_with_git_keeps_using_git(tmp_path, monkeypatch) -> None:
    (tmp_path / ".git").mkdir()
    calls: list[str] = []
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "C:/Git/cmd/git.exe")
    monkeypatch.setattr(
        launcher, "_update_from_git", lambda root: calls.append("git") or True
    )
    monkeypatch.setattr(
        launcher, "_update_from_zip", lambda root: calls.append("zip") or False
    )

    assert launcher._run_project_update(tmp_path) is True
    assert calls == ["git"]


def test_a_zip_updated_checkout_keeps_the_github_update(tmp_path, monkeypatch) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / launcher.UPDATE_MARKER).write_text("abc123", encoding="ascii")
    calls: list[str] = []
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "C:/Git/cmd/git.exe")
    monkeypatch.setattr(
        launcher, "_update_from_git", lambda root: calls.append("git") or False
    )
    monkeypatch.setattr(
        launcher, "_update_from_zip", lambda root: calls.append("zip") or True
    )

    assert launcher._run_project_update(tmp_path) is True
    assert calls == ["zip"]


def test_project_update_forces_dependency_refresh(tmp_path, monkeypatch) -> None:
    flag = _fresh_flag(tmp_path)
    events: list[bool] = []
    music_checks: list[bool] = []

    def fake_ensure(_root: Path) -> None:
        events.append(flag.exists())

    monkeypatch.setattr(launcher, "project_root", lambda: tmp_path)
    monkeypatch.setattr(launcher, "_allow_local_https_in_webview", lambda: None)
    monkeypatch.setattr(launcher, "_write", lambda *args, **kwargs: None)
    monkeypatch.setattr(launcher, "_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(launcher, "_restart_inside_venv", lambda root: None)
    monkeypatch.setattr(launcher, "_ensure_dependencies", fake_ensure)
    monkeypatch.setattr(launcher, "_ensure_system_dependencies", lambda root: None)
    monkeypatch.setattr(launcher, "_ensure_film_runtime", lambda root: None)
    monkeypatch.setattr(
        launcher, "_ensure_music_runtime", lambda root: music_checks.append(flag.exists())
    )
    monkeypatch.setattr(launcher, "_start_update_log", lambda: None)
    monkeypatch.setattr(launcher, "_run_project_update", lambda root: True)
    monkeypatch.setattr(launcher, "_run_console_session", lambda root, frozen: 0)
    monkeypatch.setattr(launcher, "_delete_update_log", lambda: None)

    assert launcher.main() == 0
    assert events == [True, False]
    assert music_checks == [False]
