"""Configuration of the DowFlow Android edition."""

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Literal, overload

from platform_support import default_download_root

SOURCE_DIR = Path(__file__).resolve().parent
# Writable folder for the database, logs, cookies and settings.  The Android
# app passes its private files folder with ``DOWFLOW_DATA_DIR``; on a
# development machine the project folder itself is used.
DATA_DIR = Path(os.environ.get("DOWFLOW_DATA_DIR", "").strip() or SOURCE_DIR)
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
BASE_DIR = DATA_DIR
_CONFIG_LOCK = threading.RLock()

# The download root is the shared Download folder of the phone (or the
# ``DOWFLOW_DOWNLOAD_PATH`` override).  DowFlow never writes media directly
# into the root: every download goes into one dedicated subfolder inside it.
DOWNLOAD_FOLDER = default_download_root()
DOWNLOAD_SUBFOLDER = "dowflow-download"
CONFIG_FILE = DATA_DIR / "config.json"
BIN_FOLDER = DATA_DIR / "bin"

# Files the server reads to build a page: editing one changes what the user
# sees, even though the Python code itself did not change.
SERVED_ASSET_SUFFIXES = frozenset({".html", ".css", ".js", ".json", ".svg", ".ico"})

# Runtime modules served or imported by the server.  The list is explicit so a
# build-id change cannot be triggered by logs, databases, caches, downloaded
# media or user configuration files.
RUNTIME_SOURCE_FILES = (
    "app.py",
    "config.py",
    "database.py",
    "download_core.py",
    "jobs.py",
    "logger.py",
    "parent_watchdog.py",
    "platform_support.py",
    "playlist.py",
    "utils.py",
)
RUNTIME_SOURCE_DIRS = (
    "downloader",
    "url_expanders",
)
RUNTIME_CONFIG_FILES = (
    "requirements.txt",
)


