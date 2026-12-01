"""Turn torrent hits into Stremio streams, and drop duplicates.

A Stremio stream is either a readable ``url``/HLS link or a BitTorrent
``infoHash``.  Every keyless brick here returns the second kind, so the
normalization keeps the hash, the file name and what the title says about
quality and size.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

_MAGNET_HASH = re.compile(r"xt=urn:btih:([0-9a-zA-Z]{32,40})", re.IGNORECASE)
_QUALITY = re.compile(
    r"\b(2160p|1440p|1080p|720p|480p|360p|4k|uhd|hdr10\+?|hdr|dolby\s?vision|hevc|x265|x264)\b",
    re.IGNORECASE,
)
_UNIT_SIZES = {"kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, "tb": 1024 ** 4}


def info_hash_from_magnet(magnet: str) -> str:
    match = _MAGNET_HASH.search(magnet or "")
    return match.group(1).lower() if match else ""


def magnet_uri(info_hash: str, name: str = "") -> str:
    trackers = (
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://open.tracker.cl:1337/announce",
        "udp://tracker.openbittorrent.com:6969/announce",
    )
    uri = f"magnet:?xt=urn:btih:{info_hash}"
    if name:
        uri += f"&dn={name}"
    return uri + "".join(f"&tr={tracker}" for tracker in trackers)


def human_size(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def clean_year(value: Any) -> str:
    """Read one year from Cinemeta's ``2011–2019`` or ``2010-07-16``."""
    match = re.search(r"(\d{4})", str(value or ""))
    return match.group(1) if match else ""


def parse_size(value: Any) -> int:
    """Read a byte count written as a number or as ``1.4 GB``."""
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip().lower()
    if not text:
        return 0
    try:
        return max(0, int(float(text)))
    except ValueError:
        pass
    match = re.search(r"([\d.]+)\s*(kb|mb|gb|tb)", text)
    if not match:
        return 0
    try:
        return int(float(match.group(1)) * _UNIT_SIZES[match.group(2)])
    except (TypeError, ValueError):
        return 0


def quality_from_title(title: str) -> str:
    for match in _QUALITY.finditer(title or ""):
        token = match.group(1).lower().replace(" ", "")
        if token in {"4k", "uhd"}:
            return "2160p"
        if token.isdigit():
            continue
        return token
    return ""


def dedupe_key(stream: dict) -> str:
    if not isinstance(stream, dict):
        return ""
    info_hash = str(stream.get("infoHash") or "").strip().lower()
    if info_hash:
        return f"hash:{info_hash}"
    url = str(stream.get("url") or "").strip()
    return f"url:{url}" if url else ""


def build_stream(
    *,
    provider: str,
    provider_label: str,
    title: str,
    info_hash: str = "",
    magnet: str = "",
    size: Any = 0,
    seeders: Any = 0,
) -> dict | None:
    """Build one Stremio stream, or None when nothing is playable."""
    name = (title or "").strip()
    resolved_hash = (info_hash or "").strip().lower() or info_hash_from_magnet(magnet)
    if not resolved_hash and not (magnet or "").startswith("magnet:"):
        return None

    quality = quality_from_title(name)
    size_bytes = parse_size(size)
    try:
        seeder_count = int(seeders or 0)
    except (TypeError, ValueError):
        seeder_count = 0

    details = [item for item in (quality, human_size(size_bytes)) if item]
    if seeder_count:
        details.append(f"{seeder_count} seeders")

    stream: dict[str, Any] = {
        "name": "DowFlow Keyless · " + provider_label + (f" · {quality}" if quality else ""),
        "title": ("🧲 " + " · ".join(details) + "\n" if details else "") + name,
        "behaviorHints": {
            "filename": name,
            "bingeGroup": f"dowflow|keyless|{resolved_hash}",
            "dowflowEngine": "keyless",
            "dowflowEngineLabel": "Keyless local",
            "dowflowProvider": provider,
        },
    }
    if size_bytes:
        stream["behaviorHints"]["videoSize"] = size_bytes
    if resolved_hash:
        stream["infoHash"] = resolved_hash
        stream["url"] = magnet or magnet_uri(resolved_hash, name)
    else:
        stream["url"] = magnet
    return stream


def normalize_streams(raw_streams: Iterable[Any], *, limit: int = 120) -> list[dict]:
    """Drop duplicates (same infoHash) while keeping the richest entry."""
    unique: dict[str, dict] = {}
    for stream in raw_streams:
        if not isinstance(stream, dict):
            continue
        key = dedupe_key(stream)
        if not key:
            continue
        existing = unique.get(key)
        if existing is None:
            unique[key] = stream
            continue
        # Same torrent from two bricks: keep the one with the most seeders.
        if _seeders(stream) > _seeders(existing):
            unique[key] = stream
    return list(unique.values())[: max(1, int(limit))]


def _seeders(stream: dict) -> int:
    title = str(stream.get("title") or "")
    match = re.search(r"(\d+)\s+seeders", title)
    return int(match.group(1)) if match else 0
