"""Console progress bars and spinners for long setup steps."""

from __future__ import annotations

import io
import re
import time

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import console_progress

_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


class FakeTerminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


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


def test_format_bar_color_uses_ansi_but_keeps_visible_text() -> None:
    colored = console_progress.format_bar(0.5, color=True)
    assert "\033[" in colored
    assert colored.endswith(console_progress.RESET)
    assert plain(colored) == console_progress.format_bar(0.5)
    # The fill colour changes as the bar fills and turns green at 100%.
    assert console_progress.CYAN in console_progress.format_bar(0.1, color=True)
    assert console_progress.YELLOW in console_progress.format_bar(0.7, color=True)
    assert console_progress.GREEN in console_progress.format_bar(1.0, color=True)


def test_format_download_shows_percent_sizes_speed_and_eta() -> None:
    line = console_progress.format_download("Downloading Git", 50 * 1024 * 1024, 100 * 1024 * 1024, 10.0)

    assert "Downloading Git" in line
    assert " 50%" in line
    assert "50.0 MB / 100.0 MB" in line
    assert "5.0 MB/s" in line
    assert "ETA 10s" in line
    assert "#" * 12 + "-" * 12 in line


def test_format_download_without_total_uses_a_spinner() -> None:
    line = console_progress.format_download("Downloading FFmpeg", 1024 * 1024, None, 1.0, spinner="/")

    assert line.startswith("  / Downloading FFmpeg")
    assert "1.0 MB downloaded" in line
    assert "1.0 MB/s" in line
    assert "ETA" not in line


def test_format_download_color_wraps_parts_with_ansi() -> None:
    line = console_progress.format_download(
        "Downloading Git",
        50 * 1024 * 1024,
        100 * 1024 * 1024,
        10.0,
        color=True,
    )
    assert console_progress.CYAN in line
    assert console_progress.MAGENTA in line
    assert console_progress.BLUE in line
    assert plain(line) == console_progress.format_download("Downloading Git", 50 * 1024 * 1024, 100 * 1024 * 1024, 10.0)


def test_format_spinner_includes_elapsed_time() -> None:
    assert console_progress.format_spinner("Installing", 5.0, 0) == "  | Installing (5s)"
    assert console_progress.format_spinner("Installing", 65.0, 1) == "  / Installing (1m05s)"


def test_format_spinner_color_cycles_between_frames() -> None:
    lines = [
        console_progress.format_spinner("Installing", 5.0, frame, color=True)
        for frame in range(len(console_progress.SPINNER_FRAMES))
    ]
    assert all("\033[" in line for line in lines)
    assert all(
        plain(line) == console_progress.format_spinner("Installing", 5.0, frame) for frame, line in enumerate(lines)
    )
    # Frames alternate between several bright colours.
    colors = {
        match.group(0)
        for line in lines
        for match in _ANSI_RE.finditer(line)
        if match.group(0) in console_progress.SPINNER_COLORS
    }
    assert len(colors) == len(console_progress.SPINNER_COLORS)


def test_download_progress_renders_and_finishes_on_terminal() -> None:
    terminal = FakeTerminal()
    now = [0.0]

    def clock() -> float:
        return now[0]

    progress = console_progress.DownloadProgress("Downloading Git", 1000, stream=terminal, clock=clock, color=False)
    now[0] = 1.0
    progress.update(500)
    assert "\r  Downloading Git" in terminal.getvalue()
    assert " 50%" in terminal.getvalue()

    now[0] = 2.0
    progress.finish(1000)
    assert "100%" in terminal.getvalue()
    assert terminal.getvalue().endswith("\n")


def test_download_progress_color_pads_by_visible_length() -> None:
    terminal = FakeTerminal()
    now = [0.0]

    def clock() -> float:
        return now[0]

    progress = console_progress.DownloadProgress("Downloading Git", 1000, stream=terminal, clock=clock, color=True)
    now[0] = 1.0
    progress.update(500)
    value = terminal.getvalue()
    assert "\033[" in value
    visible = plain(value.rsplit("\r", 1)[-1])
    assert visible.startswith("  Downloading Git")
    assert len(visible) == len(visible.rstrip(" "))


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

    progress = console_progress.DownloadProgress("Downloading FFmpeg", stream=terminal, clock=clock, color=False)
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
        "Downloading Node.js", 1000, stream=terminal, clock=lambda: 1.0, color=False
    )
    progress.update(500)
    progress.clear()

    assert terminal.getvalue().endswith("\r")


def test_spinner_animates_then_clears_the_line() -> None:
    terminal = FakeTerminal()
    spinner = console_progress.Spinner("Installing pnpm", stream=terminal, interval=0.01, color=False).start()
    time.sleep(0.06)
    spinner.stop()

    value = terminal.getvalue()
    assert "Installing pnpm" in value
    assert value.endswith("\r")
    assert value.count("\r") >= 2


def test_spinner_color_output_and_erasing_use_visible_width() -> None:
    terminal = FakeTerminal()
    spinner = console_progress.Spinner("Installing pnpm", stream=terminal, interval=0.01, color=True).start()
    time.sleep(0.06)
    spinner.stop()

    value = terminal.getvalue()
    assert "\033[" in value
    assert "Installing pnpm" in plain(value)
    assert value.endswith("\r")


def test_color_disabled_by_no_color_environment(monkeypatch) -> None:
    terminal = FakeTerminal()
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("DOWFLOW_NO_COLOR", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    assert console_progress.supports_color(terminal) is False
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("DOWFLOW_NO_COLOR", "1")
    assert console_progress.supports_color(terminal) is False


def test_color_disabled_when_not_a_terminal(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("DOWFLOW_NO_COLOR", raising=False)
    assert console_progress.supports_color(io.StringIO()) is False


def test_quick_edit_flag_is_cleared_and_other_mode_bits_are_kept() -> None:
    mode = 0x0001 | 0x0004 | console_progress.ENABLE_QUICK_EDIT_MODE
    cleaned = console_progress._mode_without_quick_edit(mode)

    assert not cleaned & console_progress.ENABLE_QUICK_EDIT_MODE
    assert cleaned & console_progress.ENABLE_EXTENDED_FLAGS
    assert cleaned & 0x0001
    assert cleaned & 0x0004
    assert console_progress._mode_without_quick_edit(cleaned) == cleaned
    assert console_progress.disable_quick_edit() is None


def test_spinner_is_silent_when_redirected() -> None:
    stream = io.StringIO()
    with console_progress.spinning("Installing", stream=stream):
        pass
    assert stream.getvalue() == ""
