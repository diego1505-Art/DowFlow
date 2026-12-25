"""
DowFlow — Music service for the DowFlow Music (Liner) app.

Download audio (MP3/FLAC, etc.) from YouTube via yt-dlp, list the downloaded
tracks, and automatically fetch album artwork (public Deezer API, falling back
to the YouTube thumbnail).
"""
from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

import download_manager
from config import AUDIO_EXTENSIONS, get_download_path
from logger import get_logger
from music_dataset import get_dataset
from utils import is_http_url, yt_dlp_runtime_options

log = get_logger("music")

# Music owns a subfolder of DowFlow's download folder so videos and other
# downloads never show up in the Music library.  Tests and the desktop player
# can still override the folder directly.
MUSIC_SUBFOLDER = "Musique"
MUSIC_FOLDER: Path | None = None


def _music_folder() -> Path:
    if MUSIC_FOLDER is not None:
        return MUSIC_FOLDER
    folder = get_download_path() / MUSIC_SUBFOLDER
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return folder


def _music_media_url(folder: Path, name: str) -> str:
    """Return the /media/ URL of a file stored in the Music folder."""
    root = get_download_path(required=False)
    if root is not None:
        try:
            relative = (folder / name).resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            pass
        else:
            return f"/media/{quote(relative.as_posix(), safe='/')}"
    return f"/media/{quote(name)}"


COVER_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
# DowFlow Music (Liner) also imports single video downloads (mp4/m4v) and
# webm files as local tracks, so their artwork has to be filled in too.
TRACK_MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | {".mp4", ".m4v", ".webm"}
_FORMAT_SUFFIX_RE = re.compile(r"\.f\d+$", re.IGNORECASE)
DEEZER_SEARCH_URL = "https://api.deezer.com/search"
_LIBRARY_PROMO_SUFFIX = re.compile(
    r"[-_\s]*(?:official[-_\s]+(?:music[-_\s]+)?video|official[-_\s]+audio|"
    r"lyrics?(?:[-_\s]+video)?|lyric[-_\s]+video|music[-_\s]+video|audio)$",
    re.IGNORECASE,
)

# Queries used to build the "Popular music" list (without a dataset).
_POPULAR_QUERIES = (
    "Top hits 2026",
    "popular music 2026",
    "Top 50 France 2026",
    "best songs 2026",
)
_POPULAR_TTL_SECONDS = 1800.0
_popular_cache: tuple[float, list[dict[str, Any]]] | None = None


# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _thumb_for(video_id: str) -> str:
    """Return the standard YouTube thumbnail for a video ID."""
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def _video_id_from_url(url: str) -> str | None:
    """Extract a YouTube video ID from a watch, youtu.be, or Shorts URL."""
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    host = (parsed.netloc or "").lower().replace("www.", "")
    if "youtu.be" in host:
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate or None
    if "youtube.com" in host:
        if parsed.path.startswith("/watch"):
            from urllib.parse import parse_qs
            values = parse_qs(parsed.query).get("v")
            return values[0] if values else None
        for marker in ("/shorts/", "/embed/", "/v/"):
            if marker in parsed.path:
                return parsed.path.split(marker, 1)[1].split("/")[0] or None
    return None


def _music_track_payload(folder: Path, path: Path, artist: str, title: str) -> dict[str, Any]:
    """Describe an audio file served through /media/ with its optional cover."""
    cover_name = None
    for ext in COVER_EXTENSIONS:
        candidate = folder / f"{path.stem}{ext}"
        if candidate.is_file():
            cover_name = candidate.name
            break
    return {
        "filename": path.name,
        "title": title or path.stem,
        "artist": artist,
        "audio_url": _music_media_url(folder, path.name),
        "cover_url": (
            _music_media_url(folder, cover_name) if cover_name else None
        ),
    }


def _library_track_metadata(stem: str) -> tuple[str, str, str]:
    """Clean a YouTube filename and produce a stable artist/title key."""
    raw_artist = ""
    raw_title = stem.strip()
    if "---" in raw_title:
        raw_artist, raw_title = raw_title.split("---", 1)
        raw_artist = re.sub(r"[-_]+", " ", raw_artist).strip()

    raw_title = _LIBRARY_PROMO_SUFFIX.sub("", raw_title).strip(" -_[]()")
    title = re.sub(r"[-_]+", " ", raw_title).strip()
    normalized = unicodedata.normalize(
        "NFKD", f"{raw_artist} {title}"
    ).encode("ascii", "ignore").decode("ascii").lower()
    key = re.sub(r"[^a-z0-9]+", " ", normalized).strip()
    return raw_artist, title, key


