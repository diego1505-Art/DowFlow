"""DMM hash list parsing and validation.

A DMM hash list is a JSON object::

    {"title": "My list", "torrents": [
        {"filename": "Movie.2024.1080p.mkv", "hash": "<40 hex>", "bytes": 123}
    ]}

The public form wraps that JSON in ``compressToEncodedURIComponent``.  A list
can arrive as:

* the bare lz-string fragment (what follows ``#`` in a DMM URL),
* a JSON object or array (handy for tests and hand-written lists),
* a published page whose iframe points at ``.../hashlist#<fragment>``.

A stored list can also be shared as ``#id=<uuid>``.  Its data lives at
``https://hashlists.debridmediamanager.com/lists/<uuid>.txt``; parsing that
requires a network request, which the importer deliberately leaves to the
caller.  The parser reports the exact URL instead of silently fetching it.

No DMM source code is copied here.  The format and the limits below are a
clean-room Python implementation; DMM is AGPL-3.0-only and DowFlow is too.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import urlsplit

from .lzstring import LzStringError, decompress_from_encoded_uri_component
from .torrents import normalize_hash

HASHLIST_HOST = "https://hashlists.debridmediamanager.com"
HASHLIST_DATA_PATH = "lists/{id}.txt"
MAX_TORRENTS = 50_000
MAX_FILENAME = 2_000
MAX_TITLE = 500
MAX_PAYLOAD = 12 * 1024 * 1024
MAX_TOTAL_FILENAMES = 8 * 1024 * 1024
DEGENERATE_HASHES = {
    "0" * 40,
    "da39a3ee5e6b4b0d3255bfef95601890afd80709",
}


class HashlistError(ValueError):
    """The text is not a usable DMM hash list."""


class HashlistStoredError(HashlistError):
    """The fragment names a stored list; its data URL is available."""

    def __init__(self, list_id: str):
        self.list_id = list_id
        self.url = f"{HASHLIST_HOST}/{HASHLIST_DATA_PATH.format(id=list_id)}"
        super().__init__(
            f"liste stockée {list_id} ; téléchargez {self.url} puis importez son contenu"
        )


@dataclass(frozen=True)
class HashlistTorrent:
    filename: str
    hash: str
    bytes: int


@dataclass(frozen=True)
class Hashlist:
    title: str
    torrents: tuple[HashlistTorrent, ...]
    source: str = "dmm_hashlist"

    def public(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "source": self.source,
            "count": len(self.torrents),
            "torrents": [
                {
                    "filename": torrent.filename,
                    "hash": torrent.hash,
                    "bytes": torrent.bytes,
                }
                for torrent in self.torrents
            ],
        }


def _safe_int(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(parsed, 10**15))


def _clean_filename(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:MAX_FILENAME]


def _clean_hash(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    normalized = normalize_hash(value)
    if not normalized or normalized in DEGENERATE_HASHES:
        return ""
    return normalized


def _extract_iframe_fragment(page: str) -> str:
    # DMM's page has one iframe: <iframe src="https://.../hashlist#<payload>">
    match = re.search(r'<iframe[^>]+src=["\']([^"\']+)["\']', page, re.IGNORECASE)
    if match is None:
        raise HashlistError("page DMM sans iframe de hash list")
    source = html.unescape(match.group(1)).strip()
    fragment = source.partition("#")[2]
    if not fragment:
        raise HashlistError("iframe DMM sans fragment de hash list")
    return fragment


def extract_fragment(value: str) -> str:
    """Return the fragment from a URL, page, or bare payload."""
    text = (value or "").strip()
    if not text:
        raise HashlistError("hash list vide")
    if text.startswith("<"):
        return _extract_iframe_fragment(text)
    if text.startswith("#"):
        return text[1:]
    parsed = urlsplit(text)
    if parsed.scheme in {"http", "https"} and parsed.fragment:
        return parsed.fragment
    return text


def _stored_id(fragment: str) -> str:
    if not fragment.startswith("id="):
        return ""
    candidate = fragment[3:]
    if re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        candidate,
    ):
        return candidate
    return ""


def _decode_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise HashlistError("JSON de hash list invalide") from exc


def _from_payload(payload: Any, source: str) -> Hashlist:
    if isinstance(payload, list):
        title = ""
        raw_torrents = payload
    elif isinstance(payload, dict):
        title = str(payload.get("title") or "").strip()[:MAX_TITLE]
        raw_torrents = payload.get("torrents")
        if raw_torrents is None:
            raw_torrents = payload.get("Torrents")
    else:
        raise HashlistError("hash list : objet ou tableau attendu")
    if not isinstance(raw_torrents, list):
        raise HashlistError("hash list : tableau torrents attendu")
    if len(raw_torrents) > MAX_TORRENTS:
        raise HashlistError(f"hash list : {MAX_TORRENTS} torrents maximum")
    torrents: list[HashlistTorrent] = []
    seen: set[str] = set()
    total_filename_chars = 0
    for raw in raw_torrents:
        if not isinstance(raw, dict):
            continue
        filename = _clean_filename(raw.get("filename") or raw.get("Filename"))
        info_hash = _clean_hash(raw.get("hash") or raw.get("Hash"))
        if not filename or not info_hash or info_hash in seen:
            continue
        total_filename_chars += len(filename)
        if total_filename_chars > MAX_TOTAL_FILENAMES:
            raise HashlistError("hash list : noms de fichiers trop volumineux")
        seen.add(info_hash)
        size = _safe_int(raw.get("bytes", raw.get("Bytes", raw.get("size"))))
        torrents.append(HashlistTorrent(filename, info_hash, size))
    return Hashlist(title=title, torrents=tuple(torrents), source=source)


def parse_hashlist(value: str, *, source: str = "dmm_hashlist") -> Hashlist:
    """Parse a DMM hash list from JSON, lz-string, URL or page HTML."""
    if not isinstance(value, str):
        raise HashlistError("hash list non textuelle")
    if len(value) > MAX_PAYLOAD:
        raise HashlistError("hash list trop volumineuse")
    text = value.strip()
    if not text:
        raise HashlistError("hash list vide")
    if text.startswith(("{", "[")):
        return _from_payload(_decode_json(text), source)

    fragment = extract_fragment(text)
    stored = _stored_id(fragment)
    if stored:
        raise HashlistStoredError(stored)
    try:
        decoded = decompress_from_encoded_uri_component(fragment)
    except LzStringError as exc:
        # A plain JSON document that contains whitespace is handled above;
        # anything else that is not lz-string is a malformed list, not empty.
        raise HashlistError(f"hash list lz-string invalide : {exc}") from exc
    return _from_payload(_decode_json(decoded), source)


def merge_hashlists(lists: Iterable[Hashlist]) -> Hashlist:
    """Merge imported lists, keeping the first name for a duplicate hash."""
    title = ""
    torrents: list[HashlistTorrent] = []
    seen: set[str] = set()
    for item in lists:
        title = title or item.title
        for torrent in item.torrents:
            if torrent.hash in seen:
                continue
            seen.add(torrent.hash)
            torrents.append(torrent)
    return Hashlist(title=title, torrents=tuple(torrents))


__all__ = [
    "DEGENERATE_HASHES",
    "HASHLIST_HOST",
    "MAX_PAYLOAD",
    "MAX_TORRENTS",
    "Hashlist",
    "HashlistError",
    "HashlistStoredError",
    "HashlistTorrent",
    "extract_fragment",
    "merge_hashlists",
    "parse_hashlist",
]
