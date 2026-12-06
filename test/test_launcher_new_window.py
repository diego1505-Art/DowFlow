"""Tests for the DowFlow window's new-window routing.

Stremio opens an addon's Configure page with ``window.open()``. The launcher
keeps that local page inside the DowFlow window instead of sending it to the
default browser, while external links still open outside.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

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


def test_the_music_card_hands_over_through_the_native_api() -> None:
    result = {"success": True}
    controls = launcher._WindowControls(lambda: result)

    assert controls.open_music() == result


def test_without_a_handover_the_music_card_reports_an_error() -> None:
    assert launcher._WindowControls().open_music()["success"] is False


def test_the_handover_helper_waits_for_the_server_before_opening_liner() -> None:
    with (
        patch.object(
            launcher, "_port_is_open", side_effect=[True, True, False, False]
        ),
        patch.object(launcher.time, "sleep") as sleep,
        patch.object(launcher, "open_music", return_value=0) as open_music,
    ):
        assert launcher.open_music_after_server_exit(Path("."), 8765) == 0

    assert sleep.call_count == 2
    open_music.assert_called_once()


def test_the_frozen_handover_opens_the_installed_liner() -> None:
    with (
        patch.object(launcher, "_port_is_open", side_effect=[True, False, False]),
        patch.object(launcher.time, "sleep"),
        patch.object(launcher.sys, "frozen", True, create=True),
        patch.object(
            launcher,
            "liner_launcher_spec",
            return_value=(["dowflow-music.exe"], Path(".")),
        ),
        patch.object(launcher.subprocess, "Popen") as popen,
    ):
        assert launcher.open_music_after_server_exit(Path("."), 8765) == 0

    popen.assert_called_once()


def test_handover_errors_are_kept_in_a_stable_log(tmp_path: Path) -> None:
    previous = launcher._update_log_path
    try:
        launcher._start_music_handover_log(tmp_path)
        launcher._log("[ERROR] test handover failure")

        log = tmp_path / "logs" / "music-handover.log"
        assert launcher._update_log_path == log
        assert "test handover failure" in log.read_text(encoding="utf-8")
    finally:
        launcher._update_log_path = previous


def test_the_native_handover_starts_the_helper_and_closes_the_menu() -> None:
    class Window:
        def destroy(self) -> None:
            pass

    window = Window()
    with (
        patch.object(launcher.subprocess, "Popen") as popen,
        patch.object(launcher._WindowControls, "_window", return_value=window),
        patch.object(launcher.threading, "Timer") as timer,
    ):
        result = launcher._handover_to_music(8765)

    assert result == {"success": True}
    popen.assert_called_once()
    command = popen.call_args.args[0]
    assert command[-2:] == ["--open-music-after-exit", "8765"]
    assert timer.call_args.args[1] == window.destroy
