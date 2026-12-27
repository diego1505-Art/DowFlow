import gzip
import hmac
import importlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask,
    abort,
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_from_directory,
)

import download_core
import download_manager
import parent_watchdog
from config import (
    APP_SCOPE,
    AUDIO_OUTPUT_FORMATS,
    DOWFLOW_COOKIES_DIR,
    IS_FROZEN,
    PREVIEWABLE_EXTENSIONS,
    SOURCE_DIR,
    VIDEO_EXTENSIONS,
    DownloadPathNotConfigured,
    get_data_root,
    get_download_path,
    get_runtime_build_id,
    has_configured_download_path,
    set_download_path,
)
from database import download_stats
from folder_picker import picker_available, select_cookie_file, select_download_folder
from jobs import cancel_job as cancel_download_job
from jobs import create_job, get_job, list_jobs, start_download_job, update_job
from logger import get_logger
from platform_support import is_android
from playlist import download_media
from utils import has_ffmpeg, is_http_url, local_thumbnail

if not IS_FROZEN or APP_SCOPE in {"all", "music"}:
    music = importlib.import_module("music")

log = get_logger("app")
_APP_BUILD_ID = get_runtime_build_id()


def _ensure_music_download_folder() -> None:
    """Give a Music-only install a working download folder out of the box.

    The Music edition ships the DowFlow Music (Liner) app, which has no setup
    page asking for a folder, so a fresh install downloads into ~/Downloads
    until the user picks another one in Liner's settings.
    """
    if not IS_FROZEN or APP_SCOPE != "music" or has_configured_download_path():
        return
    for candidate in (Path.home() / "Downloads", Path.home()):
        try:
            set_download_path(candidate)
            return
        except (OSError, ValueError):
            continue
    log.warning("No default download folder could be set for DowFlow Music")


_ensure_music_download_folder()

app = Flask(__name__)
# Track in-flight music downloads so repeated clicks reuse the same job.
_MUSIC_DOWNLOAD_JOBS: dict[str, tuple[str, float]] = {}
_MUSIC_DOWNLOAD_LOCK = threading.Lock()
_MUSIC_DOWNLOAD_TTL_SECONDS = 1800.0


# ── Response performance ────────────────────────────────────────────────
_COMPRESSIBLE_MIMETYPES = frozenset({
    "text/html",
    "text/css",
    "text/plain",
    "text/javascript",
    "application/javascript",
    "application/json",
    "application/xml",
    "image/svg+xml",
})
_GZIP_MIN_BYTES = 1024


@app.after_request
def compress_text_responses(response):
    """Gzip text assets and JSON so pages and API payloads transfer faster.

    Media responses are streamed through ``direct_passthrough`` and are left
    untouched so audio/video seeking keeps working.
    """
    if (
        response.direct_passthrough
        or response.status_code < 200
        or response.status_code >= 300
        or request.method == "HEAD"
        or "Content-Encoding" in response.headers
        or request.headers.get("Range")
        or response.mimetype not in _COMPRESSIBLE_MIMETYPES
        or "gzip" not in request.accept_encodings
    ):
        return response
    payload = response.get_data()
    if len(payload) < _GZIP_MIN_BYTES:
        return response
    compressed = gzip.compress(payload, compresslevel=6, mtime=0)
    if len(compressed) >= len(payload):
        return response
    response.set_data(compressed)
    response.headers["Content-Encoding"] = "gzip"
    response.headers.add("Vary", "Accept-Encoding")
    return response


@app.after_request
def cache_static_assets(response):
    """Let the browser reuse static files instead of refetching them."""
    if request.method != "GET" or response.status_code != 200:
        return response
    path = request.path
    if not path.startswith("/static/"):
        return response
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.after_request
def allow_only_local_frames(response):
    """Keep the loopback pages embeddable by Liner, not by public websites.

    Liner loads its renderer from disk (``file:``) and embeds the DowFlow
    pages in an iframe.  Restrict framing to that local shell and loopback
    previews so a public page cannot clickjack the downloader.
    """
    if response.mimetype == "text/html":
        response.headers["Content-Security-Policy"] = (
            "frame-ancestors 'self' file: http://localhost:* http://127.0.0.1:*"
        )
    return response


@app.before_request
def require_electron_desktop_token():
    """Require the per-launch secret only when Electron starts this backend."""
    expected = os.environ.get("DOWFLOW_DESKTOP_TOKEN")
    if not expected:
        return None
    # In central mode the ASGI DesktopSessionGuard owns the lifecycle
    # endpoints.  Keep the historical /api/status protection for Electron's
    # bundled Music backend, but do not lock the pages and their own APIs.
    # In central mode the ASGI DesktopSessionGuard owns the lifecycle
    # endpoints.  The Flask status page and the launcher's own probe stay
    # reachable: a browser tab that only reads DowFlow must keep working.
    if os.environ.get("DOWFLOW_CENTRAL_MODE") == "1":
        return None
    supplied = request.headers.get("X-DowFlow-Desktop", "")
    if not hmac.compare_digest(expected, supplied):
        abort(403)
    return None


def _download_folder(*, create: bool = True) -> Path:
    folder = get_download_path(required=create)
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def _central_mode() -> bool:
    """True when the local server mounts this app as the unified entry point.

    A scoped edition keeps its own export guard, but the central server is the
    one Liner starts: it has to serve the menu, Video and Films pages from the
    same Flask application instead of a second copy of their code.
    """
    return bool(current_app.config.get("DOWFLOW_CENTRAL_MODE"))


def _central_serves_menu() -> bool:
    """True when this process must render the whole menu, not one edition.

    The menu edition and Liner embed the other pages, so their central server
    keeps every category.  A Video or Films setup is downloaded on its own and
    must open its own page instead of a menu that offers the other editions.
    """
    return _central_mode() and APP_SCOPE in {"all", "music"}


def _visible_scope() -> str:
    """The categories the rendered pages may offer in this process."""
    return "all" if _central_serves_menu() else APP_SCOPE