# ─────────────────────────────────────────────────────────────────────────────
#  Search / popular tracks
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
#  Album artwork
# ─────────────────────────────────────────────────────────────────────────────

def fetch_cover_url(artist: str | None, title: str | None) -> str | None:
    """Get the cover URL from the Deezer API (no key required), or return None."""
    dataset = get_dataset()
    if dataset is not None and dataset.available():
        try:
            url = dataset.cover_url(artist or "", title or "")
            if url:
                return url
        except Exception:
            pass

    title = (title or "").strip()
    if not title:
        return None

    artist = (artist or "").strip()
    query = " ".join(part for part in (title, artist) if part)
    try:
        response = requests.get(
            DEEZER_SEARCH_URL, params={"q": query, "limit": 1}, timeout=10
        )
        response.raise_for_status()
        items = response.json().get("data") or []
        if items:
            album = items[0].get("album") or {}
            return (
                album.get("cover_xl")
                or album.get("cover_big")
                or album.get("cover_medium")
            )
    except Exception as exc:
        log.debug("[music] Deezer unavailable for '%s': %s", title, exc)
    return None


_COVER_CACHE: dict[tuple[str, str], tuple[float, str | None]] = {}
_COVER_TTL_SECONDS = 600.0


def _normalize_text(value: str) -> str:
    """Fold a title so "poster boy" and "poster-boy" compare equal."""
    folded = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", folded.lower()).strip()


