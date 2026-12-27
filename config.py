import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Literal, overload

from platform_support import default_download_root

IS_FROZEN = bool(getattr(sys, "frozen", False))
ELECTRON_SHELL = os.environ.get("DOWFLOW_DESKTOP_SHELL", "").strip().casefold() == "electron"
SOURCE_DIR = Path(__file__).resolve().parent
EXECUTABLE_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else SOURCE_DIR
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", SOURCE_DIR))
SUBPROCESS_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_CONFIG_LOCK = threading.RLock()


def _local_app_data_root() -> Path | None:
    """The per-user folder that holds config, database, logs and tools.

    It is the same ``%LOCALAPPDATA%\\DowFlow\\data`` the installers share, so a
    build started straight from its unpacked folder keeps its data there too
    instead of writing it next to the media it downloaded.
    """
    if os.name != "nt":
        return None
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if not base:
        return None
    root = Path(base) / "DowFlow" / "data"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return root


def find_installed_data_root(executable_dir: Path | None = None) -> Path | None:
    """Return the shared <install>/data folder used by the installers.

    The layout is: %LOCALAPPDATA%\\DowFlow\\data next to menu/ and
    submenus/<edition>/. "data" is shared by every edition so a submenu
    installed on its own finds its configuration, database and tools. The Music
    backend runs from submenus\\music\\resources\\backend, four levels down,
    so the lookup walks up four parents.
    """
    current = (executable_dir or EXECUTABLE_DIR).resolve()
    for candidate in (current, *tuple(current.parents)[:4]):
        data_root = candidate / "data"
        if not data_root.is_dir():
            continue
        # Installed editions keep their shared data folder directly under the
        # DowFlow install root.  An unpacked build keeps the native tools it
        # was shipped with in <edition>/data/tools; recognise that layout too
        # so build/out/DowFlow-Video runs without downloading FFmpeg again.
        # The limited setups install under DowFlow-Limitee: their marker file
        # identifies the shared folder without a tools folder (Music, Anime).
        if (
            candidate.name.casefold() == "dowflow"
            or (data_root / "tools" / "ffmpeg.exe").is_file()
            or (data_root / ".dowflow-data").is_file()
        ):
            return data_root
    return None