def _scope_allows_path(scope: str, path: str) -> bool:
    common_paths = {
        "/",
        "/api/status",
        "/api/dependencies/progress",
        "/api/dependencies/retry",
        "/check-ffmpeg",
        "/api/download-folder",
        "/api/download-folder/select",
        "/api/stats",
        "/stats",
        "/settings",
        "/api/update/check",
        "/api/update/install",
    }
    if path in common_paths or path.startswith(
        ("/static/", "/media/", "/api/local-thumbnail/")
    ):
        return True
    if scope == "all":
        return True
    if scope == "video":
        return path in {
            "/video", "/jobs", "/download", "/download-async",
            "/url-options", "/expand-url", "/api/local-videos", "/stats",
            "/api/download-queue",
        } or path.startswith(("/jobs/", "/api/download-queue/"))
    if scope == "music":
        # The Music edition ships the DowFlow Music (Liner) app, so a scoped
        # backend only needs to expose its API.
        return path.startswith(("/api/music/", "/jobs/"))
    if scope == "film":
        # Movies / Series runs the local Stremio stack from its own page; the
        # Stremio fork keeps its library in /api/film-library, so a film-only
        # build must expose it too or the page silently loses every entry.
        # The player's Download button saves through /download-async, using the
        # same download engine and media tools as the Video edition.  The page
        # follows the job and can cancel it through /jobs/<id>.
        return path in {"/film", "/api/film-library", "/download-async"} or path.startswith(
            ("/api/films/", "/jobs/")
        )
    return path == f"/{scope}"


@app.before_request
def enforce_export_scope():
    if IS_FROZEN and not _central_serves_menu() and not _scope_allows_path(APP_SCOPE, request.path):
        abort(404)


# Categories not available yet in the main menu
COMING_SOON_CATEGORIES: dict[str, tuple[str, str]] = {
    "film": (
        "Movies / Series",
        "Download movies and series with multiple seasons, audio tracks and subtitles.",
    ),
    "anime": (
        "Anime / Animation",
        "Anime, animated shows and streaming catalogs.",
    ),
}

