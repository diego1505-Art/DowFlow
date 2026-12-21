"""Console progress bars and spinners for the long setup steps.

``launcher.py`` runs in one Windows console.  Git, Node.js, FFmpeg and the
first-launch Python/Chromium setup used to print nothing for minutes, so the
terminal looked frozen.  These helpers draw an animated single line with a
carriage return.  When the console accepts ANSI colours (Windows Terminal,
recent cmd.exe once virtual-terminal mode is enabled, PowerShell, Unix
terminals) the line is coloured; otherwise it falls back to plain ASCII.
Output stays silent when stdout is redirected (logs, tests).
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from contextlib import contextmanager

BAR_WIDTH = 24
SPINNER_FRAMES = ("|", "/", "-", "\\")
REFRESH_SECONDS = 0.1
SPINNER_INTERVAL_SECONDS = 0.1

RESET = "\033[0m"
BOLD = "\033[1m"
WHITE = "\033[1;97m"
CYAN = "\033[1;96m"
GREEN = "\033[1;92m"
YELLOW = "\033[1;93m"
MAGENTA = "\033[1;95m"
BLUE = "\033[1;94m"
GREY = "\033[90m"
SPINNER_COLORS = (CYAN, GREEN, YELLOW, MAGENTA)
_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def _is_interactive(stream) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


_quick_edit_disabled = False
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080


def _mode_without_quick_edit(mode: int) -> int:
    """Console input mode with QuickEdit off and extended flags on."""
    return (mode & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS


def disable_quick_edit() -> None:
    """Turn off Windows QuickEdit so a click cannot pause console output.

    With QuickEdit, a click in the console window selects text and freezes
    every write until Enter or Escape is pressed: the progress spinner stops
    moving and the launcher looks dead.  The flag lives in the input buffer
    mode, shared by the whole console, so it is cleared once.
    """
    global _quick_edit_disabled
    if os.name != "nt" or _quick_edit_disabled:
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetStdHandle.argtypes = [ctypes.c_uint32]
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetConsoleMode.restype = ctypes.c_int
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetConsoleMode.restype = ctypes.c_int
        handle = kernel32.GetStdHandle(0xFFFFFFF6)  # STD_INPUT_HANDLE (-10)
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        if not kernel32.SetConsoleMode(handle, _mode_without_quick_edit(mode.value)):
            return
        _quick_edit_disabled = True
    except Exception:
        return


def _enable_windows_ansi(stream) -> bool:
    """Turn on virtual-terminal processing so ANSI colours draw correctly."""
    try:
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(stream.fileno())
        kernel32 = ctypes.windll.kernel32
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & 0x0004:  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def supports_color(stream) -> bool:
    """True when ANSI colours can be shown on that stream."""
    if os.environ.get("NO_COLOR") or os.environ.get("DOWFLOW_NO_COLOR"):
        return False
    if not _is_interactive(stream):
        return False
    if os.name == "nt":
        disable_quick_edit()
        return _enable_windows_ansi(stream)
    return os.environ.get("TERM", "").strip().lower() != "dumb"


def _paint(text: str, code: str, enabled: bool) -> str:
    if not enabled or not text:
        return text
    return f"{code}{text}{RESET}"


def _visible_length(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def format_size(value: float) -> str:
    amount = max(0.0, float(value))
    units = ("B", "KB", "MB", "GB")
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{amount:.0f} {unit}"
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} GB"


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, remainder = divmod(total, 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{remainder:02d}s"
    return f"{remainder}s"


def _bar_color(ratio: float) -> str:
    if ratio >= 1.0:
        return GREEN
    if ratio >= 0.5:
        return YELLOW
    return CYAN


def format_bar(ratio: float, width: int = BAR_WIDTH, *, color: bool = False) -> str:
    clamped = max(0.0, min(1.0, ratio))
    filled = int(round(clamped * width))
    if not color:
        return "[" + "#" * filled + "-" * (width - filled) + "]"
    body = _paint("#" * filled, _bar_color(clamped), True) + _paint("-" * (width - filled), GREY, True)
    return f"{_paint('[', GREY, True)}{body}{_paint(']', GREY, True)}"


def format_download(
    label: str,
    downloaded: int,
    total: int | None,
    elapsed: float,
    *,
    spinner: str = "|",
    width: int = BAR_WIDTH,
    color: bool = False,
) -> str:
    speed = downloaded / elapsed if elapsed > 0.05 else 0.0
    speed_text = f"{format_size(speed)}/s" if speed > 0 else ""
    label_text = _paint(label, CYAN, color)
    if total and total > 0:
        ratio = min(1.0, max(0.0, downloaded / total))
        percent_text = _paint(f"{ratio * 100:3.0f}%", _bar_color(ratio), color)
        sizes_text = _paint(f"{format_size(downloaded)} / {format_size(total)}", WHITE, color)
        line = f"  {label_text}  {format_bar(ratio, width, color=color)} {percent_text}  {sizes_text}"
        if speed_text:
            line += f"  {_paint(speed_text, MAGENTA, color)}"
        if speed > 0 and downloaded < total:
            eta = format_duration((total - downloaded) / speed)
            line += f"  {_paint(f'ETA {eta}', BLUE, color)}"
        return line
    spinner_index = SPINNER_FRAMES.index(spinner) if spinner in SPINNER_FRAMES else 0
    spinner_text = _paint(spinner, SPINNER_COLORS[spinner_index % len(SPINNER_COLORS)], color)
    size_text = _paint(f"{format_size(downloaded)} downloaded", WHITE, color)
    line = f"  {spinner_text} {label_text}  {size_text}"
    if speed_text:
        line += f"  {_paint(speed_text, MAGENTA, color)}"
    return line


def format_percent(label: str, percent: float, *, width: int = BAR_WIDTH, color: bool = False) -> str:
    ratio = max(0.0, min(1.0, percent / 100.0))
    percent_text = _paint(f"{ratio * 100:3.0f}%", _bar_color(ratio), color)
    return f"  {_paint(label, CYAN, color)}  {format_bar(ratio, width, color=color)} {percent_text}"


def format_spinner(label: str, elapsed: float, frame: int, *, color: bool = False) -> str:
    position = frame % len(SPINNER_FRAMES)
    glyph = _paint(
        SPINNER_FRAMES[position],
        SPINNER_COLORS[position % len(SPINNER_COLORS)],
        color,
    )
    time_text = _paint(f"({format_duration(elapsed)})", GREY, color)
    return f"  {glyph} {_paint(label, CYAN, color)} {time_text}"


class DownloadProgress:
    """One-line download bar that stays silent on redirected output."""

    def __init__(
        self,
        label: str,
        total: int | None = None,
        *,
        stream=None,
        clock=time.monotonic,
        color: bool | None = None,
    ) -> None:
        self.label = label
        self.total = total
        self.stream = sys.stdout if stream is None else stream
        self.clock = clock
        self.interactive = _is_interactive(self.stream)
        self.color = supports_color(self.stream) if color is None else color
        self.started = self.clock()
        self._last_render = -REFRESH_SECONDS
        self._width = 0
        self._frame = 0
        self._done = False

    def _render(self, text: str, *, end: bool = False) -> None:
        visible = _visible_length(text)
        padding = " " * max(0, self._width - visible)
        try:
            self.stream.write("\r" + text + padding)
            if end:
                self.stream.write("\n")
            self.stream.flush()
        except (OSError, ValueError):
            self.interactive = False
            return
        self._width = 0 if end else visible

    def _end_line(self) -> None:
        try:
            self.stream.write("\n")
            self.stream.flush()
        except (OSError, ValueError):
            pass
        self._width = 0

    def _next_frame(self) -> str:
        frame = SPINNER_FRAMES[self._frame % len(SPINNER_FRAMES)]
        self._frame += 1
        return frame

    def update(self, downloaded: int, total: int | None = None) -> None:
        if total is not None:
            self.total = total
        if not self.interactive or self._done:
            return
        now = self.clock()
        complete = bool(self.total) and downloaded >= self.total
        if not complete and now - self._last_render < REFRESH_SECONDS:
            return
        self._last_render = now
        line = format_download(
            self.label,
            downloaded,
            self.total,
            now - self.started,
            spinner=self._next_frame(),
            color=self.color,
        )
        self._render(line)

    def update_percent(self, percent: float) -> None:
        if not self.interactive or self._done:
            return
        now = self.clock()
        complete = percent >= 100
        if not complete and now - self._last_render < REFRESH_SECONDS:
            return
        self._last_render = now
        line = format_percent(self.label, percent, color=self.color)
        if complete:
            self._render(line, end=True)
            self._done = True
        else:
            self._render(line)

    def finish(self, downloaded: int | None = None) -> None:
        if not self.interactive or self._done:
            return
        if downloaded is not None:
            self.total = self.total or downloaded
            line = format_download(
                self.label,
                downloaded,
                self.total,
                self.clock() - self.started,
                spinner=self._next_frame(),
                color=self.color,
            )
            self._render(line, end=True)
        elif self._width:
            self._end_line()
        self._done = True

    def clear(self) -> None:
        if self.interactive and self._width:
            try:
                self.stream.write("\r" + " " * self._width + "\r")
                self.stream.flush()
            except (OSError, ValueError):
                pass
            self._width = 0
        self._done = True


class Spinner:
    """Animated line for a step whose progress is unknown (pip, clone, ...)."""

    def __init__(
        self,
        label: str,
        *,
        stream=None,
        interval: float = SPINNER_INTERVAL_SECONDS,
        color: bool | None = None,
    ) -> None:
        self.label = label
        self.stream = sys.stdout if stream is None else stream
        self.interval = interval
        self.interactive = _is_interactive(self.stream)
        self.color = supports_color(self.stream) if color is None else color
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._started = 0.0
        self._frame = 0
        self._width = 0

    def start(self) -> "Spinner":
        if not self.interactive:
            return self
        disable_quick_edit()
        self._started = time.monotonic()
        with self._lock:
            self._draw(format_spinner(self.label, 0.0, 0, color=self.color))
        if not self.interactive:
            return self
        self._thread = threading.Thread(target=self._run, name="dowflow-spinner", daemon=True)
        self._thread.start()
        return self

    def _draw(self, text: str) -> None:
        visible = _visible_length(text)
        padding = " " * max(0, self._width - visible)
        try:
            self.stream.write("\r" + text + padding)
            self.stream.flush()
        except (OSError, ValueError):
            self.interactive = False
            return
        self._width = visible

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self._frame += 1
            with self._lock:
                if self._stop.is_set() or not self.interactive:
                    return
                self._draw(
                    format_spinner(
                        self.label,
                        time.monotonic() - self._started,
                        self._frame,
                        color=self.color,
                    )
                )

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop.set()
        thread.join(timeout=2.0)
        # A paused console can block the spinner thread inside a write while
        # it holds the lock: never wait for that lock forever.
        if not self._lock.acquire(timeout=1.0):
            return
        try:
            if self._width:
                try:
                    self.stream.write("\r" + " " * self._width + "\r")
                    self.stream.flush()
                except (OSError, ValueError):
                    pass
                self._width = 0
        finally:
            self._lock.release()


@contextmanager
def spinning(label: str, *, stream=None, color: bool | None = None):
    """Show an animated line while the block runs, then erase it."""
    spinner = Spinner(label, stream=stream, color=color).start()
    try:
        yield spinner
    finally:
        spinner.stop()
