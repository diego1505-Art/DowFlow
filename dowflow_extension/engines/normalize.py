"""Stream normalization shared by all engines."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _file_idx(stream: dict) -> int | None:
    value = stream.get("fileIdx")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _basename(value: object) -> str:
    name = str(value or "").strip().replace("\\", "/")
    name = name.rsplit("/", 1)[-1].casefold()
    return " ".join(name.split())


def dedup_key(stream: dict) -> str:
    """Stable key for one playable result, independent of its display name.

    * ``fileIdx`` is authoritative: two reports of the same torrent are the
      same file only when they point to the same index.
    * Without ``fileIdx`` the torrent file name is used and normalized
      (path, case, separators) so cosmetic renames of the same file collapse,
      while genuinely different files of a season pack stay distinct.
    * Without either, the torrent itself is the key: engines that only
      describe the torrent still merge instead of producing duplicates.
    """
    if not isinstance(stream, dict):
        return "invalid"
    info_hash = stream.get("infoHash")
    if isinstance(info_hash, str) and info_hash.strip():
        digest = info_hash.strip().casefold()
        file_idx = _file_idx(stream)
        if file_idx is not None:
            return f"hash:{digest}|file:{file_idx}"
        hints = stream.get("behaviorHints")
        hints = hints if isinstance(hints, dict) else {}
        # Without fileIdx the file name is the only identifier.  When no
        # file name exists the display name is kept as the last resort: two
        # differently named reports are not merged blindly.
        name = (
            _basename(hints.get("filename"))
            or _basename(stream.get("title"))
            or _basename(stream.get("name"))
        )
        return f"hash:{digest}|name:{name}" if name else f"hash:{digest}"
    for field in ("url", "externalUrl", "ytId"):
        value = stream.get(field)
        if isinstance(value, str) and value.strip():
            return f"{field}:{value.strip()}"
    try:
        encoded = json.dumps(stream, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        encoded = repr(stream)
    return "stream:" + hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def _engine_names(stream: dict) -> list[str]:
    hints = stream.get("behaviorHints")
    if not isinstance(hints, dict):
        return []
    raw = hints.get("dowflowEngines")
    if isinstance(raw, list):
        return [str(item) for item in raw if item]
    if isinstance(raw, str) and raw:
        return [raw]
    return []


def normalize_stream(
    raw: Any,
    *,
    engine: str,
    label: str,
) -> dict | None:
    if not isinstance(raw, dict):
        return None
    stream = dict(raw)
    # An external URL is a configuration/help link, not a playable media item.
    # Keep it only when the same object also carries a playable source.
    if not any(stream.get(field) for field in ("url", "infoHash", "ytId")):
        return None
    key = dedup_key(stream)

    raw_name = str(stream.get("name") or "").strip()
    if raw_name.startswith("DowFlow"):
        name = raw_name
    elif raw_name:
        name = f"DowFlow · {label} · {raw_name}"
    else:
        name = f"DowFlow · {label}"
    stream["name"] = name

    description = stream.get("description")
    if description and not stream.get("title"):
        stream["title"] = str(description)

    hints = stream.get("behaviorHints")
    if not isinstance(hints, dict):
        hints = {}
    else:
        hints = dict(hints)
    hints.setdefault("bingeGroup", f"dowflow|{engine}|{key}")
    hints["dowflowEngine"] = engine
    hints["dowflowEngineLabel"] = label
    existing = _engine_names(stream)
    if engine not in existing:
        existing.append(engine)
    hints["dowflowEngines"] = existing
    stream["behaviorHints"] = hints
    return stream


def normalize_streams(
    streams: Any,
    *,
    engine: str,
    label: str,
    max_streams: int = 60,
) -> list[dict]:
    if not isinstance(streams, list):
        return []
    normalized: list[dict] = []
    seen: set[str] = set()
    for raw in streams:
        stream = normalize_stream(raw, engine=engine, label=label)
        if stream is None:
            continue
        key = dedup_key(stream)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(stream)
        if len(normalized) >= max(1, int(max_streams)):
            break
    return normalized
