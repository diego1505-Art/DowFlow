"""Targeted invalidation of the Stremio Streaming Server engine cache.

DowFlow never owns the Streaming Server process (a single shared server answers
on 11470), but it does own the sources it asks it to read.  When the last
DowFlow reference to an infohash disappears, the engine and its temporary cache
must go too; while another row (source or imported DMM list) still points at
that infohash, it must stay.

Only the documented per-hash ``/remove`` route is used: no cache directory is
ever deleted directly, so a hash that DowFlow does not own is never touched.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from .torrents import is_valid_hash

DEFAULT_STREAMING_URL = "http://127.0.0.1:11470"


def streaming_server_url() -> str:
    """Loopback Streaming Server base URL, overridable for tests."""
    value = os.environ.get("DOWFLOW_STREAMING_SERVER_URL", "").strip()
    return (value or DEFAULT_STREAMING_URL).rstrip("/")


class StreamingEngineCache:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.Client | None = None,
        timeout: float = 2.0,
    ) -> None:
        self.base_url = (base_url or streaming_server_url()).rstrip("/")
        self._client = client
        self.timeout = max(0.2, float(timeout))

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=False,
                trust_env=False,
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def remove(self, infohash: str) -> dict[str, Any]:
        """Ask the Streaming Server to destroy one engine and its cache.

        A server that is not running is not an error for the caller: the source
        deletion already succeeded, and the engine will be recreated on demand.
        """
        normalized = (infohash or "").strip().lower()
        if not is_valid_hash(normalized):
            return {
                "removed": False,
                "status": None,
                "error": "infohash invalide",
                "url": "",
            }
        url = f"{self.base_url}/{normalized}/remove"
        try:
            response = self._http().get(url)
        except httpx.HTTPError as exc:
            return {
                "removed": False,
                "status": None,
                "error": f"Streaming Server injoignable ({type(exc).__name__})",
                "url": url,
            }
        if response.status_code != 200:
            return {
                "removed": False,
                "status": response.status_code,
                "error": f"HTTP {response.status_code}",
                "url": url,
            }
        return {"removed": True, "status": 200, "error": "", "url": url}


def invalidate_stream_engine(
    manager,
    cache: StreamingEngineCache,
    infohash: str,
) -> dict[str, Any]:
    """Destroy the engine only when DowFlow holds no other reference.

    Returns a small diagnostic the delete route can expose; it never raises
    because the source row is already gone by the time it runs.
    """
    try:
        references = manager.hash_references(infohash)
    except Exception as exc:  # defensive: deletion must not fail here
        return {
            "removed": False,
            "reason": "reference_check_failed",
            "error": str(exc),
            "references": {},
        }
    if references.get("sources") or references.get("hashlist_memberships"):
        return {
            "removed": False,
            "reason": "still_referenced",
            "error": "",
            "references": references,
        }
    result = cache.remove(infohash)
    return {**result, "reason": "unreferenced", "references": references}


__all__ = [
    "DEFAULT_STREAMING_URL",
    "StreamingEngineCache",
    "invalidate_stream_engine",
    "streaming_server_url",
]