def _save_cover_image(media_path: str, cover_url: str | None, video_id: str | None) -> str | None:
    """Save the cover beside the audio file, falling back to a YouTube thumbnail."""
    candidates = [cover_url] if cover_url else []
    if video_id:
        candidates.append(f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg")
        candidates.append(f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg")
        candidates.append(_thumb_for(video_id))

    target = os.path.splitext(media_path)[0] + ".jpg"
    # The player syncs the folder while the artwork is written: use a temporary
    # name it ignores, then swap the complete file into place.
    temporary = target + ".part"
    for url in candidates:
        if not url:
            continue
        try:
            response = requests.get(url, timeout=15)
            response.raise_for_status()
            content = response.content
            if not content or content.lstrip()[:1] == b"<":
                continue
            with open(temporary, "wb") as handle:
                handle.write(content)
            os.replace(temporary, target)
            return target
        except Exception as exc:
            log.debug("[music] Cover art unavailable (%s): %s", url[:60], exc)
            try:
                os.remove(temporary)
            except OSError:
                pass
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Download
# ─────────────────────────────────────────────────────────────────────────────

def download_music_track(
    url: str,
    output_path: str | None = None,
    audio_format: str = "mp3",
    with_cover: bool = True,
    title: str | None = None,
    artist: str | None = None,
    progress_hook=None,
) -> dict[str, Any]:
    """Download a track as audio (with optional cover) into the Music folder."""
    from playlist import download_media

    if output_path:
        root_output = Path(output_path)
        music_output = root_output / MUSIC_SUBFOLDER
        try:
            music_output.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    else:
        music_output = _music_folder()
        root_output = music_output.parent
    result = download_media(
        url,
        output_path=str(music_output),
        download_type="audio",
        audio_format=audio_format,
        progress_hook=progress_hook,
    )

    filepath = result.get("filepath")
    video_id = _video_id_from_url(url)
    cover_source = None

    if filepath and os.path.isfile(filepath):
        download_manager.record_download(
            url,
            title or result.get("title"),
            artist,
            filepath,
            root=music_output,
        )
        if with_cover:
            # The YouTube thumbnail is immediate. Only fall back to Deezer for
            # non-YouTube URLs (or when the thumbnail is unavailable): waiting
            # on a 10-second Deezer request made finished downloads look stuck.
            cover_path = _save_cover_image(filepath, None, video_id)
            if not cover_path:
                cover_source = fetch_cover_url(artist, title or result.get("title"))
                if cover_source:
                    result["cover_url"] = cover_source
                    cover_path = _save_cover_image(filepath, cover_source, None)
            if cover_path:
                cover_relative = os.path.relpath(cover_path, root_output).replace("\\", "/")
                result["cover_path"] = cover_path
                result["cover_url"] = f"/media/{cover_relative}"
        elif not result.get("cover_path"):
            cover_source = fetch_cover_url(artist, title or result.get("title"))
            if cover_source:
                result["cover_path"] = cover_source

    return result


def find_library_track(title: str | None, artist: str | None = None) -> dict[str, Any] | None:
    """Return the track already stored in the Music folder, if there is one.

    Used to avoid downloading the same song twice when it is requested again.
    """
    wanted_title = _normalize_text(title or "")
    if not wanted_title:
        return None
    wanted_artist = _normalize_text(artist or "")
    folder = _music_folder()

    def artist_matches(candidate: str) -> bool:
        normalized = _normalize_text(candidate)
        if not wanted_artist or not normalized:
            return True
        return wanted_artist in normalized or normalized in wanted_artist

    # Indexed downloads first: they carry the original artist/title metadata.
    for entry in download_manager.present_entries(folder):
        path = Path(entry["path"])
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        if _normalize_text(entry["title"] or path.stem) != wanted_title:
            continue
        if not artist_matches(entry["artist"]):
            continue
        return _music_track_payload(folder, path, entry["artist"], entry["title"])

    # Files downloaded before the index existed, or copied by hand.
    try:
        entries = list(folder.iterdir())
    except OSError:
        return None
    for path in entries:
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        file_artist, file_title, _ = _library_track_metadata(path.stem)
        if _normalize_text(file_title or path.stem) != wanted_title:
            continue
        if not artist_matches(file_artist):
            continue
        return _music_track_payload(folder, path, file_artist, file_title)
    return None


def _download_source_urls(folder: Path) -> dict[str, str]:
    """Map file names in the Music folder to the URL they came from.

    Two places keep that link: the Music index for tracks downloaded through
    the Music page, and the download history for every finished download
    (single videos include the tracks saved as mp4/m4v).
    """
    urls: dict[str, str] = {}

    def remember(raw_path: str | os.PathLike[str], raw_url: str | None) -> None:
        name = Path(str(raw_path)).name.casefold()
        url = (raw_url or "").strip()
        if name and url and name not in urls:
            urls[name] = url

    try:
        for entry in download_manager.present_entries(folder):
            remember(str(entry.get("path") or ""), entry.get("url"))
    except Exception as exc:
        log.debug("[music] Music index unavailable: %s", exc)

    try:
        import database

        db_path = Path(database.DB_PATH)
        if db_path.is_file():
            with closing(sqlite3.connect(str(db_path), timeout=5)) as connection:
                query = (
                    "SELECT file_path, url FROM downloads "
                    "WHERE status = 'success' AND file_path IS NOT NULL "
                    "AND file_path <> '' AND url IS NOT NULL AND url <> '' "
                    "ORDER BY started_at DESC, id DESC"
                )
                with closing(connection.execute(query)) as cursor:
                    rows = cursor.fetchall()
            for file_path, url in rows:
                remember(file_path, url)
    except Exception as exc:
        log.debug("[music] Download history unavailable: %s", exc)
    return urls


def _cover_search_title(stem: str) -> str:
    """Readable search query for a downloaded file name."""
    artist, title, _ = _library_track_metadata(stem)
    title = _FORMAT_SUFFIX_RE.sub("", title).strip(" -_")
    return " ".join(part for part in (artist.strip(), title) if part) or stem


def _youtube_search_video_id(query: str) -> str | None:
    """Find the YouTube video that matches a downloaded track title."""
    query = (query or "").strip()
    if not query:
        return None
    try:
        results = search_tracks(query, limit=1)
    except Exception as exc:
        log.debug("[music] YouTube cover search failed for '%s': %s", query, exc)
        return None
    if not results:
        return None
    video_id = str(results[0].get("id") or "").strip()
    if video_id:
        return video_id
    match = re.search(r"/vi/([A-Za-z0-9_-]{11})/", str(results[0].get("thumbnail") or ""))
    return match.group(1) if match else None


def ensure_covers(limit: int = 60) -> int:
    """Write the missing cover art for tracks already in the Music folder."""
    folder = _music_folder()
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return 0
    sources = _download_source_urls(folder)
    created = 0
    for path in entries:
        if created >= limit:
            break
        if not path.is_file() or path.suffix.lower() not in TRACK_MEDIA_EXTENSIONS:
            continue
        if any((folder / f"{path.stem}{ext}").is_file() for ext in COVER_EXTENSIONS):
            continue
        # A known download URL gives the exact YouTube thumbnail.
        video_id = _video_id_from_url(sources.get(path.name.casefold(), ""))
        cover_path = _save_cover_image(str(path), None, video_id) if video_id else None
        if not cover_path:
            # A fresh checkout has no download history: search the title so the
            # artwork still matches the video the track comes from.
            searched = _youtube_search_video_id(_cover_search_title(path.stem))
            if searched:
                cover_path = _save_cover_image(str(path), None, searched)
        if not cover_path:
            artist, title, _ = _library_track_metadata(path.stem)
            cover_url = fetch_cover_url(artist or None, title or path.stem)
            cover_path = _save_cover_image(str(path), cover_url, None)
        if cover_path:
            created += 1
    return created


# ─────────────────────────────────────────────────────────────────────────────
#  Local library (previously downloaded tracks)
# ─────────────────────────────────────────────────────────────────────────────

def library_tracks(limit: int = 300) -> list[dict[str, Any]]:
    """Describe the audio files already stored in the Music folder.

    Indexed downloads keep the artist/title metadata that was sent by the
    player.  Files copied by hand fall back to the filename convention
    (``Artist---Title``) used by the downloader.
    """
    folder = _music_folder()
    tracks: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(path: Path, artist: str, title: str) -> None:
        if path.name in seen:
            return
        seen.add(path.name)
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = 0.0
        track = _music_track_payload(folder, path, artist, title)
        track["modified"] = modified
        tracks.append(track)

    for entry in download_manager.present_entries(folder):
        path = Path(entry.get("path") or "")
        if not path.is_absolute():
            path = folder / path
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        if path.parent != folder:
            continue
        add(path, entry.get("artist") or "", entry.get("title") or path.stem)

    try:
        files = list(folder.iterdir())
    except OSError:
        files = []
    for path in files:
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        artist, title, _ = _library_track_metadata(path.stem)
        add(path, artist, title or path.stem)

    tracks.sort(key=lambda track: track.get("modified") or 0.0, reverse=True)
    return tracks[: max(1, limit)]


def _search_result(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Turn a yt-dlp search entry into the small payload the page renders."""
    video_id = str(entry.get("id") or "").strip()
    webpage = entry.get("webpage_url") or entry.get("url") or ""
    if not isinstance(webpage, str) or not webpage.startswith("http"):
        webpage = f"https://www.youtube.com/watch?v={video_id}" if video_id else ""
    if not webpage:
        return None

    thumbnail = entry.get("thumbnail")
    if not thumbnail:
        thumbnails = entry.get("thumbnails") or []
        if thumbnails and isinstance(thumbnails[-1], dict):
            thumbnail = thumbnails[-1].get("url")
    if not thumbnail and video_id:
        thumbnail = _thumb_for(video_id)

    artist = str(
        entry.get("artist")
        or entry.get("uploader")
        or entry.get("channel")
        or ""
    ).strip()
    if artist.casefold().endswith(" - topic"):
        artist = artist[: -len(" - topic")].strip()

    return {
        "id": video_id,
        "title": str(entry.get("track") or entry.get("title") or "Unknown track").strip(),
        "artist": artist,
        "album": str(entry.get("album") or "").strip(),
        "thumbnail": thumbnail,
        "duration": entry.get("duration"),
        "url": webpage,
    }


def search_tracks(query: str, limit: int = 12) -> list[dict[str, Any]]:
    """Search YouTube (or read a pasted URL) without downloading anything."""
    query = (query or "").strip()
    if not query:
        return []
    limit = max(1, min(24, int(limit)))

    try:
        import yt_dlp
    except ImportError as exc:  # pragma: no cover - yt-dlp is a core dependency
        raise RuntimeError("yt-dlp is not installed.") from exc

    target = query if is_http_url(query) else f"ytsearch{limit}:{query}"
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "noplaylist": True,
        "playlistend": limit,
        "socket_timeout": 15,
    }
    options.update(yt_dlp_runtime_options())

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(target, download=False)
    if not info:
        return []

    entries = info.get("entries")
    if entries is None:
        entries = [info]
    results: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        result = _search_result(entry)
        if result is not None:
            results.append(result)
        if len(results) >= limit:
            break
    return results

