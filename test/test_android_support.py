"""Android/Termux support: platform detection, folder path API, mobile shell."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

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


def test_default_download_root_follows_the_platform(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DOWFLOW_ANDROID", "1")
    # No termux-setup-storage yet: keep downloads inside Termux's home.
    assert platform_support.default_download_root() == tmp_path / "Download"
    (tmp_path / "storage" / "downloads").mkdir(parents=True)
    assert platform_support.default_download_root() == tmp_path / "storage" / "downloads"

    monkeypatch.delenv("DOWFLOW_ANDROID")
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    assert platform_support.default_download_root() == tmp_path / "Downloads"


def test_requirements_keep_desktop_window_packages_off_android() -> None:
    desktop = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    android = (ROOT / "requirements-android.txt").read_text(encoding="utf-8")

    assert 'pywebview>=5.0,<7; sys_platform == "win32" or sys_platform == "darwin"' in desktop
    for package in ("Flask", "yt-dlp", "fastapi", "a2wsgi", "uvicorn", "httpx", "websockets"):
        assert package in android
    packages = [
        line.strip().split(">=")[0].lower()
        for line in android.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "pywebview" not in packages
    assert "playwright" not in packages


def test_folder_picker_is_unavailable_without_tk(monkeypatch) -> None:
    import folder_picker

    monkeypatch.setenv("DOWFLOW_ANDROID", "1")
    assert folder_picker.picker_available() is False

    monkeypatch.delenv("DOWFLOW_ANDROID")
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    monkeypatch.setitem(sys.modules, "tkinter", None)
    assert folder_picker.picker_available() is False
    with pytest.raises(RuntimeError, match="no native folder picker"):
        folder_picker.select_download_folder("/tmp")


def test_download_folder_status_reports_picker_support() -> None:
    import app as app_module

    client = app_module.app.test_client()
    with patch.object(app_module, "picker_available", return_value=False):
        payload = client.get("/api/download-folder").get_json()
    assert payload["picker"] is False

    with patch.object(app_module, "picker_available", return_value=True):
        payload = client.get("/api/download-folder").get_json()
    assert payload["picker"] is True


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


def test_android_menu_hides_the_desktop_music_card() -> None:
    import app as app_module

    client = app_module.app.test_client()
    with patch.object(app_module, "is_android", return_value=True):
        android_menu = client.get("/")
    with patch.object(app_module, "is_android", return_value=False):
        desktop_menu = client.get("/")

    assert android_menu.status_code == 200
    assert b'data-menu-id="music"' not in android_menu.data
    assert b'name="theme-color"' in android_menu.data
    assert b'data-menu-id="music"' in desktop_menu.data


def test_android_music_open_returns_a_clear_error() -> None:
    import app as app_module

    client = app_module.app.test_client()
    with patch.object(app_module, "is_android", return_value=True):
        response = client.post("/api/music/open")

    assert response.status_code == 409
    assert "not available on Android" in response.get_json()["error"]


def test_android_film_stack_is_not_started() -> None:
    import film_service

    with patch.object(platform_support, "is_android", return_value=True):
        errors = film_service.ensure_stack()
    assert errors and "Windows only" in errors[0]


def test_settings_offer_a_path_field_for_devices_without_picker() -> None:
    import app as app_module

    settings = app_module.app.test_client().get("/settings")
    assert settings.status_code == 200
    assert b"downloadPathEditor" in settings.data
    assert b"downloadPathInput" in settings.data
    assert b"saveDownloadPath" in settings.data


def test_launcher_uses_android_requirements_and_headless_mode(tmp_path, monkeypatch) -> None:
    import launcher

    (tmp_path / "requirements.txt").write_text("Flask\n", encoding="utf-8")
    (tmp_path / "requirements-android.txt").write_text("Flask\n", encoding="utf-8")

    monkeypatch.setattr(launcher, "is_android", lambda: True)
    assert launcher._requirements_file(tmp_path).name == "requirements-android.txt"
    monkeypatch.setattr(launcher, "is_android", lambda: False)
    assert launcher._requirements_file(tmp_path).name == "requirements.txt"

    monkeypatch.setattr(sys, "argv", ["launcher.py", "--android"])
    assert launcher._headless_requested() is True
    monkeypatch.setattr(sys, "argv", ["launcher.py"])
    monkeypatch.setattr(launcher, "is_android", lambda: False)
    assert launcher._headless_requested() is False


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


def test_apk_is_ready_in_dist() -> None:
    apk = ROOT / "dist" / "DowFlow-Android.apk"
    assert apk.is_file(), "Run android/build_apk.sh to create dist/DowFlow-Android.apk"
    with zipfile.ZipFile(apk) as archive:
        names = set(archive.namelist())
    assert "AndroidManifest.xml" in names
    assert "classes.dex" in names
    assert "assets/offline.html" in names
    assert "resources.arsc" in names
