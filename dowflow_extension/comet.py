"""Adapter for the existing local Comet process.

Comet is not copied, cloned or modified here.  The extension only calls its
Stremio stream endpoint over loopback and normalizes the returned objects.
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import quote

import httpx


class CometError(RuntimeError):
    """Comet could not be reached or returned an invalid response."""


def _dedup_key(stream: dict) -> str:
    url = stream.get("url")
    if isinstance(url, str) and url:
        return f"url:{url}"
    info_hash = stream.get("infoHash")
    if isinstance(info_hash, str) and info_hash:
        hints = stream.get("behaviorHints")
        filename = hints.get("filename") if isinstance(hints, dict) else ""
        return f"hash:{info_hash.casefold()}|{stream.get('fileIdx', '')}|{filename}"
    try:
        encoded = json.dumps(stream, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        encoded = repr(stream)
    return "stream:" + hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def normalize_streams(streams: list, max_streams: int = 60) -> list[dict]:
    normalized: list[dict] = []
    seen: set[str] = set()
    for raw in streams:
        if not isinstance(raw, dict):
            continue
        key = _dedup_key(raw)
        if key in seen:
            continue
        seen.add(key)

        stream = dict(raw)
        name = str(stream.get("name") or "Comet").strip()
        if not name.startswith("DowFlow"):
            stream["name"] = f"DowFlow · {name}"

        description = stream.get("description")
        if description and not stream.get("title"):
            stream["title"] = str(description)

        hints = stream.get("behaviorHints")
        if not isinstance(hints, dict):
            hints = {}
        else:
            hints = dict(hints)
        hints.setdefault("bingeGroup", f"dowflow|comet|{key}")
        stream["behaviorHints"] = hints
        normalized.append(stream)
        if len(normalized) >= max(1, int(max_streams)):
            break
    return normalized


class CometEngine:
    def __init__(self, base_url: str, timeout: float = 25.0, max_streams: int = 60):
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.max_streams = int(max_streams)

    async def fetch_streams(self, media_type: str, item_id: str) -> list[dict]:
        url = (
            f"{self.base_url}/stream/{quote(media_type, safe='')}/"
            f"{quote(item_id, safe=':')}.json"
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(url)
        except httpx.HTTPError as exc:
            raise CometError(f"Comet unreachable: {exc}") from exc
        if response.status_code != 200:
            raise CometError(f"Comet returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise CometError("Comet returned invalid JSON") from exc
        streams = payload.get("streams") if isinstance(payload, dict) else None
        if not isinstance(streams, list):
            raise CometError("Comet response has no streams list")
        return normalize_streams(streams, self.max_streams)

    async def health(self) -> dict:
        url = f"{self.base_url}/manifest.json"
        try:
            async with httpx.AsyncClient(timeout=min(3.0, self.timeout)) as client:
                response = await client.get(url)
            online = response.status_code == 200
            manifest = response.json() if online else {}
            return {
                "online": online,
                "url": self.base_url,
                "status": response.status_code,
                "id": manifest.get("id") if isinstance(manifest, dict) else None,
                "version": manifest.get("version") if isinstance(manifest, dict) else None,
            }
        except (httpx.HTTPError, ValueError) as exc:
            return {
                "online": False,
                "url": self.base_url,
                "status": None,
                "error": str(exc),
            }
