"""Torrent input parsing for the DowFlow Source Manager.

The magnet/hash rules are a Python translation of DMM's
``src/utils/extractHashes.ts`` (AGPL-3.0-only, commit
``8175e547adbc79b1915bbc26120213640ac78346``).  DMM keeps the user's original
magnet metadata and accepts base32 v1 hashes; both behaviours matter when a
provider is handed the magnet later.  See ``NOTICE`` in this package.

Changes from the TypeScript source: return dataclasses instead of an interface,
use Python's :mod:`urllib.parse`, and expose ``display_name``/``trackers`` for
the local store.  No copyright or attribution notice was removed.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlencode

SHA1_REGEX = re.compile(r"^[a-fA-F0-9]{40}$")
MAGNET_REGEX = re.compile(r"magnet:\?[^\s\"'<>]*", re.IGNORECASE)
BTIH_REGEX = re.compile(r"^urn:btih:([a-fA-F0-9]{40}|[A-Za-z2-7]{32})$", re.IGNORECASE)
HASH_IN_TEXT = re.compile(r"\b[a-fA-F0-9]{40}\b")
BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def is_valid_hash(value: str | None) -> bool:
    return bool(value and SHA1_REGEX.fullmatch(value.strip()))


def normalize_hash(value: str | None) -> str:
    if not value or not isinstance(value, str):
        return ""
    candidate = value.strip()
    return candidate.lower() if is_valid_hash(candidate) else ""


def _base32_btih_to_hex(value: str) -> str | None:
    bits = 0
    bit_count = 0
    raw = bytearray()
    for character in value.upper():
        digit = BASE32_ALPHABET.find(character)
        if digit < 0:
            return None
        bits = bits * 32 + digit
        bit_count += 5
        while bit_count >= 8:
            bit_count -= 8
            raw.append((bits >> bit_count) & 0xFF)
            bits %= 1 << bit_count
    if len(raw) != 20:
        return None
    return raw.hex()


def normalize_btih(value: str) -> str | None:
    if SHA1_REGEX.fullmatch(value):
        return value.lower()
    if len(value) != 32:
        return None
    return _base32_btih_to_hex(value)


def _query_pairs(query: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for part in query.split("&"):
        if not part:
            continue
        key, separator, value = part.partition("=")
        pairs.append((unquote_plus(key), unquote_plus(value) if separator else ""))
    return pairs


def _btih_from_magnet(source: str) -> str | None:
    _, separator, query = source.partition("?")
    if not separator:
        return None
    for key, value in _query_pairs(query):
        if key.lower() != "xt":
            continue
        match = BTIH_REGEX.fullmatch(value.strip())
        if match:
            return normalize_btih(match.group(1))
    return None


def to_magnet_uri(hash_or_magnet: str) -> str:
    """Return a provider-compatible magnet, retaining all extra parameters."""
    source = (hash_or_magnet or "").strip()
    if not source.lower().startswith("magnet:"):
        return f"magnet:?xt=urn:btih:{normalize_btih(source) or source}"
    parsed_hash = _btih_from_magnet(source)
    if not parsed_hash:
        return source
    # Rewrite only the xt=urn:btih value.  DMM deliberately keeps dn/tr/ws and
    # unknown parameters byte-for-byte, including their original encoding.
    return re.sub(
        r"(?i)(xt=urn:btih:)([^&]+)",
        lambda match: match.group(1) + parsed_hash,
        source,
        count=1,
    )


@dataclass(frozen=True)
class TorrentInput:
    kind: str  # "magnet" | "hash"
    source: str
    hash: str

    @property
    def display_name(self) -> str:
        if self.kind != "magnet":
            return self.hash
        _, _, query = self.source.partition("?")
        names = parse_qs(query, keep_blank_values=True).get("dn", [])
        return (names[0] if names else "").strip()[:500]

    @property
    def trackers(self) -> tuple[str, ...]:
        if self.kind != "magnet":
            return ()
        _, _, query = self.source.partition("?")
        values = parse_qs(query, keep_blank_values=True).get("tr", [])
        result: list[str] = []
        for value in values:
            tracker = value.strip()
            if tracker.startswith(("http://", "https://", "udp://")) and tracker not in result:
                result.append(tracker[:2000])
        return tuple(result)


def extract_torrent_inputs(text: str) -> list[TorrentInput]:
    """Parse pasted magnets and standalone hashes, deduplicated by v1 hash."""
    if not isinstance(text, str) or not text.strip():
        return []
    results: list[TorrentInput] = []
    seen: set[str] = set()

    def replace(source: str) -> str:
        parsed = _btih_from_magnet(source)
        if parsed and parsed not in seen:
            seen.add(parsed)
            results.append(TorrentInput("magnet", source.strip(), parsed))
        return " "

    without_magnets = MAGNET_REGEX.sub(lambda match: replace(match.group(0)), text)
    for match in HASH_IN_TEXT.finditer(without_magnets):
        normalized = match.group(0).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        results.append(TorrentInput("hash", normalized, normalized))
    return results


def extract_hashes(text: str) -> list[str]:
    return [item.hash for item in extract_torrent_inputs(text)]


def display_name_from_magnet(magnet: str) -> str:
    if not magnet.lower().startswith("magnet:"):
        return ""
    _, _, query = magnet.partition("?")
    names = parse_qs(query, keep_blank_values=True).get("dn", [])
    return (names[0] if names else "").strip()[:500]


def magnet_from_hash(infohash: str) -> str:
    normalized = normalize_hash(infohash)
    if not normalized:
        raise ValueError("infohash SHA-1 invalide")
    return f"magnet:?xt=urn:btih:{normalized}"


class TorrentParseError(ValueError):
    """A .torrent file is malformed or has no v1 info dictionary."""


MAX_TORRENT_BYTES = 5 * 1024 * 1024
MAX_TORRENT_FILES = 5_000
MAX_TORRENT_PATH = 1_024
_BENCODE_DEPTH = 64
_BENCODE_LENGTH = re.compile(rb"0|[1-9][0-9]*")
_SXXE = re.compile(
    r"(?i)(?:s(\d{1,2})[ ._-]?e(\d{1,3})|(\d{1,2})x(\d{1,3}))"
)


@dataclass(frozen=True)
class TorrentFile:
    """One physical file in a torrent, using the BEP-3 file index."""

    index: int
    path: str
    size_bytes: int
    is_video: bool

    def public(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "path": self.path,
            "size_bytes": self.size_bytes,
            "is_video": self.is_video,
        }


@dataclass(frozen=True)
class TorrentMetadata:
    """Parsed v1 metainfo, including the physical file list."""

    infohash: str
    name: str
    total_size: int
    trackers: tuple[str, ...]
    files: tuple[TorrentFile, ...]
    magnet_uri: str

    @property
    def display_name(self) -> str:
        return self.name or self.infohash

    def public(self) -> dict[str, Any]:
        return {
            "infohash": self.infohash,
            "name": self.display_name,
            "total_size": self.total_size,
            "trackers": list(self.trackers),
            "files": [file.public() for file in self.files],
        }


def _bdecode(
    data: bytes,
    position: int = 0,
    *,
    top: bool = False,
    info_span=None,
    depth: int = 0,
):
    """Decode one bencoded value and return ``(value, next_position)``.

    Only the top-level ``info`` value needs its original byte span because the
    v1 infohash is SHA-1 over exactly those bytes, not over a re-encoding.
    """
    if depth > _BENCODE_DEPTH:
        raise TorrentParseError("bencode trop profond")
    if position >= len(data):
        raise TorrentParseError("fichier torrent tronqué")
    marker = data[position : position + 1]
    if marker == b"i":
        end = data.find(b"e", position + 1)
        if end < 0:
            raise TorrentParseError("entier bencode incomplet")
        raw = data[position + 1 : end]
        if not raw or len(raw) > 20:
            raise TorrentParseError("entier bencode invalide")
        if not re.fullmatch(rb"(0|-?[1-9][0-9]*)", raw):
            raise TorrentParseError("entier bencode invalide")
        return int(raw), end + 1
    if marker in {b"l", b"d"}:
        position += 1
        items: list = []
        result: dict = {}
        seen_keys: set[bytes] = set()
        while position < len(data) and data[position : position + 1] != b"e":
            if marker == b"l":
                value, position = _bdecode(data, position, depth=depth + 1)
                items.append(value)
                continue
            key, position = _bdecode(data, position, depth=depth + 1)
            if not isinstance(key, bytes):
                raise TorrentParseError("clé bencode non textuelle")
            if key in seen_keys:
                raise TorrentParseError("clé bencode dupliquée")
            seen_keys.add(key)
            value_start = position
            if top and key == b"info" and info_span is not None:
                value, position = _bdecode(data, position, depth=depth + 1)
                info_span.append((value_start, position))
            else:
                value, position = _bdecode(data, position, depth=depth + 1)
            result[key] = value
        if position >= len(data):
            raise TorrentParseError("dictionnaire bencode incomplet")
        return (items if marker == b"l" else result), position + 1
    if marker == b"e":
        raise TorrentParseError("fin bencode inattendue")
    colon = data.find(b":", position)
    if colon < 0:
        raise TorrentParseError("chaîne bencode invalide")
    raw_length = data[position:colon]
    if not raw_length or len(raw_length) > 20:
        raise TorrentParseError("longueur bencode invalide")
    if not _BENCODE_LENGTH.fullmatch(raw_length):
        raise TorrentParseError("longueur bencode invalide")
    length = int(raw_length)
    if length < 0 or colon + 1 + length > len(data):
        raise TorrentParseError("chaîne bencode tronquée")
    return data[colon + 1 : colon + 1 + length], colon + 1 + length


def _torrent_trackers(decoded: dict) -> tuple[str, ...]:
    trackers: list[str] = []
    candidates = [decoded.get(b"announce")]
    announce_list = decoded.get(b"announce-list")
    if isinstance(announce_list, list):
        for tier in announce_list:
            if isinstance(tier, list):
                candidates.extend(tier)
    for candidate in candidates:
        if not isinstance(candidate, bytes):
            continue
        tracker = candidate.decode("utf-8", "replace").strip()
        if tracker.startswith(("http://", "https://", "udp://")) and tracker not in trackers:
            trackers.append(tracker[:2000])
    return tuple(trackers)


def _torrent_path(value: object) -> str:
    """Join the path components exactly as BEP-3 declares them."""
    if not isinstance(value, list):
        return ""
    parts: list[str] = []
    for part in value:
        if not isinstance(part, bytes):
            continue
        text = part.decode("utf-8", "replace").replace("\\", "/").strip()
        if text:
            parts.append(text)
    return "/".join(parts)[:MAX_TORRENT_PATH]


def parse_torrent_metadata(data: bytes) -> TorrentMetadata:
    """Parse a v1 .torrent into infohash, name, trackers and physical files.

    The infohash remains SHA-1 over the exact bytes of the ``info`` value.  File
    indexes are the original BEP-3 list indexes, so they can be handed to the
    Stremio Streaming Server unchanged.
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise TorrentParseError("fichier torrent vide")
    if len(data) > MAX_TORRENT_BYTES:
        raise TorrentParseError("fichier torrent trop volumineux")
    raw = bytes(data)
    span: list[tuple[int, int]] = []
    try:
        decoded, end = _bdecode(raw, 0, top=True, info_span=span)
    except (IndexError, RecursionError) as exc:
        raise TorrentParseError("fichier torrent illisible") from exc
    if end != len(raw):
        raise TorrentParseError("octets après le torrent")
    if not isinstance(decoded, dict):
        raise TorrentParseError("racine torrent invalide")
    info = decoded.get(b"info")
    if not isinstance(info, dict):
        raise TorrentParseError("dictionnaire info absent")
    if len(span) != 1:
        raise TorrentParseError("span info torrent invalide")
    infohash = hashlib.sha1(raw[span[0][0] : span[0][1]]).hexdigest()
    name_value = info.get(b"name")
    name = (
        name_value.decode("utf-8", "replace").strip()[:500]
        if isinstance(name_value, bytes)
        else ""
    )
    display_name = name or infohash

    files: list[TorrentFile] = []
    raw_files = info.get(b"files")
    if raw_files is not None:
        if not isinstance(raw_files, list):
            raise TorrentParseError("liste de fichiers torrent invalide")
        if len(raw_files) > MAX_TORRENT_FILES:
            raise TorrentParseError("trop de fichiers dans le torrent")
        for index, entry in enumerate(raw_files):
            if not isinstance(entry, dict):
                continue
            size = entry.get(b"length")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                continue
            path = _torrent_path(entry.get(b"path"))
            if not path:
                continue
            files.append(
                TorrentFile(
                    index=index,
                    path=path,
                    size_bytes=size,
                    is_video=is_video_path(path),
                )
            )
    else:
        size = info.get(b"length")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise TorrentParseError("taille du fichier torrent absente")
        files.append(
            TorrentFile(
                index=0,
                path=display_name[:MAX_TORRENT_PATH],
                size_bytes=size,
                is_video=is_video_path(display_name),
            )
        )
    if not files:
        raise TorrentParseError("aucun fichier valide dans le torrent")

    trackers = _torrent_trackers(decoded)
    parameters: list[tuple[str, str]] = []
    if display_name != infohash:
        parameters.append(("dn", display_name))
    parameters.extend(("tr", tracker) for tracker in trackers)
    magnet = f"magnet:?xt=urn:btih:{infohash}"
    if parameters:
        magnet += "&" + urlencode(parameters)
    return TorrentMetadata(
        infohash=infohash,
        name=display_name,
        total_size=sum(file.size_bytes for file in files),
        trackers=trackers,
        files=tuple(files),
        magnet_uri=magnet,
    )


