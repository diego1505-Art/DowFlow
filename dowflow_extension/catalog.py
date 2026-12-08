"""Local catalog built from DowFlow's ``downloads`` table.

Nothing is invented: a title falls back to the filename, a year is only shown
when it can be parsed, and a file that no longer exists is excluded.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

VIDEO_SUFFIXES = {
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".m4v",
    ".ts",
    ".m2ts",
    ".wmv",
    ".flv",
}
AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus"}
QUALITY_TOKENS = {
    "4k",
    "8k",
    "480p",
    "540p",
    "576p",
    "720p",
    "1080p",
    "1440p",
    "2160p",
    "bluray",
    "blu-ray",
    "brrip",
    "bdrip",
    "webrip",
    "web-dl",
    "webdl",
    "web",
    "dl",
    "hdtv",
    "dvdrip",
    "remux",
    "proper",
    "repack",
    "extended",
    "uncut",
    "multi",
    "vostfr",
    "truefrench",
    "french",
    "fr",
    "hdr",
    "hdr10",
    "dv",
    "dolby",
    "vision",
    "atmos",
    "aac",
    "ac3",
    "eac3",
    "dts",
    "truehd",
    "x264",
    "x265",
    "h264",
    "h265",
    "hevc",
    "avc",
    "10bit",
    "8bit",
}

EPISODE_RE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,2})[\s._-]*e(\d{1,3})(?!\d)")
EPISODE_ALT_RE = re.compile(r"(?i)(?<!\d)(\d{1,2})x(\d{1,3})(?!\d)")
YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
BRACKETS_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")
RESOLUTION_RE = re.compile(r"(?i)^(?:\d{3,4}p|[48]k)$")
RELEASE_GROUP_RE = re.compile(
    r"(?i)(x264|x265|h264|h265|hevc|avc|aac|ac3|dts|webrip|web-dl|bluray)-[a-z0-9]{2,12}\b"
)


@dataclass(frozen=True)
class ParsedName:
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None


@dataclass(frozen=True)
class LocalItem:
    download_id: int
    path: Path
    filename: str
    title: str
    year: int | None
    season: int | None
    episode: int | None
    kind: str
    size: int | None
    series_id: str | None = None


@dataclass
class SeriesGroup:
    series_id: str
    title: str
    year: int | None
    items: list[LocalItem] = field(default_factory=list)


def parse_filename(stem: str) -> ParsedName:
    """Best-effort parse of an already extension-less filename."""
    text = stem.strip()
    if not text:
        return ParsedName(title="")

    season = episode = None
    match = EPISODE_RE.search(text) or EPISODE_ALT_RE.search(text)
    if match:
        season = int(match.group(1))
        episode = int(match.group(2))
        text = f"{text[:match.start()]} {text[match.end():]}"

    year = None
    years = YEAR_RE.findall(text)
    if years:
        year = int(years[-1])
        text = YEAR_RE.sub(" ", text)

    text = RELEASE_GROUP_RE.sub(r"\1", text)
    text = BRACKETS_RE.sub(" ", text)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\s*-\s*", " ", text)
    tokens: list[str] = []
    for token in text.split():
        lowered = token.casefold().strip(" ,;")
        if not lowered:
            continue
        if lowered in QUALITY_TOKENS or RESOLUTION_RE.match(lowered):
            continue
        tokens.append(token.strip(" ,;"))
    title = " ".join(tokens).strip(" -_")
    if not title:
        title = stem.strip()
    return ParsedName(title=title, year=year, season=season, episode=episode)


def _as_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _metadata(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _series_id(title: str, year: int | None) -> str:
    digest = hashlib.sha1(f"{title.casefold()}|{year or ''}".encode("utf-8")).hexdigest()
    return f"dowflow:local:series:{digest[:12]}"


def load_items(db_path: Path | str) -> list[LocalItem]:
    """Read successful downloads and keep only files still present on disk."""
    db = Path(db_path)
    if not db.is_file():
        return []

    try:
        connection = sqlite3.connect(str(db), timeout=5)
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT id, file_path, file_size_bytes, download_type, metadata_json,
                   quality, extractor_type, domain
            FROM downloads
            WHERE status = 'success'
              AND file_path IS NOT NULL
              AND file_path <> ''
            ORDER BY COALESCE(finished_at, started_at) DESC, id DESC
            """
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        try:
            connection.close()
        except Exception:
            pass

    items: list[LocalItem] = []
    for row in rows:
        raw_path = str(row["file_path"] or "").strip()
        if not raw_path:
            continue
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        try:
            if path.is_symlink() or not path.is_file():
                continue
            path = path.resolve()
            size = _as_int(row["file_size_bytes"]) or path.stat().st_size
        except OSError:
            continue

        suffix = path.suffix.casefold()
        if suffix in AUDIO_SUFFIXES:
            continue
        if str(row["download_type"] or "").casefold() == "audio":
            continue
        if suffix and suffix not in VIDEO_SUFFIXES:
            # Unknown containers are still allowed when DowFlow recorded a video.
            if str(row["download_type"] or "").casefold() != "video":
                continue

        metadata = _metadata(row["metadata_json"])
        parsed = parse_filename(path.stem)
        title = str(
            metadata.get("title")
            or metadata.get("name")
            or parsed.title
            or path.stem
        ).strip()
        year = _as_int(metadata.get("year") or metadata.get("release_year")) or parsed.year
        season = _as_int(metadata.get("season")) or parsed.season
        episode = _as_int(metadata.get("episode")) or parsed.episode

        declared_type = str(metadata.get("type") or metadata.get("media_type") or "").casefold()
        if declared_type in {"movie", "series"}:
            kind = declared_type
        else:
            kind = "series" if season is not None and episode is not None else "movie"

        # A series without an episode cannot produce a playable Stremio video.
        # Keep it visible as a movie rather than inventing an episode number.
        if kind == "series" and (season is None or episode is None):
            kind = "movie"

        series_id = _series_id(title, year) if kind == "series" else None
        items.append(
            LocalItem(
                download_id=int(row["id"]),
                path=path,
                filename=path.name,
                title=title or path.stem,
                year=year,
                season=season,
                episode=episode,
                kind=kind,
                size=size,
                series_id=series_id,
            )
        )
    return items


