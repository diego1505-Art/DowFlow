"""Stream normalization shared by all engines."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def dedup_key(stream: dict) -> str:
    """Stable key for one playable result, independent of its display name."""
    if not isinstance(stream, dict):
        return "invalid"
    info_hash = stream.get("infoHash")
    if isinstance(info_hash, str) and info_hash.strip():
        hints = stream.get("behaviorHints")
        filename = hints.get("filename") if isinstance(hints, dict) else ""
        return (
            f"hash:{info_hash.strip().casefold()}|"
            f"{stream.get('fileIdx', '')}|{str(filename or '').casefold()}"
        )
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
