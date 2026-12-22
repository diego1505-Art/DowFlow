"""
DowFlow — Structured cross-module logging.

Usage in any file:

    from logger import get_logger
    log = get_logger(__name__)     # ou get_logger("franime"), get_logger("yt-dlp")
    log.info("Download started")
    log.warning("FFmpeg not found; falling back to limited containers")
    log.error("Extraction failed: %s", exc)
    log.success("OK! File %s", path)                # custom SUCCESS level

Features:
        • 2 simultaneous outputs: COLOR console + logs/dowflow.log file
    • File level = DEBUG (all messages), console level = INFO (readable)
    • Daily rotation, 30-day retention
    • Thread-safe and idempotent (calling get_logger() 10 times returns the same logger)
        • Custom SUCCESS level = green console output, [SUCCESS] tag
    • Machine-readable format: timestamp | LEVEL | logger | message
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import shutil
import threading
import time

from config import BASE_DIR

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

SUCCESS_LEVELNO = 25  # Between INFO (20) and WARNING (30).
_LOGGERS: dict[str, logging.Logger] = {}
_LOCK = threading.Lock()
_CONFIGURED = False


# ── Add custom SUCCESS level ─────────────────────────────────────────────────

def _success(self, msg, *args, **kwargs):
    if self.isEnabledFor(SUCCESS_LEVELNO):
        self._log(SUCCESS_LEVELNO, msg, args, **kwargs)


logging.addLevelName(SUCCESS_LEVELNO, "SUCCESS")
logging.Logger.success = _success  # type: ignore[attr-defined]


# ── Formatters ───────────────────────────────────────────────────────────────

class _ColorFormatter(logging.Formatter):
    """ANSI console formatter with a [module] tag."""

    RESET = "\033[0m"
    BOLD = "\033[1m"
    COLORS = {
        logging.DEBUG: "\033[36m",       # cyan
        logging.INFO: "\033[37m",        # White.
        SUCCESS_LEVELNO: "\033[92m",       # Light green.
        logging.WARNING: "\033[93m",        # Yellow.
        logging.ERROR: "\033[91m",          # Red.
        logging.CRITICAL: "\033[95m",        # Magenta.
    }

    def __init__(self, use_color: bool = True):
        super().__init__(
            fmt="%(asctime)s | %(levelname)-7s | %(name)-16s | %(message)s",
            datefmt="%H:%M:%S",
        )
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        if not self.use_color:
            return line
        color = self.COLORS.get(record.levelno, self.RESET)
        # Color the level name.
        level_name = record.levelname
        start = line.find(level_name)
        if start >= 0:
            end = start + len(level_name)
            colored_line = (
                line[:start]
                + self.BOLD + color + level_name + self.RESET
                + line[end:]
            )
        else:
            colored_line = color + line + self.RESET
        return colored_line


class _FileFormatter(logging.Formatter):
    """File format with an ISO timestamp, machine-readable and without colors."""

    def __init__(self):
        super().__init__(
            fmt="%(asctime)s | %(levelname)-7s | %(name)-16s | %(process)d | %(thread)d | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )


class _ConsoleAccessFilter(logging.Filter):
    """Hide noisy HTTP access lines (GET/POST/…) from the console."""

    _ANSI = re.compile(r"\033\[[0-9;]*m")
    _ACCESS = re.compile(
        r'^.+ - - \[[^\]]+\] "[A-Z]+ .+ HTTP/[\d.]+" \d{3} \S+\s*$'
    )

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "werkzeug" and record.levelno == logging.INFO:
            message = self._ANSI.sub("", record.getMessage())
            if self._ACCESS.match(message):
                return False
        return True


class _SafeTimedRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """Daily rotation that survives a log file another process keeps open.

    ``TimedRotatingFileHandler`` renames ``dowflow.log`` when the day changes,
    and Windows refuses ``os.rename`` while any other process (a leftover
    DowFlow, OneDrive, an antivirus) holds the file open. The handler then
    retried the same rollover on every single record: the console filled with
    ``--- Logging error ---`` traces while the log never rotated. A refused
    rename now copies the day aside and empties the file in place, and a
    failed attempt is retried after ``RETRY_SECONDS`` instead of at once.
    """

    RETRY_SECONDS = 600

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The rotation time came from the existing file's mtime, so a log last
        # written yesterday was already "due" and rotated at every start-up.
        self.rolloverAt = self.computeRollover(int(time.time()))

    def doRollover(self) -> None:
        try:
            super().doRollover()
            return
        except OSError:
            pass

        if self.stream is not None:
            self.stream.close()
            self.stream = None

        rotated = self._rotate_in_place()
        if self.stream is None and not self.delay:
            try:
                self.stream = self._open()
            except OSError:
                pass
        now = int(time.time())
        self.rolloverAt = (
            self.computeRollover(now) if rotated else now + self.RETRY_SECONDS
        )

    def _rotate_in_place(self) -> bool:
        """Keep the day's lines in a backup file and empty the live log."""
        stamp = time.strftime(
            self.suffix, time.localtime(self.rolloverAt - self.interval)
        )
        backup = self.rotation_filename(f"{self.baseFilename}.{stamp}")
        try:
            with open(self.baseFilename, "rb") as source, open(
                backup, "ab"
            ) as target:
                shutil.copyfileobj(source, target)
            with open(self.baseFilename, "wb"):
                pass
        except OSError:
            return False
        return True