def _relative_name(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _runtime_build_files(root: Path) -> list[Path]:
    """Return the source files that define the running server, sorted by name."""
    files: list[Path] = []
    for name in RUNTIME_SOURCE_FILES:
        path = root / name
        if path.is_file():
            files.append(path)
    for name in RUNTIME_CONFIG_FILES:
        path = root / name
        if path.is_file():
            files.append(path)
    for name in RUNTIME_SOURCE_DIRS:
        directory = root / name
        if not directory.is_dir():
            continue
        for path in directory.rglob("*.py"):
            if path.is_file() and "__pycache__" not in path.parts:
                files.append(path)
    for name in ("templates", "static"):
        directory = root / name
        if not directory.is_dir():
            continue
        files.extend(
            path
            for path in directory.rglob("*")
            if path.is_file() and path.suffix.lower() in SERVED_ASSET_SUFFIXES
        )
    return sorted(set(files), key=lambda path: _relative_name(path, root))


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return "unreadable"
    return digest.hexdigest()


def get_data_root() -> Path:
    return DATA_DIR


def get_runtime_build_id() -> str:
    """Fingerprint the code and assets the running server serves."""
    build_files = _runtime_build_files(SOURCE_DIR)
    entries = [
        f"{_relative_name(path, SOURCE_DIR)}:{_file_digest(path)}"
        for path in build_files
    ]
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()[:16]


class DownloadPathNotConfigured(RuntimeError):
    """Raised when no download folder can be used."""


def _saved_download_path() -> Path | None:
    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as handle:
            value = json.load(handle).get("download_path")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(value).expanduser()


@overload
def get_download_path(*, required: Literal[True] = True) -> Path: ...


@overload
def get_download_path(*, required: Literal[False]) -> Path | None: ...


def get_download_root() -> Path:
    """Return the root folder the user chose, or the Android default."""
    configured = os.environ.get("DOWFLOW_DOWNLOAD_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    return _saved_download_path() or DOWNLOAD_FOLDER


def get_download_path(*, required: bool = True) -> Path | None:
    """Return DowFlow's own media folder inside the configured root.

    Video and audio use ``<root>/dowflow-download``.  The folder is recreated
    when it is missing; anything else in the root is ignored.
    """
    with _CONFIG_LOCK:
        folder = get_download_root() / DOWNLOAD_SUBFOLDER
        if required:
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                # A disconnected or read-only folder must not break status.
                pass
        return folder


def get_bin_folder() -> Path:
    """Return the native tools folder of the project."""
    return BIN_FOLDER


def get_ffmpeg_fallback_dirs() -> list[Path]:
    bin_folder = get_bin_folder()
    return [bin_folder, bin_folder / "ffmpeg"]


def get_ffmpeg_binary_folder() -> Path:
    """Return the folder that actually holds ffmpeg and ffprobe."""
    bin_folder = get_bin_folder()
    for folder in (bin_folder, bin_folder / "ffmpeg"):
        if all((folder / name).is_file() for name in ("ffmpeg", "ffprobe")):
            return folder
    return bin_folder


def configure_runtime_paths() -> Path:
    """Add the project tools folder to PATH for FFmpeg and aria2c."""
    bin_folder = get_bin_folder()
    current_entries = os.environ.get("PATH", "").split(os.pathsep)
    for folder in reversed(get_ffmpeg_fallback_dirs()):
        if str(folder) not in current_entries:
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
    return bin_folder


def set_download_path(path: str | Path) -> Path:
    """Persist a root folder and return the DowFlow media folder inside it.

    The root keeps its other files; only ``dowflow-download`` belongs to
    DowFlow.  The folder is created now and again whenever it is missing.
    """
    selected_path = Path(path).expanduser().resolve()
    if not selected_path.is_dir():
        raise ValueError("The selected download folder does not exist.")
    # Picking DowFlow's own folder means the same root, not a nested folder.
    root_path = (
        selected_path.parent
        if selected_path.name.casefold() == DOWNLOAD_SUBFOLDER
        else selected_path
    )
    media_folder = root_path / DOWNLOAD_SUBFOLDER
    try:
        media_folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ValueError(f"The selected download folder is not writable: {error}")

    with _CONFIG_LOCK:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary_file = CONFIG_FILE.with_suffix(".json.tmp")
        temporary_file.write_text(
            json.dumps({"download_path": str(root_path)}, indent=2),
            encoding="utf-8",
        )
        temporary_file.replace(CONFIG_FILE)
        configure_runtime_paths()

    return media_folder


def has_configured_download_path() -> bool:
    saved_path = _saved_download_path()
    return saved_path is not None and saved_path.is_dir()


configure_runtime_paths()

# Media settings
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".m4v", ".mov", ".avi", ".flv", ".wmv", ".ts", ".m2ts", ".3gp", ".ogv"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac", ".opus", ".ogg", ".flac", ".wma", ".alac", ".aiff", ".oga"}
PREVIEWABLE_EXTENSIONS = {
    ".mp4", ".webm", ".ogv",         # Native HTML5 video
    ".mp3", ".m4a", ".aac",         # Universal audio
    ".ogg", ".opus", ".wav", ".flac", # Firefox/Chrome audio
}

# ── Video output formats ─────────────────────────────────────────────────────
#   key → {"label", "ext", "container", "merge": bool,
#          "aext": yt-dlp audio extension [ext=...] (e.g. "m4a", "opus", None=auto)
#          "vext": yt-dlp video extension [ext=...] (e.g. "mp4", "webm", None=auto)
#          Legacy "vcodec"/"acodec" names are kept one release for compatibility.
VIDEO_OUTPUT_FORMATS: dict = {
    "best":   {"label": "Auto (best available)",    "ext": None,  "container": None,   "merge": True,  "aext": None, "vext": None, "acodec": None, "vcodec": None},
    "mp4":    {"label": "MP4 (universal)",          "ext": ".mp4", "container": "mp4",  "merge": True,  "aext": "m4a","vext": "mp4","acodec": "m4a","vcodec": "mp4"},
    "mkv":    {"label": "MKV (matroska)",           "ext": ".mkv", "container": "mkv",  "merge": True,  "aext": None, "vext": None, "acodec": None, "vcodec": None},
    "webm":   {"label": "WebM (open format)",       "ext": ".webm","container": "webm", "merge": True,  "aext": "opus","vext":"webm","acodec": "opus","vcodec": "webm"},
    "mov":    {"label": "MOV (QuickTime)",          "ext": ".mov", "container": "mov",  "merge": True,  "aext": None, "vext": None, "acodec": None, "vcodec": None},
    "avi":    {"label": "AVI (legacy)",             "ext": ".avi", "container": "avi",  "merge": False, "aext": None, "vext": None, "acodec": None, "vcodec": None},
}

# ── Audio output formats ─────────────────────────────────────────────────────
#   key → {"label", "ext", "codec", "quality": str|int (bitrate kbps ou 0=best)}
AUDIO_OUTPUT_FORMATS: dict = {
    "best":  {"label": "Auto (best available)",    "ext": None,   "codec": None,  "quality": 0},
    "mp3":   {"label": "MP3 (192 kbps)",           "ext": ".mp3", "codec": "mp3", "quality": 192},
    "mp3_320":{"label": "MP3 (320 kbps HQ)",       "ext": ".mp3", "codec": "mp3", "quality": 320},
    "flac":  {"label": "FLAC (lossless)",          "ext": ".flac","codec": "flac","quality": 0},
    "wav":   {"label": "WAV (uncompressed)",       "ext": ".wav", "codec": "wav", "quality": 0},
    "aac":   {"label": "AAC (256 kbps)",           "ext": ".m4a", "codec": "aac", "quality": 256},
    "m4a":   {"label": "M4A (iTunes)",             "ext": ".m4a", "codec": "m4a", "quality": 192},
    "opus":  {"label": "Opus (160 kbps)",          "ext": ".opus","codec": "opus","quality": 160},
    "ogg":   {"label": "OGG Vorbis (192 kbps)",    "ext": ".ogg", "codec": "vorbis","quality": 192},
    "alac":  {"label": "ALAC (lossless Apple)",    "ext": ".m4a", "codec": "alac","quality": 0},
}

# ── Video qualities ──────────────────────────────────────────────────────────
#   key → {"label", "max_height": int|None, "alias": str}
VIDEO_QUALITIES: dict = {
    "best":   {"label": "Auto max",        "max_height": None, "alias": "best"},
    "4320p":  {"label": "8K (4320p)",      "max_height": 4320, "alias": "8k"},
    "2160p":  {"label": "4K UHD (2160p)",  "max_height": 2160, "alias": "ultra"},
    "1440p":  {"label": "QHD (1440p)",     "max_height": 1440, "alias": "qhd"},
    "1080p":  {"label": "Full HD (1080p)", "max_height": 1080, "alias": "high"},
    "720p":   {"label": "HD (720p)",       "max_height": 720,  "alias": "medium"},
    "480p":   {"label": "SD (480p)",       "max_height": 480,  "alias": "low"},
    "360p":   {"label": "360p",            "max_height": 360,  "alias": "360"},
    "240p":   {"label": "240p",            "max_height": 240,  "alias": "240"},
}

# ── Supported languages ──────────────────────────────────────────────────────
#   {code_iso_639_1: {"label": str, "aliases": set[str]}}
LANGUAGES: dict = {
    # ── Franime / French language options ────────────────────────────────
    "vf":     {"label": "French dub",               "aliases": {"vf", "fr-dub", "french-dub"}},
    "vo":     {"label": "French subtitles",         "aliases": {"vo", "vostfr", "vost", "sub", "subs", "fr-sub", "vof"}},
    "fr":     {"label": "French",                  "aliases": {"fr", "fra", "fre", "french"}},
    # ── Other languages ──────────────────────────────────────────────────
    "en":     {"label": "English",                   "aliases": {"en", "eng", "english"}},
    "es":     {"label": "Spanish",                   "aliases": {"es", "spa", "spanish", "castellano"}},
    "de":     {"label": "German",                    "aliases": {"de", "deu", "ger", "german"}},
    "it":     {"label": "Italian",                   "aliases": {"it", "ita", "italian"}},
    "pt":     {"label": "Portuguese",                "aliases": {"pt", "por", "portuguese"}},
    "pt-br":  {"label": "Portuguese (Brazil)",      "aliases": {"pt-br", "pob", "brazilian"}},
    "ru":     {"label": "Russian",                   "aliases": {"ru", "rus", "russian"}},
    "ja":     {"label": "Japanese",                  "aliases": {"ja", "jpn", "japanese", "jp"}},
    "ko":     {"label": "Korean",                    "aliases": {"ko", "kor", "korean"}},
    "zh":     {"label": "Chinese",                   "aliases": {"zh", "chi", "chinese", "cmn", "zh-cn", "zh-tw", "zh-hans", "zh-hant", "zh_cn", "zh_tw"}},
    "ar":     {"label": "Arabic",                    "aliases": {"ar", "ara", "arabic"}},
    "hi":     {"label": "Hindi",                     "aliases": {"hi", "hin", "hindi"}},
    "tr":     {"label": "Turkish",                   "aliases": {"tr", "tur", "turkish"}},
    "pl":     {"label": "Polish",                    "aliases": {"pl", "pol", "polish"}},
    "nl":     {"label": "Dutch",                     "aliases": {"nl", "nld", "dut", "dutch"}},
    "sv":     {"label": "Swedish",                   "aliases": {"sv", "swe", "swedish"}},
    "no":     {"label": "Norwegian",                 "aliases": {"no", "nor", "norwegian"}},
    "da":     {"label": "Danish",                    "aliases": {"da", "dan", "danish"}},
    "fi":     {"label": "Finnish",                   "aliases": {"fi", "fin", "finnish"}},
    "cs":     {"label": "Czech",                     "aliases": {"cs", "ces", "cze", "czech"}},
    "hu":     {"label": "Hungarian",                 "aliases": {"hu", "hun", "hungarian"}},
    "ro":     {"label": "Romanian",                  "aliases": {"ro", "ron", "rum", "romanian"}},
    "bg":     {"label": "Bulgarian",                 "aliases": {"bg", "bul", "bulgarian"}},
    "el":     {"label": "Greek",                     "aliases": {"el", "ell", "gre", "greek"}},
    "he":     {"label": "Hebrew",                    "aliases": {"he", "heb", "hebrew"}},
    "th":     {"label": "Thai",                      "aliases": {"th", "tha", "thai"}},
    "vi":     {"label": "Vietnamese",                "aliases": {"vi", "vie", "vietnamese"}},
    "id":     {"label": "Indonesian",                "aliases": {"id", "ind", "indonesian"}},
    "ms":     {"label": "Malay",                     "aliases": {"ms", "msa", "may", "malay"}},
    "uk":     {"label": "Ukrainian",                 "aliases": {"uk", "ukr", "ukrainian"}},
    "ca":     {"label": "Catalan",                   "aliases": {"ca", "cat", "catalan"}},
    "eu":     {"label": "Basque",                    "aliases": {"eu", "eus", "basque"}},
    "fa":     {"label": "Persian",                   "aliases": {"fa", "fas", "per", "persian"}},
    "ta":     {"label": "Tamil",                     "aliases": {"ta", "tam", "tamil"}},
    "te":     {"label": "Telugu",                    "aliases": {"te", "tel", "telugu"}},
    "bn":     {"label": "Bengali",                   "aliases": {"bn", "ben", "bengali"}},
    "ur":     {"label": "Urdu",                      "aliases": {"ur", "urd", "urdu"}},
    "multi":  {"label": "All languages",            "aliases": {"multi", "all", "multilingual"}},
}


def normalize_language(lang_value: str | None) -> str:
    """Normalize any language input to its canonical ISO code."""
    raw = (lang_value or "").strip().lower()
    if not raw:
        return ""
    if raw in LANGUAGES:
        return raw
    for key, meta in LANGUAGES.items():
        if raw in meta["aliases"]:
            return key
    return raw


def detect_language_from_url(url: str) -> str:
    """Detect a language from a URL parameter, path, or domain."""
    from urllib.parse import parse_qs, urlparse
    _AMBIGUOUS_TOKENS = {"id", "no", "it", "is", "all", "sub", "subs", "multi"}
    try:
        parsed = urlparse(url)
    except Exception:
        return ""

    # 1) Query parameters: ?lang= ?hl= ?language= ?sub_lang= ?audio_language=
    for param in ("lang", "hl", "language", "sub_lang", "sub_language", "audio_language", "alang", "slang"):
        values = parse_qs(parsed.query).get(param)
        if values and values[0]:
            detected = normalize_language(values[0])
            if detected:
                return detected

    # 2) Path: /fr/ /en/ /vostfr/ /vf/ …
    path_lower = parsed.path.lower()
    for key, meta in LANGUAGES.items():
        candidates = {key, *meta["aliases"]}
        for token in candidates:
            if token in _AMBIGUOUS_TOKENS:
                continue
            if len(token) < 2:
                continue
            if f"/{token}/" in path_lower or path_lower.endswith(f"/{token}"):
                return key

    # 3) Subdomain / TLD: fr.youtube.com, example.es…
    host = (parsed.netloc or "").lower()
    for key, meta in LANGUAGES.items():
        candidates = {key, *meta["aliases"]}
        for token in candidates:
            if len(token) != 2:
                continue
            if host.startswith(f"{token}."):
                return key

    return ""


# Cookie exports imported into DowFlow are stored per user, outside the
# download root, so they survive a root change.
DOWFLOW_COOKIES_DIR = Path(
    os.environ.get("DOWFLOW_COOKIES_IMPORT_DIR", "").strip()
    or (DATA_DIR / "cookies")
)
YOUTUBE_COOKIES_FILE = DATA_DIR / "youtube_cookies.txt"

# ── Performance: number of parallel connections ──────────────────────────────
# Total socket budget selected at startup from CPU cores and measured network
# speed (2 to 16).  Simultaneous transfers share it, so two downloads on a
# 4 Mbps line use two sockets each instead of four each.
# Force a total value: set DOWFLOW_CONNECTIONS=16
CONNECTIONS_OVERRIDE = os.environ.get("DOWFLOW_CONNECTIONS", "").strip()

# Proxy settings (Optional)
# Format: ["http://user:pass@host:port", "http://host2:port2"]
# Leave empty [] to not use proxies.
# Note: free public proxies often time out; Direct is tried first.
PROXIES = []

# Automatically fetch and validate free public proxies for yt-dlp. Disabled by default because proxies are unstable and may slow down or
# break downloads. Enable explicitly: set DOWFLOW_PROXY_AUTO=1
PROXY_AUTO = os.environ.get("DOWFLOW_PROXY_AUTO", "").strip().lower() in {"1", "true", "yes", "on"}
PROXY_SOURCES = (
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
)
PROXY_VALIDATE_URL = "http://www.gstatic.com/generate_204"
PROXY_VALIDATE_TIMEOUT = 4.0
PROXY_POOL_TTL_SECONDS = 1800.0