def _initial_data_root() -> Path:
    if ELECTRON_SHELL:
        raw_root = os.environ.get("DOWFLOW_DATA_ROOT", "").strip()
        if not raw_root:
            raise RuntimeError("The Electron shell must set DOWFLOW_DATA_ROOT.")
        root = Path(raw_root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root
    if not IS_FROZEN:
        return SOURCE_DIR
    # The download folder only receives media: data never follows it.
    return find_installed_data_root() or _local_app_data_root() or EXECUTABLE_DIR


BASE_DIR = _initial_data_root()
# The default root folder is the user's Downloads folder (shared Download on
# Android/Termux). DowFlow never writes media directly into the root: every
# submenu uses one dedicated folder inside it, so other files in the root stay
# untouched.
DOWNLOAD_FOLDER = default_download_root()
DOWNLOAD_SUBFOLDER = "dowflow-download"
CONFIG_FILE = BASE_DIR / "config.json"
BIN_FOLDER = BASE_DIR / "bin"
APP_SCOPE_FILE = (
    BUNDLE_DIR / "portable_data" / "app_scope.json"
    if IS_FROZEN
    else SOURCE_DIR / "build" / "app_scope.json"
)


# Files the server reads to build a page: editing one changes what the user
# sees, even though the Python code itself did not change.
SERVED_ASSET_SUFFIXES = frozenset({".html", ".css", ".js", ".json", ".svg", ".ico"})

# Runtime modules served or imported by the central server.  The list is
# explicit so a build-id change cannot be triggered by logs, databases,
# caches, downloaded media or user configuration files.
RUNTIME_SOURCE_FILES = (
    "app.py",
    "browser_extractor.py",
    "config.py",
    "database.py",
    "download_manager.py",
    "film_service.py",
    "film_web_server.py",
    "folder_picker.py",
    "franime_extractor.py",
    "jobs.py",
    "logger.py",
    "music.py",
    "music_dataset.py",
    "platform_support.py",
    "playlist.py",
    "utils.py",
)
RUNTIME_SOURCE_DIRS = (
    "dowflow_extension",
    "dowflow_local_server",
    "downloader",
    "keyless_core",
    "url_expanders",
)
RUNTIME_CONFIG_FILES = (
    "engines.lock.json",
    "requirements.txt",
    "requirements-performance.txt",
)
STREMIO_CODE_SUFFIXES = SERVED_ASSET_SUFFIXES | {".wasm"}


def _relative_name(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _runtime_build_files(root: Path) -> list[Path]:
    """Return the source files that define the running server, sorted by name.

    Only source and served assets are included.  Data files (``*.db``,
    ``film-library.json``), user configuration (``config.json``, cookie
    exports), logs, temporary files and ``__pycache__`` are deliberately
    absent, so opening a library or writing a log never changes the build id.
    """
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
    addon_static = root / "dowflow_extension" / "static"
    if addon_static.is_dir():
        files.extend(path for path in addon_static.rglob("*") if path.is_file())
    stremio_build = root / "films" / "stremio-web" / "build"
    if stremio_build.is_dir():
        files.extend(
            path
            for path in stremio_build.rglob("*")
            if path.is_file() and path.suffix.lower() in STREMIO_CODE_SUFFIXES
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
    return BASE_DIR


def get_runtime_build_id() -> str:
    """Fingerprint the code the running server actually serves.

    Templates and static assets are rendered and sent by the server process
    itself: editing one of them changes the pages the user sees, so it must
    change the fingerprint too. A launcher otherwise attached to a server that
    still had the previous pages in memory (this is what made a fullscreen fix
    never arrive, because the old page kept being served).
    """
    if IS_FROZEN:
        # The executable contains the bundled server, assets and addon.
        build_files = [Path(sys.executable).resolve()]
    else:
        build_files = _runtime_build_files(SOURCE_DIR)
    entries = [
        f"{_relative_name(path, SOURCE_DIR)}:{_file_digest(path)}"
        for path in build_files
    ]
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()[:16]


class DownloadPathNotConfigured(RuntimeError):
    """Raised when a frozen app has no user-selected download folder."""


def _copy_missing(source: Path, destination: Path) -> None:
    if source.is_dir():
        destination.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            _copy_missing(child, destination / child.name)
    elif source.is_file() and not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def initialize_portable_data() -> None:
    """Extract bundled mutable data into the selected portable data root."""
    if not IS_FROZEN:
        return

    bundled_data = BUNDLE_DIR / "portable_data"
    if bundled_data.is_dir():
        for item in bundled_data.iterdir():
            # app_scope.json describes the executable and stays inside the bundle.
            if item.name == "app_scope.json":
                continue
            _copy_missing(item, BASE_DIR / item.name)

    saved_path = _saved_download_path()
    if saved_path is not None and saved_path.is_dir():
        configure_runtime_paths(saved_path)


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
    """Return the root folder the user chose, or the Windows default."""
    return _saved_download_path() or DOWNLOAD_FOLDER


def get_download_path(*, required: bool = True) -> Path | None:
    """Return DowFlow's own media folder inside the configured root.

    Video, audio and music all use ``<root>/dowflow-download``.  The folder is
    recreated when it is missing; anything else in the root is ignored.
    """
    with _CONFIG_LOCK:
        folder = get_download_root() / DOWNLOAD_SUBFOLDER
        if required:
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                # A disconnected drive must not break the status endpoints.
                pass
        return folder


def get_bin_folder() -> Path:
    """Return the native tools folder for the active data layout.

    Installer builds keep FFmpeg/Node/Chromium in <data>/tools, shared by all
    editions. Portable/Electron builds keep using <data>/bin.
    """
    if IS_FROZEN:
        tools_folder = BASE_DIR / "tools"
        if tools_folder.is_dir():
            return tools_folder
        return BASE_DIR / "bin"
    return BIN_FOLDER


def get_chromium_folder() -> Path:
    """Return the Chromium folder that matches the active tools layout."""
    bin_folder = get_bin_folder()
    if bin_folder.name.casefold() == "tools":
        return bin_folder / "chromium"
    return bin_folder / "ms-playwright"


def _tool_search_folders(bin_folder: Path) -> list[Path]:
    """Folders that can contain the native tools for either tools layout.

    New installers put ffmpeg.exe, ffprobe.exe and node.exe directly in
    <data>/tools.  Builds made before that fix kept them in <tools>/ffmpeg and
    <tools>/node; those installs must keep working after an in-app update
    without forcing another large download.
    """
    folders = [bin_folder]
    for name in ("ffmpeg", "node"):
        legacy = bin_folder / name
        if legacy.is_dir():
            folders.append(legacy)
    return folders


def get_ffmpeg_binary_folder() -> Path:
    """Return the folder that actually holds ffmpeg.exe and ffprobe.exe."""
    bin_folder = get_bin_folder()
    for folder in (bin_folder, bin_folder / "ffmpeg"):
        if all((folder / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe")):
            return folder
    return bin_folder


def get_node_binary() -> Path | None:
    """Return the bundled Node.js executable, whichever layout holds it."""
    bin_folder = get_bin_folder()
    for candidate in (bin_folder / "node.exe", bin_folder / "node" / "node.exe"):
        if candidate.is_file():
            return candidate
    return None


def configure_runtime_paths(download_path: str | Path | None = None) -> Path:
    """Point the native tools and Playwright at the application's own folder.

    ``download_path`` is still accepted from older callers, but the media root
    never hosts tools: they stay in ``<data>/bin`` (or ``<data>/tools`` on an
    installed edition), so choosing a download folder writes nothing into it.
    """
    del download_path
    bin_folder = get_bin_folder()
    browser_folder = get_chromium_folder()
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_folder)
    current_entries = os.environ.get("PATH", "").split(os.pathsep)
    for folder in reversed(_tool_search_folders(bin_folder)):
        if str(folder) not in current_entries:
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
    node_binary = get_node_binary()
    if node_binary is not None:
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(node_binary)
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
        # Only the root path is recorded. Config, database, logs and tools
        # stay in the shared data root (%LOCALAPPDATA%\\DowFlow\\data for an
        # installed edition), so the chosen folder never receives app files.
        get_bin_folder().mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary_file = CONFIG_FILE.with_suffix(".json.tmp")
        temporary_file.write_text(
            json.dumps({"download_path": str(root_path)}, indent=2),
            encoding="utf-8",
        )
        temporary_file.replace(CONFIG_FILE)
        initialize_portable_data()
        configure_runtime_paths()

    return media_folder


def has_configured_download_path() -> bool:
    saved_path = _saved_download_path()
    return (saved_path is not None and saved_path.is_dir()) or not IS_FROZEN


initialize_portable_data()
# Set PATH/Playwright's folders as soon as the data root is known.  The
# windowed launcher used to do this later; a direct `DowFlow.exe --server`
# launch also needs Node/Chromium assembled from the bundled tools folder.
if IS_FROZEN:
    configure_runtime_paths()


def get_app_scope() -> str:
    if not IS_FROZEN:
        return "all"
    try:
        scope = json.loads(APP_SCOPE_FILE.read_text(encoding="utf-8")).get("scope")
    except (OSError, ValueError, AttributeError):
        return "all"
    return scope if scope in {"all", "video", "music", "film", "anime"} else "all"


APP_SCOPE = get_app_scope()

# FFmpeg configuration
def _winget_ffmpeg_bins() -> list[Path]:
    root = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    return sorted(root.glob("Gyan.FFmpeg*/ffmpeg-*/bin"), reverse=True)


def get_ffmpeg_fallback_dirs() -> list[Path]:
    bin_folder = get_bin_folder()
    return [bin_folder, bin_folder / "ffmpeg", *_winget_ffmpeg_bins()]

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
#          "aext":  yt-dlp audio extension [ext=...] (e.g. "m4a", "opus", None=auto)
#          "vext":  yt-dlp video extension [ext=...] (e.g. "mp4", "webm", None=auto)
#          Legacy "vcodec"/"acodec" names are kept for one release for compatibility.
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
    "es":     {"label": "Spanish",                  "aliases": {"es", "spa", "spanish", "castellano"}},
    "de":     {"label": "German",                   "aliases": {"de", "deu", "ger", "german"}},
    "it":     {"label": "Italian",                  "aliases": {"it", "ita", "italian"}},
    "pt":     {"label": "Portuguese",               "aliases": {"pt", "por", "portuguese"}},
    "pt-br":  {"label": "Portuguese (Brazil)",      "aliases": {"pt-br", "pob", "brazilian"}},
    "ru":     {"label": "Russian",                  "aliases": {"ru", "rus", "russian"}},
    "ja":     {"label": "Japanese",                 "aliases": {"ja", "jpn", "japanese", "jp"}},
    "ko":     {"label": "Korean",                   "aliases": {"ko", "kor", "korean"}},
    "zh":     {"label": "Chinese",                  "aliases": {"zh", "chi", "chinese", "cmn", "zh-cn", "zh-tw", "zh-hans", "zh-hant", "zh_cn", "zh_tw"}},
    "ar":     {"label": "Arabic",                   "aliases": {"ar", "ara", "arabic"}},
    "hi":     {"label": "Hindi",                    "aliases": {"hi", "hin", "hindi"}},
    "tr":     {"label": "Turkish",                  "aliases": {"tr", "tur", "turkish"}},
    "pl":     {"label": "Polish",                   "aliases": {"pl", "pol", "polish"}},
    "nl":     {"label": "Dutch",                    "aliases": {"nl", "nld", "dut", "dutch"}},
    "sv":     {"label": "Swedish",                  "aliases": {"sv", "swe", "swedish"}},
    "no":     {"label": "Norwegian",                "aliases": {"no", "nor", "norwegian"}},
    "da":     {"label": "Danish",                   "aliases": {"da", "dan", "danish"}},
    "fi":     {"label": "Finnish",                  "aliases": {"fi", "fin", "finnish"}},
    "cs":     {"label": "Czech",                    "aliases": {"cs", "ces", "cze", "czech"}},
    "hu":     {"label": "Hungarian",                "aliases": {"hu", "hun", "hungarian"}},
    "ro":     {"label": "Romanian",                 "aliases": {"ro", "ron", "rum", "romanian"}},
    "bg":     {"label": "Bulgarian",                "aliases": {"bg", "bul", "bulgarian"}},
    "el":     {"label": "Greek",                    "aliases": {"el", "ell", "gre", "greek"}},
    "he":     {"label": "Hebrew",                   "aliases": {"he", "heb", "hebrew"}},
    "th":     {"label": "Thai",                     "aliases": {"th", "tha", "thai"}},
    "vi":     {"label": "Vietnamese",               "aliases": {"vi", "vie", "vietnamese"}},
    "id":     {"label": "Indonesian",               "aliases": {"id", "ind", "indonesian"}},
    "ms":     {"label": "Malay",                    "aliases": {"ms", "msa", "may", "malay"}},
    "uk":     {"label": "Ukrainian",                "aliases": {"uk", "ukr", "ukrainian"}},
    "ca":     {"label": "Catalan",                  "aliases": {"ca", "cat", "catalan"}},
    "eu":     {"label": "Basque",                   "aliases": {"eu", "eus", "basque"}},
    "fa":     {"label": "Persian",                  "aliases": {"fa", "fas", "per", "persian"}},
    "ta":     {"label": "Tamil",                    "aliases": {"ta", "tam", "tamil"}},
    "te":     {"label": "Telugu",                   "aliases": {"te", "tel", "telugu"}},
    "bn":     {"label": "Bengali",                  "aliases": {"bn", "ben", "bengali"}},
    "ur":     {"label": "Urdu",                     "aliases": {"ur", "urd", "urdu"}},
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


# Browser extractor settings
# Set DOWFLOW_BROWSER_VISIBLE=1 before starting the app if you need to debug the browser.
BROWSER_HEADLESS = os.environ.get("DOWFLOW_BROWSER_VISIBLE", "").strip().lower() not in {"1", "true", "yes", "on"}
BROWSER_PROFILE_DIR = BASE_DIR / "browser_profile"
YOUTUBE_COOKIES_FILE = BASE_DIR / "youtube_cookies.txt"

# DowFlow Music (Liner) stores its data in the per-user Electron folder. The
# downloader also reads cookie exports left in <data>/cookies, so a session
# kept by the desktop music app works for video downloads too.
_music_data_root = os.environ.get("DOWFLOW_MUSIC_DATA_DIR", "").strip()
if not _music_data_root:
    _appdata = os.environ.get("APPDATA", "").strip()
    _music_data_root = str(
        (Path(_appdata) if _appdata else Path.home() / "AppData" / "Roaming")
        / "DowFlow Music"
    )
DOWFLOW_MUSIC_DATA_DIR = Path(_music_data_root)
LINER_COOKIES_DIR = Path(
    os.environ.get("DOWFLOW_COOKIES_DIR", "").strip()
    or (DOWFLOW_MUSIC_DATA_DIR / "cookies")
)

# Cookie exports imported from the Music settings are stored per user, outside
# the download root, so they survive a root change.
_APPDATA_ROOT = Path(
    os.environ.get("APPDATA", "").strip()
    or (Path.home() / "AppData" / "Roaming")
)
DOWFLOW_COOKIES_DIR = Path(
    os.environ.get("DOWFLOW_COOKIES_IMPORT_DIR", "").strip()
    or (_APPDATA_ROOT / "DowFlow" / "cookies")
)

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