def series_groups(items: list[LocalItem]) -> list[SeriesGroup]:
    groups: dict[str, SeriesGroup] = {}
    for item in items:
        if item.kind != "series" or not item.series_id:
            continue
        group = groups.get(item.series_id)
        if group is None:
            group = SeriesGroup(
                series_id=item.series_id,
                title=item.title,
                year=item.year,
            )
            groups[item.series_id] = group
        group.items.append(item)

    for group in groups.values():
        group.items.sort(
            key=lambda item: (
                item.season if item.season is not None else 0,
                item.episode if item.episode is not None else 0,
                item.filename.casefold(),
            )
        )
    return sorted(groups.values(), key=lambda group: (group.title.casefold(), group.year or 0))


def format_size(size: int | None) -> str:
    if not size or size < 0:
        return "taille inconnue"
    value = float(size)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if value < 1024 or unit == "To":
            return f"{value:.0f} {unit}" if unit == "o" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} To"


def _movie_preview(item: LocalItem, poster: str = "") -> dict:
    preview = {
        "id": f"dowflow:local:{item.download_id}",
        "type": "movie",
        "name": item.title,
        "description": f"{item.filename} · {format_size(item.size)}",
    }
    if item.year:
        preview["releaseInfo"] = str(item.year)
    # Stremio requires a poster on a catalog preview.  A meta without one makes
    # the whole catalog answer unusable, which showed up as an empty
    # "Téléchargements DowFlow" row on the board.
    if poster:
        preview["poster"] = poster
    return preview


def _series_preview(group: SeriesGroup, poster: str = "") -> dict:
    preview = {
        "id": group.series_id,
        "type": "series",
        "name": group.title,
        "description": f"{len(group.items)} épisode(s) local(aux)",
    }
    if group.year:
        preview["releaseInfo"] = str(group.year)
    if poster:
        preview["poster"] = poster
    return preview


def catalog_metas(
    items: list[LocalItem],
    media_type: str,
    search: str | None = None,
    poster: str = "",
) -> list[dict]:
    query = (search or "").strip().casefold()
    if media_type == "movie":
        selected = [item for item in items if item.kind == "movie"]
        if query:
            selected = [
                item
                for item in selected
                if query in item.title.casefold() or query in item.filename.casefold()
            ]
        return [_movie_preview(item, poster) for item in selected]

    if media_type == "series":
        groups = series_groups(items)
        if query:
            groups = [
                group
                for group in groups
                if query in group.title.casefold()
                or any(query in item.filename.casefold() for item in group.items)
            ]
        return [_series_preview(group, poster) for group in groups]

    return []


def meta_payload(
    items: list[LocalItem],
    media_type: str,
    item_id: str,
    poster: str = "",
) -> dict | None:
    if media_type == "movie":
        prefix = "dowflow:local:"
        if not item_id.startswith(prefix):
            return None
        try:
            download_id = int(item_id[len(prefix):])
        except ValueError:
            return None
        item = next(
            (candidate for candidate in items if candidate.download_id == download_id and candidate.kind == "movie"),
            None,
        )
        if item is None:
            return None
        return {"meta": _movie_preview(item, poster)}

    if media_type == "series":
        group = next((candidate for candidate in series_groups(items) if candidate.series_id == item_id), None)
        if group is None:
            return None
        meta = _series_preview(group, poster)
        meta["videos"] = [
            {
                "id": f"dowflow:local:episode:{item.download_id}",
                "title": (
                    f"S{int(item.season or 1):02d}E{int(item.episode or 1):02d}"
                    f" · {item.filename}"
                ),
                "season": int(item.season or 1),
                "episode": int(item.episode or 1),
            }
            for item in group.items
        ]
        return {"meta": meta}

    return None


def stream_item(items: list[LocalItem], media_type: str, item_id: str) -> LocalItem | None:
    if media_type == "movie":
        prefix = "dowflow:local:"
        if not item_id.startswith(prefix):
            return None
        try:
            download_id = int(item_id[len(prefix):])
        except ValueError:
            return None
        return next(
            (item for item in items if item.download_id == download_id and item.kind == "movie"),
            None,
        )

    if media_type == "series":
        prefix = "dowflow:local:episode:"
        if not item_id.startswith(prefix):
            return None
        try:
            download_id = int(item_id[len(prefix):])
        except ValueError:
            return None
        return next(
            (item for item in items if item.download_id == download_id and item.kind == "series"),
            None,
        )

    return None


def path_is_allowed(path: Path, roots: tuple[Path, ...]) -> bool:
    if not roots:
        return True
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for root in roots:
        try:
            if resolved.is_relative_to(root.resolve()):
                return True
        except (OSError, ValueError):
            continue
    return False
