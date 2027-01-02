"""Android-only edition: APK, Termux run, paths, tools and APK assets."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import platform_support

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_android_detection_uses_env_flag(monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_ANDROID", raising=False)
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    assert platform_support.is_android() is False
    monkeypatch.setenv("DOWFLOW_ANDROID", "1")
    assert platform_support.is_android() is True


def test_termux_detection_and_shared_download_folder(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_ANDROID", raising=False)
    monkeypatch.delenv("DOWFLOW_DEFAULT_DOWNLOAD_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.setenv("PREFIX", str(tmp_path / "usr"))
    assert platform_support.is_android() is False

    termux_prefix = tmp_path / "com.termux" / "files" / "usr"
    termux_prefix.mkdir(parents=True)
    monkeypatch.setenv("PREFIX", str(termux_prefix))
    assert platform_support.is_android() is True

    monkeypatch.setenv("TERMUX_VERSION", "0.119.0")
    assert platform_support.is_android() is True
    # Storage access not granted yet: Termux's own Download folder.
    assert platform_support.default_download_root() == tmp_path / "Download"

    shared = tmp_path / "storage" / "downloads"
    shared.mkdir(parents=True)
    assert platform_support.default_download_root() == shared


def test_default_download_root_uses_app_value(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_DEFAULT_DOWNLOAD_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert platform_support.default_download_root() == tmp_path / "Download"

    download = tmp_path / "shared" / "Download"
    download.mkdir(parents=True)
    monkeypatch.setenv("DOWFLOW_DEFAULT_DOWNLOAD_ROOT", str(download))
    assert platform_support.default_download_root() == download

    other = tmp_path / "other"
    platform_support.set_default_download_root(other)
    assert platform_support.default_download_root() == other


def test_requirements_only_hold_android_packages() -> None:
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    packages = [
        line.strip().split(">=")[0].split("==")[0].split("<")[0].strip().lower()
        for line in requirements.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert set(packages) == {"flask", "yt-dlp", "requests", "waitress"}
    for banned in ("pywebview", "playwright", "electron", "fastapi", "uvicorn"):
        assert banned not in packages
    for removed in (
        "requirements-android.txt",
        "requirements-build.txt",
        "requirements-performance.txt",
    ):
        assert not (ROOT / removed).exists()


def test_data_dir_environment_moves_runtime_files(tmp_path) -> None:
    env = os.environ.copy()
    env["DOWFLOW_DATA_DIR"] = str(tmp_path / "data")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import config, database, logger\n"
            "print(config.DATA_DIR)\n"
            "print(database.DB_PATH)\n"
            "print(logger.LOG_DIR)\n",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    lines = result.stdout.strip().splitlines()
    assert lines[0] == str(tmp_path / "data")
    assert lines[1] == str(tmp_path / "data" / "dowflow.db")
    assert lines[2] == str(tmp_path / "data" / "logs")
    assert (tmp_path / "data" / "dowflow.db").is_file()
    assert (tmp_path / "data" / "logs").is_dir()


def test_embedded_start_serves_status_and_uses_bundled_tools(tmp_path) -> None:
    port = _free_port()
    data_dir = tmp_path / "data"
    download_dir = tmp_path / "Download"
    download_dir.mkdir()
    ffmpeg = tmp_path / "libffmpeg.so"
    ffprobe = tmp_path / "libffprobe.so"
    quickjs = tmp_path / "libquickjs.so"
    for tool in (ffmpeg, ffprobe, quickjs):
        tool.write_bytes(b"")
    script = (
        "import json, time, urllib.request\n"
        "import android_entry\n"
        f"print(android_entry.start({port}, {str(data_dir)!r}, {str(download_dir)!r}, "
        f"{str(ffmpeg)!r}, {str(ffprobe)!r}, {str(quickjs)!r}))\n"
        "status = None\n"
        "for _ in range(80):\n"
        "    try:\n"
        f"        status = json.load(urllib.request.urlopen('http://127.0.0.1:{port}/api/status', timeout=2))\n"
        "        break\n"
        "    except Exception:\n"
        "        time.sleep(0.25)\n"
        "print(json.dumps(status))\n"
    )
    env = os.environ.copy()
    for key in (
        "DOWFLOW_DATA_DIR",
        "DOWFLOW_DEFAULT_DOWNLOAD_ROOT",
        "DOWFLOW_FFMPEG",
        "DOWFLOW_FFPROBE",
        "DOWFLOW_QUICKJS",
        "DOWFLOW_ANDROID",
    ):
        env.pop(key, None)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert "ok" in lines
    payload = json.loads(lines[-1])
    assert payload["ready"] is True
    assert payload["platform"] == "android"
    assert payload["ffmpeg"] is True
    assert (data_dir / "dowflow.db").is_file()
    assert (data_dir / "logs").is_dir()


def test_utils_use_bundled_ffmpeg_and_quickjs(tmp_path, monkeypatch) -> None:
    import utils

    ffmpeg = tmp_path / "libffmpeg.so"
    ffprobe = tmp_path / "libffprobe.so"
    quickjs = tmp_path / "libquickjs.so"
    for tool in (ffmpeg, ffprobe, quickjs):
        tool.write_bytes(b"")
    monkeypatch.setenv("DOWFLOW_FFMPEG", str(ffmpeg))
    monkeypatch.setenv("DOWFLOW_FFPROBE", str(ffprobe))
    monkeypatch.setenv("DOWFLOW_QUICKJS", str(quickjs))
    utils.clear_ffmpeg_cache()
    try:
        assert utils.has_ffmpeg() is True
        assert utils._resolve_ffmpeg_dir() == str(ffmpeg)
        options = utils.yt_dlp_runtime_options()
        assert options["js_runtimes"]["quickjs"] == {"path": str(quickjs)}
    finally:
        utils.clear_ffmpeg_cache()


def test_termux_style_tools_are_detected(monkeypatch) -> None:
    import utils

    tools = {
        "ffmpeg": "/data/data/com.termux/files/usr/bin/ffmpeg",
        "ffprobe": "/data/data/com.termux/files/usr/bin/ffprobe",
        "qjs": "/data/data/com.termux/files/usr/bin/qjs",
    }
    for name in ("DOWFLOW_FFMPEG", "DOWFLOW_FFPROBE", "DOWFLOW_QUICKJS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(utils.shutil, "which", lambda name: tools.get(name))
    utils.clear_ffmpeg_cache()
    try:
        assert utils.has_ffmpeg() is True
        options = utils.yt_dlp_runtime_options()
        assert options["js_runtimes"] == {"quickjs": {"path": tools["qjs"]}}
    finally:
        utils.clear_ffmpeg_cache()


def test_download_folder_status_has_no_picker() -> None:
    import app as app_module

    payload = app_module.app.test_client().get("/api/download-folder").get_json()
    assert payload["picker"] is False
    assert payload["required"] is False
    assert payload["path"]


def test_download_folder_path_route_saves_a_typed_folder(tmp_path) -> None:
    import app as app_module

    root = tmp_path / "Download"
    root.mkdir()
    media = root / "dowflow-download"
    client = app_module.app.test_client()
    with patch.object(app_module, "set_download_path", return_value=media) as save_path:
        response = client.post("/api/download-folder", json={"path": str(root)})

    assert response.status_code == 200
    assert response.get_json() == {
        "success": True,
        "path": str(media),
        "root": str(root),
    }
    save_path.assert_called_once()

    assert client.post("/api/download-folder", json={"path": ""}).status_code == 400
    missing = client.post("/api/download-folder", json={"path": str(tmp_path / "missing")})
    assert missing.status_code == 400
    assert "does not exist" in missing.get_json()["error"]


def test_status_and_pages_work() -> None:
    import app as app_module

    client = app_module.app.test_client()
    status = client.get("/api/status")
    assert status.status_code == 200
    payload = status.get_json()
    assert payload["ready"] is True
    assert payload["service"] == "DowFlow"
    assert payload["platform"] in ("android", "linux")
    assert "ffmpeg" in payload

    menu = client.get("/")
    assert menu.status_code == 200
    assert b'data-menu-id="video"' in menu.data
    assert b'data-menu-id="anime"' in menu.data
    assert b'data-menu-id="music"' not in menu.data
    assert b'data-menu-id="film"' not in menu.data
    assert b'name="theme-color"' in menu.data

    assert client.get("/video").status_code == 200
    assert client.get("/stats").status_code == 200
    assert client.get("/settings").status_code == 200
    assert client.get("/anime").status_code == 200


def test_removed_desktop_routes_are_gone() -> None:
    import app as app_module

    client = app_module.app.test_client()
    assert client.get("/film").status_code == 404
    assert client.post("/api/music/open").status_code == 404
    assert client.post("/api/download-folder/select", json={"path": "/tmp"}).status_code == 404
    assert client.get("/api/update/check").status_code == 404


def test_settings_offer_a_path_field() -> None:
    import app as app_module

    settings = app_module.app.test_client().get("/settings")
    assert settings.status_code == 200
    assert b"downloadPathInput" in settings.data
    assert b"saveDownloadPath" in settings.data
    assert b"pickDownloadFolder" not in settings.data
    assert b"Termux" not in settings.data


def test_no_windows_or_desktop_files_remain() -> None:
    for name in (
        "desktop",
        "stremio",
        "scripts",
        "tools",
        "services",
        "film_service.py",
        "film_tooling.py",
        "music.py",
        "browser_extractor.py",
        "folder_picker.py",
        "updater.py",
        "bootstrap.py",
        "launcher.py",
        "start_android.sh",
        "build.bat",
        "start.bat",
        "build_export.py",
        "templates/film.html",
        "static/update.js",
    ):
        assert not (ROOT / name).exists(), f"{name} belongs to the Windows edition"


def test_mobile_styles_and_android_sources_exist() -> None:
    css = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
    assert "Phone layout" in css
    assert "@media (max-width: 720px)" in css
    for template in ("menu.html", "download.html", "settings.html", "stats.html"):
        text = (ROOT / "templates" / template).read_text(encoding="utf-8")
        assert "viewport-fit=cover" in text

    android = ROOT / "android"
    assert (android / "settings.gradle").is_file()
    assert (android / "build.gradle").is_file()
    assert (android / "app" / "build.gradle").is_file()
    manifest = (android / "app" / "src" / "main" / "AndroidManifest.xml").read_text(
        encoding="utf-8"
    )
    assert "com.chaquo.python.android.PyApplication" in manifest
    assert "MANAGE_EXTERNAL_STORAGE" in manifest
    assert "extractNativeLibs=\"true\"" in manifest

    offline_path = android / "app" / "src" / "main" / "assets" / "offline.html"
    offline = offline_path.read_text(encoding="utf-8")
    assert "Termux" not in offline
    assert "setOfflineMessage" in offline

    activity = (
        android / "app" / "src" / "main" / "java" / "com" / "dowflow" / "android"
        / "MainActivity.java"
    ).read_text(encoding="utf-8")
    assert "http://127.0.0.1:8765/" in activity
    assert "api/status" in activity
    assert "android_entry" in activity
    assert "libffmpeg.so" in activity
    assert "libffprobe.so" in activity
    assert "libquickjs.so" in activity
    assert "5001" not in activity
    assert "Termux" not in activity


def test_readme_documents_termux_commands() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for command in (
        "pkg install -y python python-pip ffmpeg nodejs git",
        "termux-setup-storage",
        "git clone -b android https://github.com/diego1505-Art/DowFlow.git",
        "python -m pip install -r requirements.txt",
        "python app.py",
        "http://127.0.0.1:8765",
    ):
        assert command in readme


def test_apk_is_ready_in_dist() -> None:
    apk = ROOT / "dist" / "DowFlow-Android.apk"
    assert apk.is_file(), "Run android/build_apk.sh to create dist/DowFlow-Android.apk"
    with zipfile.ZipFile(apk) as archive:
        names = set(archive.namelist())
    assert "AndroidManifest.xml" in names
    assert "classes.dex" in names
    assert "resources.arsc" in names
    assert "assets/offline.html" in names
    for library in ("libffmpeg.so", "libffprobe.so", "libquickjs.so"):
        assert f"lib/arm64-v8a/{library}" in names
    assert any(name.startswith("lib/arm64-v8a/libpython") for name in names)
    assert any("chaquopy" in name for name in names)
