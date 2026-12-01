"""Resolve an IMDb id to a title without any API key.

The public index searches by words, so ``tt1375666`` alone finds nothing.
Cinemeta is Stremio's own keyless metadata service: one small JSON call gives
the name and the year, then the answer is cached for the whole TTL.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

from .streams import clean_year

DEFAULT_CINEMETA_URL = "https://v3-cinemeta.strem.io"
_CACHE_TTL = 3600.0


class CinemetaResolver:
    """Tiny IMDb -> (title, year) resolver with an in-memory cache."""

    def __init__(self, base_url: str = DEFAULT_CINEMETA_URL, *, timeout: float = 5.0):
        self.base_url = (base_url or DEFAULT_CINEMETA_URL).rstrip("/")
        self.timeout = max(1.0, min(15.0, float(timeout)))
        self._cache: dict[str, tuple[str, str, float]] = {}
        # Ignore user proxies: a local service must not inherit them.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def resolve(self, media_type: str, item_id: str) -> tuple[str, str]:
        key = f"{media_type}:{item_id}"
        now = _now()
        cached = self._cache.get(key)
        if cached and cached[2] > now:
            return cached[0], cached[1]
        url = (
            f"{self.base_url}/meta/"
            f"{urllib.parse.quote(media_type, safe='')}/"
            f"{urllib.parse.quote(item_id, safe=':')}.json"
        )
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DowFlow/1.0",
            },
        )
        with self._opener.open(request, timeout=self.timeout) as response:
            payload: Any = json.loads(response.read().decode("utf-8", errors="replace") or "null")
        meta = payload.get("meta") if isinstance(payload, dict) else None
        if not isinstance(meta, dict):
            return "", ""
        title = str(meta.get("name") or "").strip()
        # Cinemeta writes ranges (2011–2019) and dates (2010-07-16).
        year = clean_year(meta.get("year") or meta.get("releaseInfo"))
        if title:
            self._cache[key] = (title, year, now + _CACHE_TTL)
        return title, year


def _now() -> float:
    import time

    return time.time()
