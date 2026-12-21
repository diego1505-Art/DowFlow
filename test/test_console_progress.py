"""Console progress bars and spinners for long setup steps."""

from __future__ import annotations

import io
import time

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import console_progress


class FakeTerminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_format_size_units() -> None:
    assert console_progress.format_size(512) == "512 B"
    assert console_progress.format_size(1536) == "1.5 KB"
    assert console_progress.format_size(50 * 1024 * 1024) == "50.0 MB"
    assert console_progress.format_size(2 * 1024**3) == "2.0 GB"


def test_format_bar_clamps_and_fills() -> None:
    assert console_progress.format_bar(0) == "[" + "-" * 24 + "]"
    assert console_progress.format_bar(1) == "[" + "#" * 24 + "]"
    half = console_progress.format_bar(0.5)
    assert half == "[" + "#" * 12 + "-" * 12 + "]"
    assert console_progress.format_bar(-1) == console_progress.format_bar(0)
    assert console_progress.format_bar(2) == console_progress.format_bar(1)


def test_format_download_shows_percent_sizes_speed_and_eta() -> None:
    line = console_progress.format_download(
        "Downloading Git", 50 * 1024 * 1024, 100 * 1024 * 1024, 10.0
    )

    assert "Downloading Git" in line
    assert " 50%" in line
    assert "50.0 MB / 100.0 MB" in line
    assert "5.0 MB/s" in line
    assert "ETA 10s" in line
    assert "#" * 12 + "-" * 12 in line


def test_format_download_without_total_uses_a_spinner() -> None:
    line = console_progress.format_download(
        "Downloading FFmpeg", 1024 * 1024, None, 1.0, spinner="/"
    )

    assert line.startswith("  / Downloading FFmpeg")
    assert "1.0 MB downloaded" in line
    assert "1.0 MB/s" in line
    assert "ETA" not in line


def test_format_spinner_includes_elapsed_time() -> None:
    assert console_progress.format_spinner("Installing", 5.0, 0) == "  | Installing (5s)"
    assert console_progress.format_spinner("Installing", 65.0, 1) == "  / Installing (1m05s)"


def test_download_progress_renders_and_finishes_on_terminal() -> None:
    terminal = FakeTerminal()
    now = [0.0]

    def clock() -> float:
        return now[0]

    progress = console_progress.DownloadProgress(
        "Downloading Git", 1000, stream=terminal, clock=clock
    )
    now[0] = 1.0
    progress.update(500)
    assert "\r  Downloading Git" in terminal.getvalue()
    assert " 50%" in terminal.getvalue()

    now[0] = 2.0
    progress.finish(1000)
    assert "100%" in terminal.getvalue()
    assert terminal.getvalue().endswith("\n")


def test_download_progress_is_silent_when_redirected() -> None:
    stream = io.StringIO()
    progress = console_progress.DownloadProgress("Downloading Git", 1000, stream=stream)

    progress.update(500)
    progress.update_percent(50)
    progress.finish(1000)
    progress.clear()

    assert stream.getvalue() == ""


def test_download_progress_percent_stops_at_100() -> None:
    terminal = FakeTerminal()
    now = [0.0]

    def clock() -> float:
        return now[0]

    progress = console_progress.DownloadProgress(
        "Downloading FFmpeg", stream=terminal, clock=clock
    )
    now[0] = 1.0
    progress.update_percent(40)
    now[0] = 2.0
    progress.update_percent(100)
    progress.finish()

    value = terminal.getvalue()
    assert " 40%" in value
    assert "100%" in value
    assert value.count("\n") == 1


def test_download_progress_clear_erases_the_line() -> None:
    terminal = FakeTerminal()

    progress = console_progress.DownloadProgress(
        "Downloading Node.js", 1000, stream=terminal, clock=lambda: 1.0
    )
    progress.update(500)
    progress.clear()

    assert terminal.getvalue().endswith("\r")


def test_spinner_animates_then_clears_the_line() -> None:
    terminal = FakeTerminal()
    spinner = console_progress.Spinner(
        "Installing pnpm", stream=terminal, interval=0.01
    ).start()
    time.sleep(0.06)
    spinner.stop()

    value = terminal.getvalue()
    assert "Installing pnpm" in value
    assert value.endswith("\r")
    assert value.count("\r") >= 2


def test_spinner_is_silent_when_redirected() -> None:
    stream = io.StringIO()
    with console_progress.spinning("Installing", stream=stream):
        pass
    assert stream.getvalue() == ""
