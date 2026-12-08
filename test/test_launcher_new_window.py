"""Tests for the DowFlow window's new-window routing.

Stremio opens an addon's Configure page with ``window.open()``. The launcher
keeps that local page inside the DowFlow window instead of sending it to the
default browser, while external links still open outside.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher


def test_local_addon_configuration_urls_stay_in_the_window() -> None:
    assert launcher._is_local_configuration_url("http://127.0.0.1:8090/configure")
    assert launcher._is_local_configuration_url("http://localhost:8090/configure/")
    assert launcher._is_local_configuration_url("https://127.0.0.1:8090/configure?x=1")


def test_other_urls_keep_opening_outside() -> None:
    assert not launcher._is_local_configuration_url("http://127.0.0.1:8080/")
    assert not launcher._is_local_configuration_url("http://127.0.0.1:8090/dowflow")
    assert not launcher._is_local_configuration_url("https://www.imdb.com/title/tt1")
    assert not launcher._is_local_configuration_url("stremio://addon")
    assert not launcher._is_local_configuration_url("pas une url")


def test_the_music_card_opens_through_the_native_api() -> None:
    result = {"success": True}
    controls = launcher._WindowControls(lambda: result)

    assert controls.open_music() == result


def test_without_a_music_callback_the_card_reports_an_error() -> None:
    assert launcher._WindowControls().open_music()["success"] is False


def _source_launch_patches(liner: Path):
    executable = liner / "music.exe"
    executable.write_bytes(b"")
    return (
        patch.object(launcher, "liner_directory", return_value=liner),
        patch.object(launcher, "liner_executable", return_value=executable),
        patch.object(
            launcher,
            "liner_launcher_spec",
            return_value=([str(executable), "liner://home"], liner),
        ),
    )


def test_launch_music_opens_a_stale_source_build_without_packaging_it(
    tmp_path: Path,
) -> None:
    liner = tmp_path / "desktop" / "liner"
    liner.mkdir(parents=True)
    (liner / "package.json").write_text("{}", encoding="utf-8")
    process = Mock()
    process.wait.side_effect = subprocess.TimeoutExpired("music.exe", 0.75)
    directory, executable, command = _source_launch_patches(liner)

    with (
        directory,
        executable,
        command,
        patch.object(launcher, "liner_build_is_current", return_value=False),
        patch("build_export.build_liner_app") as build,
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        assert launcher.launch_music(tmp_path) == 0

    # Electron Builder takes minutes: a click must open the current sources.
    build.assert_not_called()
    popen.assert_called_once()


def test_launch_music_reuses_a_current_source_build(tmp_path: Path) -> None:
    liner = tmp_path / "desktop" / "liner"
    liner.mkdir(parents=True)
    (liner / "package.json").write_text("{}", encoding="utf-8")
    process = Mock()
    process.wait.side_effect = subprocess.TimeoutExpired("music.exe", 0.75)
    directory, executable, command = _source_launch_patches(liner)

    with (
        directory,
        executable,
        command,
        patch.object(launcher, "liner_build_is_current", return_value=True),
        patch("build_export.build_liner_app") as build,
        patch.object(launcher.subprocess, "Popen", return_value=process),
    ):
        assert launcher.launch_music(tmp_path) == 0

    build.assert_not_called()


def test_launch_music_uses_the_installed_edition_when_frozen(tmp_path: Path) -> None:
    process = Mock()
    process.wait.side_effect = subprocess.TimeoutExpired("music.exe", 0.75)
    with (
        patch.object(launcher.sys, "frozen", True, create=True),
        patch.object(
            launcher,
            "liner_launcher_spec",
            return_value=(["dowflow-music.exe", "liner://home"], tmp_path),
        ) as spec,
        patch.object(launcher.subprocess, "Popen", return_value=process) as popen,
    ):
        assert launcher.launch_music(tmp_path) == 0

    assert popen.call_args.args[0] == ["dowflow-music.exe", "liner://home"]
    assert spec.call_args.kwargs["attach_to_menu"] is False


def test_launch_music_from_the_menu_asks_to_attach(tmp_path: Path) -> None:
    process = Mock()
    process.wait.side_effect = subprocess.TimeoutExpired("music.exe", 0.75)
    with (
        patch.object(launcher.sys, "frozen", True, create=True),
        patch.object(
            launcher,
            "liner_launcher_spec",
            return_value=(
                ["dowflow-music.exe", "liner://home", "--attach-dowflow-menu"],
                tmp_path,
            ),
        ) as spec,
        patch.object(launcher.subprocess, "Popen", return_value=process),
    ):
        assert launcher.launch_music(tmp_path, attach_to_menu=True) == 0

    assert spec.call_args.kwargs["attach_to_menu"] is True


def test_launch_music_reports_an_immediate_crash(tmp_path: Path) -> None:
    process = Mock()
    process.wait.return_value = 1
    with (
        patch.object(launcher.sys, "frozen", True, create=True),
        patch.object(
            launcher,
            "liner_launcher_spec",
            return_value=(["dowflow-music.exe"], tmp_path),
        ),
        patch.object(launcher.subprocess, "Popen", return_value=process),
    ):
        assert launcher.launch_music(tmp_path) == 1


def test_the_native_music_card_opens_liner_without_closing_the_menu(
    tmp_path: Path,
) -> None:
    with patch.object(launcher, "launch_music", return_value=0) as launch:
        assert launcher._open_music_from_menu(tmp_path) == {"success": True}

    launch.assert_called_once_with(tmp_path, attach_to_menu=True)


def test_the_native_music_card_reports_a_launch_failure_without_closing(
    tmp_path: Path,
) -> None:
    with patch.object(launcher, "launch_music", return_value=1):
        result = launcher._open_music_from_menu(tmp_path)

    assert result["success"] is False
    assert "could not be started" in result["error"]
