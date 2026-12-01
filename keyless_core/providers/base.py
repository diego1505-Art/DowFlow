"""Provider contracts for the keyless core.

A provider is one local brick (Prowlarr, torrents-api, Bitmagnet…).  It answers
with already-normalized Stremio streams, so adding a brick never changes the
aggregation logic.  The HTTP transport is injectable: the tests exercise every
provider without a network.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from ..streams import build_stream

# (url, method, payload, headers) -> JSON text, bytes or an already decoded value
Transport = Callable[[str, str, "bytes | None", dict[str, str]], Any]

# Public trackers answer 403 to the default "Python-urllib/x.y" agent.
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


@dataclass(frozen=True)
class SearchQuery:
    """What the caller asked for, independent of any provider's API."""

    media_type: str
    item_id: str
    title: str = ""
    year: str = ""
    season: int | None = None
    episode: int | None = None

    @property
    def imdb_id(self) -> str:
        return self.item_id if self.item_id.lower().startswith("tt") else ""

    @property
    def search_text(self) -> str:
        parts = [self.title.strip() or self.imdb_id]
        # Episode releases are never named with the show's year: adding it
        # would make every word of the query mandatory and empty the answer.
        if self.year and not (self.season and self.episode):
            parts.append(self.year.strip())
        return " ".join(part for part in parts if part).strip()


def http_transport(timeout: float = 8.0) -> Transport:
    """Return a transport that talks to a loopback service, ignoring proxies.

    ``trust_env`` behaviour is disabled on purpose: a user proxy configured for
    downloads must never receive local indexer requests.
    """

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send(url: str, method: str, payload: bytes | None, headers: dict[str, str]) -> bytes:
        request = urllib.request.Request(url, data=payload, method=method, headers=headers)
        with opener.open(request, timeout=timeout) as response:
            return response.read()

    return send


def pick(row: dict, *names: str) -> Any:
    """Read the first present key, ignoring case and separators."""
    if not isinstance(row, dict):
        return None
    normalised = {str(key).lower().replace("_", ""): value for key, value in row.items()}
    for name in names:
        value = normalised.get(name.lower().replace("_", ""))
        if value not in (None, ""):
            return value
    return None


class Provider:
    """Base class: identity, enablement and one JSON helper."""

    name = "provider"
    label = "Provider"
    pools: tuple[str, ...] = ("wa",)

    def __init__(self, base_url: str = "", *, timeout: float = 8.0, transport: Transport | None = None):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.timeout = float(timeout)
        self._transport = transport or http_transport(self.timeout)
        self.last_error = ""
        self.last_count = 0

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def search(self, query: SearchQuery) -> list[dict]:
        raise NotImplementedError

    def _request(
        self,
        url: str,
        *,
        method: str = "GET",
        payload: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        sent = {"Accept": "application/json", "User-Agent": DEFAULT_USER_AGENT}
        if body is not None:
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        raw = self._transport(url, method, body, sent)
        if isinstance(raw, (dict, list)):
            return raw
        try:
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
            return json.loads(text or "null")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{self.label}: réponse illisible ({exc})") from exc

    def _search_url(self, path: str, params: dict[str, Any]) -> str:
        query = urllib.parse.urlencode(
            {key: value for key, value in params.items() if value not in (None, "")}
        )
        return f"{self.base_url}{path}" + (f"?{query}" if query else "")

    def status(self) -> dict[str, Any]:
        return {
            "id": self.name,
            "label": self.label,
            "url": self.base_url,
            "enabled": self.enabled,
            "pools": list(self.pools),
            "last_count": self.last_count,
            "last_error": self.last_error,
        }
