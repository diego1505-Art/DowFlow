import gzip
import os
import threading
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask,
    abort,
    jsonify,
    render_template,
    request,
    send_from_directory,
)

import download_core
import parent_watchdog
from config import (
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
from jobs import cancel_job as cancel_download_job
from jobs import get_job, list_jobs, start_download_job
from logger import get_logger
from platform_support import is_android
from playlist import download_media
from utils import has_ffmpeg, is_http_url, local_thumbnail

log = get_logger("app")
_APP_BUILD_ID = get_runtime_build_id()

app = Flask(
    __name__,
    template_folder=str(SOURCE_DIR / "templates"),
    static_folder=str(SOURCE_DIR / "static"),
)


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
    """Keep the loopback pages embeddable only by the DowFlow app itself."""
    if response.mimetype == "text/html":
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return response


def _download_folder(*, create: bool = True) -> Path:
    folder = get_download_path(required=create)
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


# Categories not available yet in the main menu
COMING_SOON_CATEGORIES: dict[str, tuple[str, str]] = {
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
    """Main menu of the Android edition."""
    return render_template(
        "menu.html",
        has_ffmpeg=has_ffmpeg(),
    )


@app.get("/api/status")
def application_status():
    """Health check for the Android app."""
    return jsonify({
        "ready": True,
        "service": "DowFlow",
        "platform": "android" if is_android() else "linux",
        "build_id": _APP_BUILD_ID,
        "pid": os.getpid(),
        "ffmpeg": has_ffmpeg(),
    })


@app.route("/video")
def video_page():
    """Generic video and audio downloader (legacy template)."""
    return render_template(
        "download.html",
        has_ffmpeg=has_ffmpeg(),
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
    )


@app.route("/check-ffmpeg")
def check_ffmpeg():
    return jsonify({"has_ffmpeg": has_ffmpeg()})


@app.get("/api/download-folder")
def download_folder_status():
    # Reading the status also recreates the folder when the user deleted it.
    folder = get_download_path()
    return jsonify(
        {
            "configured": has_configured_download_path(),
            "path": str(folder) if folder else None,
            "root": str(folder.parent) if folder else None,
            "required": False,
            # Android has no native folder picker: Settings always shows the
            # path field instead of a picker button.
            "picker": False,
        }
    )


@app.post("/api/download-folder")
def set_download_folder_path():
    """Save the download root typed in Settings (Android has no Tk picker)."""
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
# The persistent queue serves every Video download.  The page may be closed
# at any time: the job lives in SQLite and keeps running on the server.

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
# During development ``python app.py`` runs this server in a console.  If that
# console closes or crashes, the server must not keep port 8765 forever.
_WATCHDOG_POLL_SECONDS = 1.0


def _start_parent_watchdog() -> None:
    """Exit as soon as the process that launched DowFlow disappears."""
    parents = parent_watchdog.parent_ids()
    if not parents:
        return

    def watch() -> None:
        pid = parent_watchdog.wait_for_parent_exit(parents, _WATCHDOG_POLL_SECONDS)
        if pid is not None:
            log.info("Stopping the server: process %s exited", pid)
            os._exit(0)

    threading.Thread(
        target=watch, name="dowflow-parent-watchdog", daemon=True
    ).start()


def run_embedded() -> None:
    """Start DowFlow inside the Android app (background thread)."""
    download_core.start()
    _start_network_detection()

    host = os.environ.get("DOWFLOW_HOST", "127.0.0.1")
    port = int(os.environ.get("DOWFLOW_PORT", "8765"))
    log.success("Server started at http://%s:%d", host, port)
    from waitress import serve

    serve(app, host=host, port=port, threads=8)


def run_server() -> None:
    """Serve DowFlow on 127.0.0.1:8765 with Waitress (development)."""
    download_core.start()
    from logger import banner

    banner(log, "DowFlow Android — Media Downloader")
    parent_watchdog.install_console_shutdown(
        lambda: log.info("DowFlow console closed; stopping DowFlow.")
    )
    _start_parent_watchdog()
    _start_network_detection()

    host = os.environ.get("DOWFLOW_HOST", "127.0.0.1")
    port = int(os.environ.get("DOWFLOW_PORT", "8765"))
    log.success("Server started at http://%s:%d", host, port)
    log.info("Press Ctrl+C to stop")
    from waitress import serve

    try:
        serve(app, host=host, port=port, threads=8)
    except KeyboardInterrupt:
        log.info("Server stopped by user")

if __name__ == "__main__":
    run_server()
