"""Map Debrid provider files to the authoritative BEP-3 file list.

A provider reports its own files (and its own file ids).  Those ids are *not*
Stremio ``fileIdx`` values: only the original torrent file list may be used as
``fileIdx``.  This module builds an explicit, auditable correspondence between
the two lists using the normalized path and the size, and refuses to guess
when several files could match.

Rules:

* the exact normalized path wins, then a path suffix (providers often prefix
  the torrent name), then the basename;
* a known size must agree, otherwise the provider file is left unmatched;
* two provider files claiming the same BEP-3 index make both ambiguous;
* an ambiguous or unmatched provider file never receives a BEP-3 index, so it
  can never be served as the wrong ``fileIdx``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import unquote

MATCH_PATH_SIZE = "path_size"
MATCH_SUFFIX_SIZE = "suffix_size"
MATCH_BASENAME_SIZE = "basename_size"
MATCH_PATH = "path"
MATCH_AMBIGUOUS = "ambiguous"
MATCH_UNMATCHED = "unmatched"
MATCH_EXPLICIT = "explicit"

# Kinds that are safe to expose to Stremio as a mapped BEP-3 file.
CONFIRMED_MATCHES = frozenset(
    {MATCH_PATH_SIZE, MATCH_SUFFIX_SIZE, MATCH_BASENAME_SIZE, MATCH_PATH, MATCH_EXPLICIT}
)


@dataclass(frozen=True)
class ProviderMapping:
    provider_file_id: str
    path: str
    size_bytes: int
    bep3_index: int | None
    kind: str
    reason: str = ""

    @property
    def confirmed(self) -> bool:
        return self.bep3_index is not None and self.kind in CONFIRMED_MATCHES

    def public(self) -> dict[str, Any]:
        return {
            "provider_file_id": self.provider_file_id,
            "path": self.path,
            "size_bytes": self.size_bytes,
            "file_index": self.bep3_index,
            "mapping": self.kind,
            "reason": self.reason,
        }


def normalize_path(value: Any) -> str:
    """Normalize a torrent path without losing its meaningful components."""
    text = unquote(str(value or "")).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = "/".join(part for part in text.split("/") if part not in {"", "."})
    return text.casefold()


def basename(value: Any) -> str:
    return normalize_path(value).rsplit("/", 1)[-1]


def _bep3_views(files: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    views: list[dict[str, Any]] = []
    for file in files:
        if not isinstance(file, dict):
            continue
        try:
            index = int(file.get("index", file.get("file_index", -1)))
            size = int(file.get("size_bytes", file.get("size", 0)) or 0)
        except (TypeError, ValueError):
            continue
        path = str(file.get("path") or "")
        if index < 0 or not path:
            continue
        views.append(
            {
                "index": index,
                "path": path,
                "size_bytes": max(0, size),
                "normalized": normalize_path(path),
                "basename": basename(path),
            }
        )
    return views


def _candidates(
    entry: dict[str, Any], bep3: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], str]:
    normalized = entry["normalized"]
    if normalized:
        exact = [file for file in bep3 if file["normalized"] == normalized]
        if exact:
            return exact, MATCH_PATH_SIZE
        suffix = [
            file
            for file in bep3
            if file["normalized"]
            and normalized.endswith("/" + file["normalized"])
        ]
        if suffix:
            return suffix, MATCH_SUFFIX_SIZE
    if entry["basename"]:
        same_name = [file for file in bep3 if file["basename"] == entry["basename"]]
        if same_name:
            return same_name, MATCH_BASENAME_SIZE
    return [], MATCH_UNMATCHED


def map_provider_files(
    bep3_files: Iterable[dict[str, Any]],
    provider_files: Iterable[dict[str, Any]],
) -> list[ProviderMapping]:
    """Return one mapping per provider file, in the provider's own order."""
    bep3 = _bep3_views(bep3_files)
    entries: list[dict[str, Any]] = []
    for item in provider_files:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or item.get("name") or "").strip()[:2000]
        try:
            size = max(0, int(item.get("size_bytes", item.get("size", 0)) or 0))
        except (TypeError, ValueError):
            size = 0
        provider_file_id = str(
            item.get("provider_file_id") or item.get("id") or item.get("index") or ""
        ).strip()
        entries.append(
            {
                "provider_file_id": provider_file_id,
                "path": path,
                "size_bytes": size,
                "normalized": normalize_path(path),
                "basename": basename(path),
            }
        )

    results: list[dict[str, Any]] = []
    for entry in entries:
        candidates, kind = _candidates(entry, bep3)
        reason = ""
        if not candidates:
            results.append(
                {
                    **entry,
                    "bep3_index": None,
                    "kind": MATCH_UNMATCHED,
                    "reason": "aucun fichier BEP-3 ne correspond",
                }
            )
            continue

        sized = candidates
        if len(candidates) > 1 and entry["size_bytes"] > 0:
            same_size = [
                file
                for file in candidates
                if file["size_bytes"] == entry["size_bytes"]
            ]
            if same_size:
                sized = same_size

        if len(sized) > 1:
            results.append(
                {
                    **entry,
                    "bep3_index": None,
                    "kind": MATCH_AMBIGUOUS,
                    "reason": f"{len(sized)} fichiers BEP-3 correspondent",
                }
            )
            continue

        match = sized[0]
        if (
            entry["size_bytes"] > 0
            and match["size_bytes"] > 0
            and entry["size_bytes"] != match["size_bytes"]
        ):
            results.append(
                {
                    **entry,
                    "bep3_index": None,
                    "kind": MATCH_UNMATCHED,
                    "reason": (
                        f"taille différente ({entry['size_bytes']} != "
                        f"{match['size_bytes']})"
                    ),
                }
            )
            continue

        results.append(
            {
                **entry,
                "bep3_index": match["index"],
                "kind": kind,
                "reason": reason,
            }
        )

    # Two provider files mapping to the same BEP-3 file is ambiguous: serving
    # either URL would be a guess about which one the torrent index names.
    claims: dict[int, list[int]] = {}
    for position, result in enumerate(results):
        index = result["bep3_index"]
        if index is not None:
            claims.setdefault(int(index), []).append(position)
    for index, positions in claims.items():
        if len(positions) < 2:
            continue
        for position in positions:
            results[position] = {
                **results[position],
                "bep3_index": None,
                "kind": MATCH_AMBIGUOUS,
                "reason": f"plusieurs fichiers provider pour l'index BEP-3 {index}",
            }

    return [
        ProviderMapping(
            provider_file_id=result["provider_file_id"],
            path=result["path"],
            size_bytes=result["size_bytes"],
            bep3_index=result["bep3_index"],
            kind=result["kind"],
            reason=result["reason"],
        )
        for result in results
    ]


__all__ = [
    "CONFIRMED_MATCHES",
    "MATCH_AMBIGUOUS",
    "MATCH_BASENAME_SIZE",
    "MATCH_EXPLICIT",
    "MATCH_PATH",
    "MATCH_PATH_SIZE",
    "MATCH_SUFFIX_SIZE",
    "MATCH_UNMATCHED",
    "ProviderMapping",
    "basename",
    "map_provider_files",
    "normalize_path",
]