# ── Global configuration ─────────────────────────────────────────────────────

def _configure() -> None:
    """Initialize the root logger, console handler, and rotating file handler."""
    global _CONFIGURED
    with _LOCK:
        if _CONFIGURED:
            return
        # Force UTF-8 on Windows stdout/stderr (avoids cp1252 encoding errors).
        try:
            import sys as _sys
            if hasattr(_sys.stdout, "reconfigure"):
                _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            if hasattr(_sys.stderr, "reconfigure"):
                _sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

        root = logging.getLogger()
        root.setLevel(logging.DEBUG)
        root.handlers.clear()

        # Console handler.
        import io as _io
        import sys as _sys
        debug_env = os.environ.get("DOWFLOW_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}
        try:
            console_stream = _io.TextIOWrapper(
                _sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True
            )
        except Exception:
            console_stream = _sys.stdout or _sys.stderr or _io.StringIO()
        console = logging.StreamHandler(console_stream)
        console.setLevel(logging.DEBUG if debug_env else logging.INFO)
        console.setFormatter(_ColorFormatter(use_color=True))
        console.addFilter(_ConsoleAccessFilter())
        root.addHandler(console)
        if debug_env:
            logging.getLogger("yt_dlp").setLevel(logging.DEBUG)
            logging.getLogger("werkzeug").setLevel(logging.DEBUG)

        # File handler (daily rotation, 30 days).
        log_file = LOG_DIR / "dowflow.log"
        file_handler = _SafeTimedRotatingFileHandler(
            filename=str(log_file),
            when="midnight",
            interval=1,
            backupCount=30,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(_FileFormatter())
        file_handler.suffix = "%Y%m%d"  # → dowflow.log.20260908
        root.addHandler(file_handler)

        # Reduce noise from third-party libraries. httpx runs inside the local
        # proxy: the player's range, HLS and subtitle requests each wrote an
        # INFO line, which filled the console during playback.
        for noisy in ("urllib3", "requests", "playwright", "flask", "httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
        logging.getLogger("werkzeug").setLevel(logging.INFO)
        logging.getLogger("yt_dlp").setLevel(logging.INFO)

        _CONFIGURED = True


# ── Public API ───────────────────────────────────────────────────────────────

def get_logger(name: str = "dowflow") -> logging.Logger:
    """Return a configured logger. The same name returns the same cached instance."""
    _configure()
    with _LOCK:
        if name in _LOGGERS:
            return _LOGGERS[name]
    clean = name.replace("__", "").strip().lower()[:24] or "dowflow"
    lg = logging.getLogger(clean)
    lg.setLevel(logging.DEBUG)
    lg.propagate = True
    with _LOCK:
        _LOGGERS[name] = lg
    return lg


# ── Helper for tagging a section in batch jobs ───────────────────────────────

def banner(log: logging.Logger, title: str) -> None:
    bar = "═" * max(40, len(title) + 4)
    log.info(bar)
    log.info("  %s", title)
    log.info(bar)