def parse_torrent_bytes(data: bytes) -> TorrentInput:
    """Extract the v1 infohash, name and trackers from a .torrent file."""
    metadata = parse_torrent_metadata(data)
    return TorrentInput("magnet", metadata.magnet_uri, metadata.infohash)


def _file_view(file: TorrentFile | dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(file, TorrentFile):
        return file.public()
    if not isinstance(file, dict):
        return None
    try:
        index = int(file.get("index", file.get("file_index", -1)))
        size = int(file.get("size_bytes", file.get("size", 0)))
    except (TypeError, ValueError):
        return None
    path = str(file.get("path") or "").strip()[:MAX_TORRENT_PATH]
    if index < 0 or not path:
        return None
    return {
        "index": index,
        "path": path,
        "size_bytes": max(0, size),
        "is_video": bool(file.get("is_video", is_video_path(path))),
    }


def _basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _file_hint(path: str) -> tuple[int, int] | None:
    match = _SXXE.search(_basename(path))
    if match is None:
        return None
    season = match.group(1) or match.group(3)
    episode = match.group(2) or match.group(4)
    if season is None or episode is None:
        return None
    return int(season), int(episode)


def select_torrent_file(
    files: list[TorrentFile] | tuple[TorrentFile, ...] | list[dict[str, Any]],
    *,
    season: int | None = None,
    episode: int | None = None,
    filename: str = "",
    file_index: int | None = None,
) -> dict[str, Any] | None:
    """Choose one video file, never a subtitle/sample/readme.

    An explicit ``file_index`` wins only when it points at a video.  Filename
    and season/episode matches come next, then the largest video file.  The
    returned ``index`` is directly usable as Stremio ``fileIdx``.
    """
    normalized = [view for file in files if (view := _file_view(file)) is not None]
    videos = [file for file in normalized if file["is_video"]]
    if not videos:
        return None

    if file_index is not None:
        try:
            requested = int(file_index)
        except (TypeError, ValueError):
            requested = -1
        for file in videos:
            if file["index"] == requested:
                return {**file, "reason": "requested"}

    wanted = (filename or "").strip().casefold()
    if wanted:
        for file in videos:
            if _basename(file["path"]).casefold() == wanted:
                return {**file, "reason": "filename"}

    if season is not None and episode is not None:
        for file in videos:
            if _file_hint(file["path"]) == (int(season), int(episode)):
                return {**file, "reason": "season_episode"}

    largest = videos[0]
    for file in videos[1:]:
        if file["size_bytes"] > largest["size_bytes"]:
            largest = file
    return {**largest, "reason": "largest_video"}


def is_video_path(path: str) -> bool:
    lowered = (path or "").lower()
    return lowered.endswith(
        (
            ".mkv",
            ".mp4",
            ".m4v",
            ".avi",
            ".mov",
            ".wmv",
            ".webm",
            ".ts",
            ".m2ts",
            ".mpg",
            ".mpeg",
        )
    )


__all__ = [
    "SHA1_REGEX",
    "TorrentFile",
    "TorrentInput",
    "TorrentMetadata",
    "TorrentParseError",
    "display_name_from_magnet",
    "extract_hashes",
    "extract_torrent_inputs",
    "is_valid_hash",
    "is_video_path",
    "magnet_from_hash",
    "normalize_btih",
    "parse_torrent_bytes",
    "parse_torrent_metadata",
    "select_torrent_file",
    "normalize_hash",
    "to_magnet_uri",
]
