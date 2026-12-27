"""Android-only edition: platform helpers, folder path API and APK assets."""
from __future__ import annotations

import zipfile
from pathlib import Path
from unittest.mock import patch

import platform_support

ROOT = Path(__file__).resolve().parent.parent


def test_android_detection_uses_env_flags(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_ANDROID", raising=False)
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    assert platform_support.is_android() is False

    monkeypatch.setenv("DOWFLOW_ANDROID", "1")
    assert platform_support.is_android() is True

    monkeypatch.delenv("DOWFLOW_ANDROID")
    monkeypatch.setenv("TERMUX_VERSION", "0.118.1")
    assert platform_support.is_android() is True

    monkeypatch.delenv("TERMUX_VERSION")
    prefix = tmp_path / "com.termux" / "files" / "usr"
    prefix.mkdir(parents=True)
    monkeypatch.setenv("PREFIX", str(prefix))
    assert platform_support.is_android() is True


def test_android_download_root_prefers_shared_download_folder(tmp_path) -> None:
    downloads = tmp_path / "storage" / "downloads"
    downloads.mkdir(parents=True)
    assert platform_support.android_download_root(tmp_path) == downloads

    shared_download = tmp_path / "storage" / "shared" / "Download"
    downloads.rmdir()
    shared_download.mkdir(parents=True)
    assert platform_support.android_download_root(tmp_path) == shared_download


def test_default_download_root_uses_android_storage(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DOWFLOW_ANDROID", "1")
    # No termux-setup-storage yet: keep downloads inside Termux's home.
    assert platform_support.default_download_root() == tmp_path / "Download"
    (tmp_path / "storage" / "downloads").mkdir(parents=True)
    assert platform_support.default_download_root() == tmp_path / "storage" / "downloads"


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
    assert b"name=\"theme-color\"" in menu.data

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


def test_launcher_installs_android_requirements_once(tmp_path, monkeypatch) -> None:
    import launcher

    (tmp_path / "requirements.txt").write_text("Flask\n", encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr(launcher.sys, "executable", "/usr/bin/python3")

    def fake_run(command, **kwargs):
        calls.append(list(command))
        del kwargs

        class Completed:
            returncode = 0

        return Completed()

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    flag = tmp_path / ".venv" / "deps_ok.flag"
    flag.parent.mkdir(parents=True)

    assert launcher._ensure_dependencies(tmp_path) is True
    assert len(calls) == 1
    assert calls[0][-2:] == ["-r", "requirements.txt"]
    assert flag.is_file()

    # Same requirements file: nothing is installed again.
    assert launcher._ensure_dependencies(tmp_path) is True
    assert len(calls) == 1

    (tmp_path / "requirements.txt").write_text("Flask\nwaitress\n", encoding="utf-8")
    assert launcher._ensure_dependencies(tmp_path) is True
    assert len(calls) == 2

    assert launcher._venv_python(tmp_path) is None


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
        "build.bat",
        "start.bat",
        "build_export.py",
        "templates/film.html",
        "static/update.js",
    ):
        assert not (ROOT / name).exists(), f"{name} belongs to the Windows edition"


def test_mobile_styles_and_android_assets_exist() -> None:
    css = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
    assert "Phone layout" in css
    assert "@media (max-width: 720px)" in css
    for template in ("menu.html", "download.html", "settings.html", "stats.html"):
        text = (ROOT / "templates" / template).read_text(encoding="utf-8")
        assert "viewport-fit=cover" in text

    assert (ROOT / "start_android.sh").is_file()
    assert (ROOT / "android" / "AndroidManifest.xml").is_file()
    assert (ROOT / "android" / "assets" / "offline.html").is_file()

    activity = (ROOT / "android" / "src" / "com" / "dowflow" / "android" / "MainActivity.java").read_text(
        encoding="utf-8"
    )
    assert "http://127.0.0.1:8765/" in activity
    assert "api/status" in activity
    assert "5001" not in activity
    assert "api/server/health" not in activity


def test_apk_is_ready_in_dist() -> None:
    apk = ROOT / "dist" / "DowFlow-Android.apk"
    assert apk.is_file(), "Run android/build_apk.sh to create dist/DowFlow-Android.apk"
    with zipfile.ZipFile(apk) as archive:
        names = set(archive.namelist())
    assert "AndroidManifest.xml" in names
    assert "classes.dex" in names
    assert "assets/offline.html" in names
    assert "resources.arsc" in names