DEBUG_MODE = os.environ.get("DOWFLOW_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}
if DEBUG_MODE:
    log.info("DOWFLOW_DEBUG mode active (DEBUG console logging)")


@app.route("/")
def index():
    """Main menu, or the direct entry point for a scoped executable."""
    if IS_FROZEN:
        target = {
            "video": "/video",
            "film": "/film",
            "anime": "/anime",
        }.get(APP_SCOPE)
        if target is not None:
            # A standalone edition opens its own page, including when the
            # unified local server hosts it.  Only the menu and Music build
            # keep the menu (Liner embeds the other pages beside itself).
            return redirect(target)
        if APP_SCOPE == "music" and not _central_serves_menu():
            # The standalone Music edition is the Liner desktop app and its
            # bundled backend only exposes the API, so there is no page at
            # "/".  The central server Liner starts is different: it embeds
            # this menu, so it must render instead of redirecting forever.
            abort(404)
    return render_template(
        "menu.html",
        has_ffmpeg=has_ffmpeg(),
        app_scope=_visible_scope(),
        is_frozen=IS_FROZEN,
        is_android=is_android(),
    )


@app.get("/api/status")
def application_status():
    """Health check for clients waiting for the server to start."""
    return jsonify({
        "ready": True,
        "service": "DowFlow",
        "build_id": _APP_BUILD_ID,
        "pid": os.getpid(),
        "ffmpeg": has_ffmpeg(),
    })


# ── Shared Movies / Series library ──────────────────────────────────────────
# Stremio keeps its library and its profile in the page's localStorage, which
# belongs to one browser profile: the DowFlow window and a browser tab showed
# two different libraries. DowFlow keeps a single copy in its data folder and
# every instance syncs with it (see stremio-web's common/sharedLibrary.js).

FILM_LIBRARY_KEYS = ("library_recent", "profile")
FILM_LIBRARY_ORIGIN = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")
_film_library_lock = threading.Lock()


def _film_library_file() -> Path:
    return get_data_root() / "film-library.json"


def _read_film_library() -> dict:
    try:
        with _film_library_file().open(encoding="utf-8") as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _write_film_library(stored: dict) -> None:
    path = _film_library_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(stored, handle, ensure_ascii=False)
    os.replace(temporary, path)


def _merge_library_recent(current, incoming) -> dict:
    """Union both libraries, the newest ``_mtime`` winning for each entry.

    Stremio marks a removed entry with ``removed: true`` and a fresh
    ``_mtime``, so a removal wins over an older copy exactly like a change
    does: merging never resurrects what the user deleted.
    """
    merged = dict(incoming) if isinstance(incoming, dict) else {}
    items = dict(current.get("items") or {}) if isinstance(current, dict) else {}
    for entry_id, entry in (merged.get("items") or {}).items():
        previous = items.get(entry_id)
        if not isinstance(previous, dict) or str(entry.get("_mtime", "")) >= str(previous.get("_mtime", "")):
            items[entry_id] = entry
    merged["items"] = items
    return merged


def _film_library_response(payload, status: int = 200):
    response = make_response(jsonify(payload), status)
    origin = request.headers.get("Origin", "")
    if FILM_LIBRARY_ORIGIN.match(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/film-library", methods=["GET", "OPTIONS"])
def film_library():
    """The shared Movies / Series library and profile."""
    if request.method == "OPTIONS":
        return _film_library_response({"success": True})
    with _film_library_lock:
        stored = _read_film_library()
    return _film_library_response({
        "success": True,
        "data": {key: stored.get(key) for key in FILM_LIBRARY_KEYS},
        "saved_at": stored.get("saved_at", {}),
    })


@app.post("/api/film-library")
def save_film_library():
    payload = request.get_json(silent=True) or {}
    key = payload.get("key")
    if key not in FILM_LIBRARY_KEYS:
        return _film_library_response({"success": False, "error": "Unknown key."}, 400)
    value = payload.get("value")
    if value is not None and not isinstance(value, (dict, list)):
        return _film_library_response({"success": False, "error": "The value must be a JSON object."}, 400)
    with _film_library_lock:
        stored = _read_film_library()
        if key == "library_recent" and isinstance(value, dict):
            value = _merge_library_recent(stored.get(key), value)
        if value is None:
            stored.pop(key, None)
        else:
            stored[key] = value
        saved_at = stored.get("saved_at")
        saved_at = dict(saved_at) if isinstance(saved_at, dict) else {}
        saved_at[key] = time.time()
        stored["saved_at"] = saved_at
        _write_film_library(stored)
        current = stored.get(key)
    return _film_library_response({"success": True, "data": {key: current}, "saved_at": saved_at})


@app.get("/api/dependencies/progress")
def dependency_progress():
    if not IS_FROZEN:
        return jsonify({"status": "ready", "percent": 100, "stage": "Ready", "error": None})
    from bootstrap import dependency_progress as get_progress

    return jsonify(get_progress())


@app.post("/api/dependencies/retry")
def retry_dependency_setup():
    if not IS_FROZEN:
        return jsonify({"success": False, "error": "Dependency setup is only used by the portable app."}), 409
    from bootstrap import start_dependency_setup

    start_dependency_setup(force=True)
    return jsonify({"success": True})


@app.route("/video")
def video_page():
    """Generic video and audio downloader (legacy template)."""
    return render_template(
        "download.html",
        has_ffmpeg=has_ffmpeg(),
        app_scope=_visible_scope(),
        is_frozen=IS_FROZEN,
    )


@app.get("/film")
def film_page():
    """Movies / Series: the Stremio fork embedded in a DowFlow page."""
    from film_service import status as film_status

    try:
        stack = film_status()
    except Exception as exc:
        log.error("[films] status failed: %s", exc, exc_info=True)
        stack = {"ready": False, "url": "", "services": {}}
    return render_template(
        "film.html",
        has_ffmpeg=has_ffmpeg(),
        app_scope=_visible_scope(),
        stack=stack,
    )


@app.get("/anime")
def coming_soon_page():
    """Menu categories that are not available yet."""
    category = request.path.strip("/")
    label, description = COMING_SOON_CATEGORIES.get(
        category, ("Coming soon", "This category will be available in a future update.")
    )
    return render_template(
        "coming_soon.html",
        category=category,
        label=label,
        description=description,
        has_ffmpeg=has_ffmpeg(),
        app_scope=_visible_scope(),
    )


@app.post("/api/music/open")
def open_music_desktop_app():
    """Open DowFlow Music beside this menu when no Electron bridge exists."""
    if is_android():
        return jsonify(
            {
                "success": False,
                "error": "DowFlow Music is a Windows desktop app and is not available on Android.",
            }
        ), 409
    from launcher import launch_music, music_start_error

    try:
        code = launch_music(SOURCE_DIR, attach_to_menu=True)
    except Exception as exc:
        log.warning("Unable to open DowFlow Music: %s", exc)
        return jsonify({"success": False, "error": str(exc)}), 500
    if code != 0:
        return jsonify(
            {
                "success": False,
                "error": music_start_error()
                or "DowFlow Music stopped while starting. Try again.",
            }
        ), 500
    return jsonify({"success": True})


@app.get("/api/films/status")
def films_status():
    """Report which part of the Movies / Series stack is answering."""
    from film_service import status as film_status

    try:
        return jsonify({"success": True, **film_status()})
    except Exception as exc:
        log.error("[films] status failed: %s", exc, exc_info=True)
        return jsonify({"success": False, "error": str(exc)}), 500


@app.post("/api/films/start")
def films_start():
    """Start the Streaming Server, Comet and the Stremio fork if needed."""
    from film_service import ensure_stack

    errors = ensure_stack()
    if errors:
        return jsonify({"success": False, "error": " ".join(errors)}), 409
    return jsonify({"success": True})


# ─────────────────────────────  Music API  ────────────────────────────────────




@app.get("/api/music/library")
def music_library():
    """List the audio files already downloaded into the Music folder."""
    if music is None:
        abort(404)
    try:
        tracks = music.library_tracks()
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409
    except Exception as exc:
        log.error("[music] library failed: %s", exc, exc_info=True)
        return jsonify({"success": False, "error": str(exc)}), 500
    return jsonify({"success": True, "tracks": tracks})


@app.get("/api/music/search")
def music_search():
    """Search YouTube, or inspect a pasted track URL, without downloading."""
    if music is None:
        abort(404)
    query = str(request.args.get("q") or "").strip()
    if not query:
        return jsonify({"success": False, "error": "Type a track, an artist or a link."}), 400
    try:
        limit = int(request.args.get("limit") or 12)
    except (TypeError, ValueError):
        limit = 12
    try:
        results = music.search_tracks(query, limit=limit)
    except Exception as exc:
        log.warning("[music] search failed for %r: %s", query, exc)
        return jsonify({"success": False, "error": str(exc)}), 502
    return jsonify({"success": True, "query": query, "results": results})


@app.route("/api/music/download", methods=["POST"])
def music_download():
    data = request.get_json(silent=True) or {}
    url = str(data.get("url") or "").strip()
    if not url:
        return jsonify({"success": False, "error": "No track selected."}), 400

    audio_format = str(data.get("audio_format") or "mp3")
    if audio_format not in AUDIO_OUTPUT_FORMATS:
        audio_format = "mp3"

    try:
        output_folder = _download_folder()
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409

    # The track is already in the Music folder: never download a second copy.
    existing = music.find_library_track(data.get("title"), data.get("artist"))
    if existing is not None:
        return jsonify(
            {"success": True, "async": False, "existing": True, "track": existing}
        )

    # A click on a track that is still downloading reuses the running job.
    title_key = None
    if data.get("title"):
        title_key = f"title:{music._normalize_text(str(data.get('title')))}"
    now = time.time()
    with _MUSIC_DOWNLOAD_LOCK:
        expired = [
            key
            for key, (_, started_at) in _MUSIC_DOWNLOAD_JOBS.items()
            if now - started_at > _MUSIC_DOWNLOAD_TTL_SECONDS
        ]
        for key in expired:
            _MUSIC_DOWNLOAD_JOBS.pop(key, None)
        for key in (url, title_key):
            if not key:
                continue
            running = _MUSIC_DOWNLOAD_JOBS.get(key)
            if running is None:
                continue
            running_job = get_job(running[0])
            if running_job and running_job.get("status") in {"queued", "running"}:
                return jsonify(
                    {"success": True, "async": True, "job_id": running[0]}
                )

    # The core persists the job and keeps downloading if the window closes;
    # the Music app keeps polling the same /jobs/<id> protocol as before.
    job_id = create_job(url, meta={"kind": "music"})
    try:
        download_core.enqueue(
            [url],
            kind="music",
            label=str(data.get("title") or ""),
            origin="music",
            bridge_job_id=job_id,
            runner=download_core.music_runner,
            options={
                "output_path": str(output_folder),
                "type": "audio",
                "audio_format": audio_format,
                "with_cover": bool(data.get("with_cover", True)),
                "title": data.get("title"),
                "artist": data.get("artist"),
            },
        )
    except Exception as error:
        log.warning("[music] unable to queue the track: %s", error)
        update_job(
            job_id,
            status="failed",
            message=str(error),
            error=str(error),
            finished_at=time.time(),
        )
        return jsonify({"success": False, "error": str(error)}), 500
    with _MUSIC_DOWNLOAD_LOCK:
        _MUSIC_DOWNLOAD_JOBS[url] = (job_id, now)
        if title_key:
            _MUSIC_DOWNLOAD_JOBS[title_key] = (job_id, now)
    return jsonify({"success": True, "async": True, "job_id": job_id})


@app.get("/api/music/folder")
def music_folder_location():
    """Expose the absolute Music folder so the desktop player can sync it."""
    if music is None:
        abort(404)
    try:
        folder = music._music_folder()
        folder.mkdir(parents=True, exist_ok=True)
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409
    return jsonify({"success": True, "path": str(folder)})


@app.get("/api/music/settings")
def music_settings():
    """Return the single download root and the imported cookie exports."""
    folder = get_download_path(required=False)
    return jsonify(
        {
            "success": True,
            "download_root": str(folder) if folder else None,
            "cookies_dir": str(DOWFLOW_COOKIES_DIR),
            "cookies": download_manager.list_imported_cookies(DOWFLOW_COOKIES_DIR),
        }
    )


@app.post("/api/music/cookies/import")
def music_cookies_import():
    """Pick a Netscape cookie export and copy it into DowFlow's cookie folder."""
    initial = (
        DOWFLOW_COOKIES_DIR
        if DOWFLOW_COOKIES_DIR.is_dir()
        else Path.home() / "Downloads"
    )
    try:
        selected = select_cookie_file(str(initial))
    except Exception as exc:
        log.error("[music] Cookie picker failed: %s", exc, exc_info=True)
        return jsonify({"success": False, "error": str(exc)}), 500
    if not selected:
        return jsonify({"success": False, "cancelled": True}), 200
    try:
        imported = download_manager.import_cookie_file(selected, DOWFLOW_COOKIES_DIR)
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    log.success("[music] Cookies imported for %s", ", ".join(imported["domains"]))
    return jsonify({"success": True, **imported})


@app.post("/api/music/cookies/import-path")
def music_cookies_import_path():
    """Import a cookie export picked by the desktop app's native file dialog."""
    data = request.get_json(silent=True) or {}
    source = str(data.get("path") or "").strip()
    if not source:
        return jsonify({"success": False, "error": "Cookie file path is required."}), 400
    try:
        imported = download_manager.import_cookie_file(source, DOWFLOW_COOKIES_DIR)
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    log.success("[music] Cookies imported for %s", ", ".join(imported["domains"]))
    return jsonify({"success": True, **imported})


@app.get("/api/music/cookies")
def music_cookies_list():
    """List the cookie exports already imported into DowFlow."""
    return jsonify(
        {
            "success": True,
            "dir": str(DOWFLOW_COOKIES_DIR),
            "items": download_manager.list_imported_cookies(DOWFLOW_COOKIES_DIR),
        }
    )


@app.post("/api/music/covers")
def music_covers_backfill():
    """Write the cover art missing for tracks already in the Music folder."""
    if music is None:
        abort(404)
    try:
        created = music.ensure_covers()
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409
    return jsonify({"success": True, "created": created})


@app.route("/check-ffmpeg")
def check_ffmpeg():
    return jsonify({"has_ffmpeg": has_ffmpeg()})


@app.get("/api/update/check")
def update_check():
    """Report whether the GitHub release holds a newer Setup for this edition."""
    from updater import check_for_update

    return jsonify({"success": True, **check_for_update(APP_SCOPE)})


@app.post("/api/update/install")
def update_install():
    """Download the newest Setup, start it and let it replace this install."""
    from updater import install_latest

    try:
        result = install_latest(APP_SCOPE)
    except RuntimeError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409
    except Exception as exc:  # network, disk or a corrupted download
        log.error("[update] %s", exc, exc_info=True)
        return jsonify({"success": False, "error": str(exc)}), 502
    log.success("[update] Installing %s", result["version"] or result["name"])
    # Inno Setup replaces the program folder: this process has to go, and the
    # launcher's watchdog follows it instead of holding the port.
    threading.Timer(1.5, lambda: os._exit(0)).start()
    return jsonify({"success": True, **result})


@app.get("/api/download-folder")
def download_folder_status():
    # Reading the status also recreates the folder when the user deleted it.
    folder = get_download_path()
    return jsonify(
        {
            "configured": has_configured_download_path(),
            "path": str(folder) if folder else None,
            "root": str(folder.parent) if folder else None,
            "required": IS_FROZEN and folder is None,
            # Android/Termux has no Tk picker: the Settings page then shows a
            # path field instead of the "Change folder" button.
            "picker": picker_available(),
        }
    )


@app.post("/api/download-folder")
def set_download_folder_path():
    """Save a download root typed by the user (Android/Termux has no Tk picker)."""
    data = request.get_json(silent=True) or {}
    selected = str(data.get("path") or "").strip()
    if not selected:
        return jsonify({"success": False, "error": "A folder path is required."}), 400
    candidate = Path(selected).expanduser()
    if not candidate.is_dir():
        return jsonify(
            {"success": False, "error": "The selected download folder does not exist."}
        ), 400
    try:
        folder = set_download_path(candidate)
    except (OSError, ValueError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify(
        {"success": True, "path": str(folder), "root": str(folder.parent)}
    )


@app.post("/api/download-folder/select")
def choose_download_folder():
    try:
        current = get_download_path(required=False)
        # The picker chooses the root, so it opens on the root folder, not on
        # DowFlow's own subfolder inside it.
        initial = current.parent if current else None
        if initial is None or not initial.is_dir():
            initial = current if current and current.is_dir() else Path.home()
        initial_directory = str(initial)
        selected = select_download_folder(initial_directory)
        if not selected:
            return jsonify({"success": False, "cancelled": True}), 200

        folder = set_download_path(selected)
        if IS_FROZEN:
            from bootstrap import start_dependency_setup
            from utils import clear_ffmpeg_cache

            clear_ffmpeg_cache()
            start_dependency_setup(force=True)
        return jsonify({"success": True, "path": str(folder)})
    except Exception as exc:
        log.error("[download-folder] Could not select folder: %s", exc, exc_info=True)
        return jsonify({"success": False, "error": str(exc)}), 500


@app.post("/api/music/download-root")
def music_download_root():
    """Set the single download root from the desktop music app."""
    data = request.get_json(silent=True) or {}
    selected = str(data.get("path") or "").strip()
    if not selected:
        return jsonify({"success": False, "error": "A folder path is required."}), 400
    try:
        folder = set_download_path(selected)
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "path": str(folder)})


LOCAL_COVER_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")


@app.get("/api/local-thumbnail/<path:name>")
def local_thumbnail_image(name: str):
    """Serve a cover for a file in DowFlow's media folder.

    A sidecar image (``track.jpg``) wins.  Otherwise FFmpeg extracts the
    embedded album art or the first video frame and the result is cached in
    the data folder.  Anything outside the media folder is refused.
    """
    try:
        folder = _download_folder(create=False)
    except DownloadPathNotConfigured:
        abort(404)
    try:
        folder = folder.resolve()
        # Browser-picked files can live in the root itself (for example an old
        # download).  The cover lookup may read there, but no list ever does.
        folders = (folder, folder.parent) if folder.parent != folder else (folder,)
    except OSError:
        abort(404)
    target = None
    for candidate_folder in folders:
        try:
            candidate = (candidate_folder / name).resolve()
        except (OSError, ValueError):
            continue
        if candidate.parent == candidate_folder and candidate.is_file():
            target = candidate
            break
    if target is None:
        abort(404)
    for extension in LOCAL_COVER_EXTENSIONS:
        sidecar = target.with_suffix(extension)
        if sidecar.is_file():
            return send_from_directory(sidecar.parent, sidecar.name, max_age=86400)
    if target.suffix.lower() in LOCAL_COVER_EXTENSIONS:
        return send_from_directory(target.parent, target.name, max_age=86400)
    cached = local_thumbnail(target, get_data_root() / "thumbnails")
    if cached is None:
        abort(404)
    return send_from_directory(cached.parent, cached.name, max_age=86400)


@app.get("/api/local-videos")
def local_videos():
    try:
        folder = _download_folder(create=False)
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409

    items = []
    # Every file lives directly in the download root: there are no per-domain
    # or per-series subfolders to scan.
    try:
        files = list(folder.iterdir())
    except OSError:
        files = []

    for path in files:
        if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        relative = path.name
        items.append(
                {
                    "filename": path.name,
                    "relative_path": relative,
                    "file_url": f"/media/{quote(relative, safe='/')}",
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                }
            )
    items.sort(key=lambda item: item["modified"], reverse=True)
    return jsonify({"success": True, "items": items})


@app.get("/api/stats")
def stats_api():
    """Return aggregate download metrics and recent strategy usage."""
    try:
        return jsonify({"success": True, **download_stats()})
    except Exception as e:
        log.error("[stats] %s", e, exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.get("/stats")
def stats_page():
    return render_template("stats.html", has_ffmpeg=has_ffmpeg())


@app.get("/settings")
def settings_page():
    """Global settings shared by Video, Music and the rest of DowFlow."""
    return render_template(
        "settings.html",
        has_ffmpeg=has_ffmpeg(),
        is_frozen=IS_FROZEN,
    )


@app.route("/jobs", methods=["GET"])
def jobs_list():
    return jsonify({"success": True, "jobs": list_jobs(limit=50)})


@app.route("/jobs/<job_id>", methods=["GET"])
def jobs_status(job_id: str):
    job = get_job(job_id)
    if job is None:
        return jsonify({"success": False, "error": "Job not found."}), 404
    return jsonify({"success": True, "job": job})


@app.post("/jobs/<job_id>/cancel")
def jobs_cancel(job_id: str):
    """Stop a queued or running /download-async job."""
    if get_job(job_id) is None:
        return jsonify({"success": False, "error": "Job not found."}), 404
    changed = cancel_download_job(job_id)
    return jsonify({"success": True, "changed": bool(changed), "job": get_job(job_id)})


@app.route("/download-async", methods=["POST"])
def download_async():
    """Start a download in the background and return its job ID."""
    try:
        data = request.get_json() or {}
        source_value = (data.get("url") or "").strip().replace("\n", "").replace("\r", "")
        if not source_value:
            return jsonify({"success": False, "error": "URL is required."}), 400

        if not is_http_url(source_value):
            return jsonify({"success": False, "error": "A valid URL is required."}), 400

        download_type = data.get("type", "video")
        quality = data.get("quality", "best")
        video_format = data.get("video_format", "mp4")
        audio_format = data.get("audio_format", "mp3")
        language = data.get("language") or None
        if isinstance(language, str):
            language = language.strip() or None
        write_subtitles = bool(data.get("write_subtitles", False))
        adaptive_quality = bool(data.get("adaptive_quality", True))
        # The Movies / Series page asks for an interruptible transfer so its
        # Cancel button can stop the bytes through the progress hook.
        interruptible = bool(data.get("interruptible", False))

        job_id = start_download_job(
            download_media,
            source_value,
            output_path=str(_download_folder()),
            download_type=download_type,
            quality=quality,
            video_format=video_format,
            audio_format=audio_format,
            language=language,
            write_subtitles=write_subtitles,
            adaptive_quality=adaptive_quality,
            interruptible=interruptible,
        )
        log.info("[download-async] job=%s url=%s", job_id, source_value[:120])
        return jsonify({"success": True, "async": True, "job_id": job_id})
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409
    except Exception as e:
        log.error("[download-async] %s", e, exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


# ─────────────────────  Unified download queue  ──────────────────────────────
# One queue serves Video and Music; Movies / Series keeps its own Stremio
# torrent engine.  The page may be closed at any time: the job lives in SQLite
# and keeps running on the server.

_QUEUE_OPTION_KEYS = (
    "type",
    "quality",
    "video_format",
    "audio_format",
    "language",
    "write_subtitles",
    "adaptive_quality",
    "parallel",
    "retries",
    "ratelimit",
    "start_paused",
)


def _queue_options(payload: dict) -> dict:
    """Keep only the options the core understands, with sane types."""
    options: dict = {key: payload[key] for key in _QUEUE_OPTION_KEYS if key in payload}
    options["output_path"] = str(_download_folder())
    for flag in ("write_subtitles", "adaptive_quality", "start_paused"):
        if flag in options:
            options[flag] = bool(options[flag])
    limit = options.get("ratelimit")
    if limit in (None, "", 0, "0"):
        options.pop("ratelimit", None)
    else:
        try:
            value = max(0, int(float(limit)))
        except (TypeError, ValueError):
            value = 0
        if value:
            options["ratelimit"] = value
        else:
            options.pop("ratelimit", None)
    return options


@app.post("/api/download-queue")
def download_queue_enqueue():
    """Queue one URL or a whole list, and return the job immediately."""
    try:
        payload = request.get_json(silent=True) or {}
        urls = payload.get("urls")
        if not urls:
            single = str(payload.get("url") or "").strip()
            urls = [single] if single else []
        if isinstance(urls, str):
            urls = [urls]
        options = _queue_options(payload)
        start_paused = bool(options.pop("start_paused", False))
        job = download_core.enqueue(
            urls,
            kind=str(payload.get("kind") or "video"),
            options=options,
            label=str(payload.get("label") or ""),
            origin=str(payload.get("origin") or "video"),
            start_paused=start_paused,
        )
        log.info(
            "[queue] job=%s items=%s parallel=%s origin=%s",
            job.get("id"),
            (job.get("counts") or {}).get("total"),
            job.get("parallel"),
            job.get("origin"),
        )
        return jsonify({"success": True, "job": job})
    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409
    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400
    except Exception as error:
        log.error("[queue] enqueue failed: %s", error, exc_info=True)
        return jsonify({"success": False, "error": str(error)}), 500


@app.get("/api/download-queue")
def download_queue_index():
    """List recent jobs (summaries), newest first."""
    try:
        limit = int(request.args.get("limit", "20"))
    except ValueError:
        limit = 20
    active_only = str(request.args.get("active", "0")).lower() in {"1", "true", "yes"}
    # The Video page asks for kind=video so a Music track in the shared queue
    # never shows up there as a playlist.
    kind = str(request.args.get("kind") or "").strip() or None
    jobs = download_core.list_jobs(limit=limit, kind=kind, active_only=active_only)
    return jsonify(
        {
            "success": True,
            "jobs": jobs,
            "parallel": download_core.parallel_limit(),
        }
    )


@app.get("/api/download-queue/<job_id>")
def download_queue_job(job_id: str):
    job = download_core.job_detail(job_id)
    if job is None:
        return jsonify({"success": False, "error": "Job not found."}), 404
    return jsonify({"success": True, "job": job})


@app.post("/api/download-queue/<job_id>/append")
def download_queue_append(job_id: str):
    """Add more URLs to an existing playlist and return the updated job."""
    payload = request.get_json(silent=True) or {}
    urls = payload.get("urls")
    if not urls:
        single = str(payload.get("url") or "").strip()
        urls = [single] if single else []
    try:
        result = download_core.append_items(job_id, urls)
    except KeyError:
        return jsonify({"success": False, "error": "Job not found."}), 404
    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400
    except Exception as error:
        log.error("[queue] append failed: %s", error, exc_info=True)
        return jsonify({"success": False, "error": str(error)}), 500
    log.info("[queue] job=%s appended=%s", job_id, result.get("added", 0))
    return jsonify({"success": True, **result})


@app.post("/api/download-queue/<job_id>/local")
def download_queue_add_local(job_id: str):
    """Add files already in the download folder to the playlist.

    The file list is checked against the server's own folder, not trusted from
    the page.  The item is then stored in the job, so it stays in the playlist
    after a browser or port change instead of living in localStorage.
    """
    payload = request.get_json(silent=True) or {}
    paths = payload.get("paths")
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, list) or not paths:
        return jsonify(
            {"success": False, "error": "Choose at least one downloaded video."}
        ), 400
    try:
        folder = _download_folder(create=False)
    except DownloadPathNotConfigured:
        return jsonify(
            {"success": False, "error": "Choose a download folder first."}
        ), 409
    files: list[dict[str, str]] = []
    skipped: list[str] = []
    for raw in paths:
        relative = str(raw or "").strip()
        candidate = Path(relative)
        if (
            not relative
            or candidate.name != relative
            or candidate.suffix.lower() not in VIDEO_EXTENSIONS
        ):
            skipped.append(relative)
            continue
        path = folder / relative
        if not path.is_file():
            skipped.append(relative)
            continue
        files.append(
            {"relative_path": relative, "title": relative, "file_path": str(path)}
        )
    if not files:
        return jsonify(
            {"success": False, "error": "No downloaded video to add."}
        ), 400
    try:
        result = download_core.add_local_items(job_id, files)
    except KeyError:
        return jsonify({"success": False, "error": "Job not found."}), 404
    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400
    except Exception as error:
        log.error("[queue] local add failed: %s", error, exc_info=True)
        return jsonify({"success": False, "error": str(error)}), 500
    log.info("[queue] job=%s added %s local file(s)", job_id, result.get("added", 0))
    return jsonify({"success": True, "skipped": skipped, **result})


@app.post("/api/download-queue/<job_id>/dismiss")
def download_queue_dismiss(job_id: str):
    """Hide a finished playlist so a reload or another browser keeps it hidden."""
    job = download_core.job_summary(job_id)
    if job is None:
        return jsonify({"success": False, "error": "Job not found."}), 404
    changed = download_core.dismiss_job(job_id)
    return jsonify({"success": True, "changed": bool(changed)})


@app.post("/api/download-queue/<job_id>/<action>")
def download_queue_action(job_id: str, action: str):
    """Pause, resume, cancel or retry a queued job."""
    if action == "pause":
        changed = download_core.pause_job(job_id)
    elif action == "resume":
        changed = download_core.resume_job(job_id)
    elif action == "cancel":
        changed = download_core.cancel_job(job_id)
    elif action == "retry":
        changed = download_core.retry_failed(job_id) > 0
    else:
        return jsonify({"success": False, "error": "Unknown action."}), 400
    job = download_core.job_detail(job_id)
    if job is None:
        return jsonify({"success": False, "error": "Job not found."}), 404
    return jsonify({"success": True, "changed": bool(changed), "job": job})


@app.route("/media/<path:filename>")
def serve_media(filename: str):
    try:
        folder = _download_folder()
    except DownloadPathNotConfigured:
        abort(409)
    return send_from_directory(folder, filename, as_attachment=False)


@app.route("/url-options", methods=["POST"])
def url_options():
    """Return the options profile for the first URL (multi-site support)."""
    try:
        data = request.get_json() or {}
        url = (data.get("url") or "").strip()
        log.info("[url-options] url=%s", url or "(vide)")
        if not url:
            return jsonify({"success": False, "error": "URL is required."}), 400
        from url_expanders import options_payload
        payload = options_payload(url)
        log.info(
            "[url-options] site=%s available=%s options=%d",
            payload.get("site_id"),
            payload.get("available"),
            len(payload.get("options") or []),
        )
        return jsonify(payload)
    except Exception as e:
        log.error("[url-options] ERROR: %s", e, exc_info=True)
        return jsonify({"success": False, "error": f"System error: {e}"}), 500


@app.route("/expand-url", methods=["POST"])
def expand_url_route():
    """Expand a source URL into a list of URLs using the site's options."""
    try:
        data = request.get_json() or {}
        url = (data.get("url") or "").strip()
        if not url:
            return jsonify({"success": False, "error": "URL is required."}), 400
        options = data.get("options") or {}
        # Backward compatibility with older clients.
        if "current_only" in data and "scope" not in options:
            options["scope"] = "season" if data.get("current_only") else "all"
            options["current_only"] = bool(data.get("current_only"))

        log.info("[expand-url] url=%s options=%s", url, options)
        from url_expanders import expand_url
        result = expand_url(url, options)
        status = 200 if result.success else 400
        log.info(
            "[expand-url] success=%s site=%s count=%s error=%s",
            result.success,
            result.site_id,
            result.count or len(result.urls),
            result.error,
        )
        return jsonify(result.to_dict()), status
    except Exception as e:
        log.error("[expand-url] ERROR: %s", e, exc_info=True)
        return jsonify({"success": False, "error": f"System error: {e}"}), 500


@app.route("/download", methods=["POST"])
def download():
    try:
        data = request.get_json() or {}
        # Remove accidental newlines from the URL.
        source_value = data.get("url", "").strip().replace("\n", "").replace("\r", "")
        download_type = data.get("type", "video")
        quality = data.get("quality", "best")
        video_format = data.get("video_format", "mp4")
        audio_format = data.get("audio_format", "mp3")
        language = data.get("language") or None
        if isinstance(language, str):
            language = language.strip() or None
        write_subtitles = bool(data.get("write_subtitles", False))
        adaptive_quality = bool(data.get("adaptive_quality", True))
        log.info(
            "[download] type=%s quality=%s vfmt=%s afmt=%s lang=%s adaptive=%s url=%s",
            download_type, quality, video_format, audio_format,
            language or "(auto)", adaptive_quality, source_value[:150] if source_value else "(empty)",
        )

        if not source_value:
            return jsonify({"success": False, "error": "Enter a URL or choose a local video."}), 400

        if not is_http_url(source_value):
            return jsonify({"success": False, "error": "A valid URL is required."}), 400

        result = download_media(
            source_value,
            output_path=str(_download_folder()),
            download_type=download_type,
            quality=quality,
            video_format=video_format,
            audio_format=audio_format,
            language=language,
            write_subtitles=write_subtitles,
            adaptive_quality=adaptive_quality,
        )

        filename = result.get("filename")
        relative_path = result.get("relative_path") or filename
        
        if result.get("skipped"):
            reason = result.get("reason")
            if reason == "already_exists":
                reason_msg = "Already downloaded."
            elif reason == "page_blocked":
                reason_msg = "Page blocked by the remote server."
            else:
                reason_msg = "Not found or unavailable."
            return jsonify({
                "success": True,
                "skipped": True,
                "reason": reason,
                "message": f"Episode skipped: {reason_msg}",
                "filename": filename,
                "source_label": source_value
            })

        if not filename:
            return jsonify({"success": False, "error": result.get("error", "Downloaded file could not be found.")}), 500

        from urllib.parse import urlparse

        domain = urlparse(source_value).netloc.replace("www.", "") or "remote"
        previewable = Path(filename).suffix.lower() in PREVIEWABLE_EXTENSIONS
        payload = {
            "success": True,
            "message": f"Downloaded from {domain}: {filename}",
            "filename": filename,
            "file_url": f"/media/{relative_path}",
            "source_type": domain,
            "source_label": source_value,
            "previewable": previewable,
            "storage_folder": result.get("folder"),
        }

        if download_type == "audio":
            payload["message"] = f"Audio downloaded: {filename}"
        elif not previewable:
            payload["message"] = f"Downloaded: {filename} (browser preview is not supported)"

        return jsonify(payload)

    except DownloadPathNotConfigured:
        return jsonify({"success": False, "error": "Choose a download folder first."}), 409
    except Exception as e:
        error_msg = str(e).strip() or type(e).__name__
        log.error("[download] Failed: %s", error_msg, exc_info=True)
        if "ffmpeg" in error_msg.lower() or "ffprobe" in error_msg.lower():
            return jsonify(
                {
                    "success": False,
                    "error": "FFmpeg is required but not installed. Install FFmpeg to continue.",
                    "is_ffmpeg_error": True,
                }
            ), 500
        return jsonify({"success": False, "error": f"Download failed: {error_msg}"}), 500


def _start_network_detection() -> None:
    """Measure network speed without blocking Flask startup."""
    def worker() -> None:
        try:
            from playlist import _measure_network_speed_mbps, detect_connection_tier

            log.info("Measuring network speed in background...")
            speed = _measure_network_speed_mbps()
            if speed > 0:
                log.success("Network speed detected: %.2f Mbps", speed)
            else:
                log.warning("Network speed unavailable (check your connection).")
            detect_connection_tier(speed)
        except Exception as exc:
            log.debug("Network detection skipped: %s", exc, exc_info=True)

    threading.Thread(target=worker, name="dowflow-network-detection", daemon=True).start()


# ── Parent watchdog ────────────────────────────────────────────────────
# ``launcher.py`` spawns this server from its console. If that console closes
# or the launcher crashes, the server would keep the port forever: without a
# watchdog every launch left one more Flask server on 5001, 5002, ... forever.
_WATCHDOG_POLL_SECONDS = 1.0


def _watchdog_parent_ids() -> list[int]:
    """Process ids whose death must stop this server."""
    return parent_watchdog.parent_ids()


def _start_parent_watchdog() -> None:
    """Exit as soon as the process that launched DowFlow disappears."""
    parents = _watchdog_parent_ids()
    if not parents:
        return

    def stop(reason: str) -> None:
        log.info("Stopping the server: %s", reason)

        # The Movies / Series services belong to this server: they must not
        # survive a launcher that was closed with the console window.  A
        # service that never answers must not keep this server alive either.
        def cleanup() -> None:
            try:
                from film_service import stop_services

                stop_services(timeout=5.0)
            except Exception as exc:
                log.warning("Movies / Series services were not stopped: %s", exc)

        parent_watchdog.run_cleanup_with_fallback(cleanup, timeout=5.0)
        # Skip interpreter teardown so waitress threads cannot hold the port.
        os._exit(0)

    def watch() -> None:
        pid = parent_watchdog.wait_for_parent_exit(
            parents, _WATCHDOG_POLL_SECONDS
        )
        if pid is not None:
            stop(f"process {pid} exited")

    threading.Thread(
        target=watch, name="dowflow-parent-watchdog", daemon=True
    ).start()


def run_server() -> None:
    # Windows kills the servers this process starts when it stops, however it
    # stops; an attached Electron shell also relies on it.
    parent_watchdog.contain_process_tree()
    # Start the queue before anything serves requests.  Lists left unfinished
    # by the previous run are closed and hidden; finished lists stay visible.
    download_core.start()

    # The frozen backend may be started directly in either mode.  Verify the
    # bundled native tools before serving a page that needs them; the setup
    # thread publishes its progress through /api/dependencies/progress.
    if getattr(sys, "frozen", False):
        from bootstrap import start_dependency_setup

        start_dependency_setup()
    if os.environ.get("DOWFLOW_LOCAL_SERVER", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        from dowflow_local_server import run as run_local_server

        port = int(os.environ.get("DOWFLOW_LOCAL_SERVER_PORT", "8765"))
        os.environ.setdefault("DOWFLOW_CENTRAL_MODE", "1")
        os.environ.setdefault(
            "DOWFLOW_STREMIO_PUBLIC_URL", f"http://127.0.0.1:{port}/stremio"
        )
        run_local_server(port=port)
        return

    from logger import banner
    banner(log, "DowFlow — Multi-Site Media Downloader")
    # A previous launch that was killed cannot clean up after itself: drop the
    # services it recorded instead of leaving them on their ports forever.
    try:
        from film_service import stop_services

        stop_services(timeout=5.0)
    except Exception as exc:
        log.warning("Stale Movies / Series services were not cleaned: %s", exc)
    _start_parent_watchdog()

    def stop_console_services() -> None:
        try:
            from film_service import stop_services

            stop_services(timeout=5.0)
        except Exception as exc:
            log.warning("Movies / Series services were not stopped: %s", exc)

    parent_watchdog.install_console_shutdown(stop_console_services)

    _start_network_detection()

    configured_host = os.environ.get("DOWFLOW_HOST", "127.0.0.1")
    configured_port = int(os.environ.get("DOWFLOW_PORT", "5001"))
    log.success("Server started at http://%s:%d", configured_host, configured_port)
    if DEBUG_MODE:
        log.info("DEBUG: historique=/history  jobs=/jobs  async=/download-async")
    log.info("Press Ctrl+C to stop")
    host = os.environ.get("DOWFLOW_HOST", "127.0.0.1")
    if getattr(sys, "frozen", False):
        from waitress import serve

        serve(app, host=host, port=configured_port, threads=8)
    else:
        app.run(
            debug=DEBUG_MODE,
            host=host,
            port=configured_port,
            use_reloader=False,
            threaded=True,
        )


if __name__ == "__main__":
    run_server()
