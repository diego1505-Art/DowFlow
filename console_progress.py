"""Console progress bars and spinners for the long setup steps.

``launcher.py`` runs in one Windows console.  Git, Node.js, FFmpeg and the
first-launch Python/Chromium setup used to print nothing for minutes, so the
terminal looked frozen.  These helpers draw a single ASCII line with a
carriage return (no ANSI codes), so they work in cmd.exe, PowerShell and
Windows Terminal, and stay silent when stdout is redirected (logs, tests).
"""

from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager

BAR_WIDTH = 24
SPINNER_FRAMES = ("|", "/", "-", "\\")
REFRESH_SECONDS = 0.1
SPINNER_INTERVAL_SECONDS = 0.12


def _is_interactive(stream) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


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


def format_bar(ratio: float, width: int = BAR_WIDTH) -> str:
    clamped = max(0.0, min(1.0, ratio))
    filled = int(round(clamped * width))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def format_download(
    label: str,
    downloaded: int,
    total: int | None,
    elapsed: float,
    *,
    spinner: str = "|",
    width: int = BAR_WIDTH,
) -> str:
    speed = downloaded / elapsed if elapsed > 0.05 else 0.0
    speed_text = f"{format_size(speed)}/s" if speed > 0 else ""
    if total and total > 0:
        ratio = min(1.0, max(0.0, downloaded / total))
        line = (
            f"  {label}  {format_bar(ratio, width)} {ratio * 100:3.0f}%  "
            f"{format_size(downloaded)} / {format_size(total)}"
        )
        if speed_text:
            line += f"  {speed_text}"
        if speed > 0 and downloaded < total:
            line += f"  ETA {format_duration((total - downloaded) / speed)}"
        return line
    line = f"  {spinner} {label}  {format_size(downloaded)} downloaded"
    if speed_text:
        line += f"  {speed_text}"
    return line


def format_percent(label: str, percent: float, *, width: int = BAR_WIDTH) -> str:
    ratio = max(0.0, min(1.0, percent / 100.0))
    return f"  {label}  {format_bar(ratio, width)} {ratio * 100:3.0f}%"


def format_spinner(label: str, elapsed: float, frame: int) -> str:
    return (
        f"  {SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]} {label} "
        f"({format_duration(elapsed)})"
    )


class DownloadProgress:
    """One-line download bar that stays silent on redirected output."""

    def __init__(
        self,
        label: str,
        total: int | None = None,
        *,
        stream=None,
        clock=time.monotonic,
    ) -> None:
        self.label = label
        self.total = total
        self.stream = sys.stdout if stream is None else stream
        self.clock = clock
        self.interactive = _is_interactive(self.stream)
        self.started = self.clock()
        self._last_render = -REFRESH_SECONDS
        self._width = 0
        self._frame = 0
        self._done = False

    def _render(self, text: str, *, end: bool = False) -> None:
        padding = " " * max(0, self._width - len(text))
        try:
            self.stream.write("\r" + text + padding)
            if end:
                self.stream.write("\n")
            self.stream.flush()
        except (OSError, ValueError):
            self.interactive = False
            return
        self._width = 0 if end else len(text)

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
        line = format_percent(self.label, percent)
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
    ) -> None:
        self.label = label
        self.stream = sys.stdout if stream is None else stream
        self.interval = interval
        self.interactive = _is_interactive(self.stream)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._started = 0.0
        self._frame = 0
        self._width = 0

    def start(self) -> "Spinner":
        if not self.interactive:
            return self
        self._started = time.monotonic()
        with self._lock:
            self._draw(format_spinner(self.label, 0.0, 0))
        if not self.interactive:
            return self
        self._thread = threading.Thread(
            target=self._run, name="dowflow-spinner", daemon=True
        )
        self._thread.start()
        return self

    def _draw(self, text: str) -> None:
        padding = " " * max(0, self._width - len(text))
        try:
            self.stream.write("\r" + text + padding)
            self.stream.flush()
        except (OSError, ValueError):
            self.interactive = False
            return
        self._width = len(text)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self._frame += 1
            with self._lock:
                if self._stop.is_set() or not self.interactive:
                    return
                self._draw(
                    format_spinner(
                        self.label, time.monotonic() - self._started, self._frame
                    )
                )

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop.set()
        thread.join(timeout=2.0)
        with self._lock:
            if self._width:
                try:
                    self.stream.write("\r" + " " * self._width + "\r")
                    self.stream.flush()
                except (OSError, ValueError):
                    pass
                self._width = 0


@contextmanager
def spinning(label: str, *, stream=None):
    """Show an animated line while the block runs, then erase it."""
    spinner = Spinner(label, stream=stream).start()
    try:
        yield spinner
    finally:
        spinner.stop()
