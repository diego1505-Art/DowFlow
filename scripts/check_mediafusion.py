#!/usr/bin/env python3
"""Probe a running MediaFusion sidecar without importing DowFlow.

This is deliberately separate from the unit-test stub: it contacts the real
Rust API, validates the manifest, performs one catalog search and one stream
request. It exits non-zero when the service is not reachable or does not speak
the Stremio protocol.

Usage:
    python scripts/check_mediafusion.py
    python scripts/check_mediafusion.py --url http://127.0.0.1:8010/<secret>/manifest.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

DEFAULT_URL = os.environ.get("MEDIAFUSION_URL", "http://127.0.0.1:8010")
TEST_IMDB_ID = "tt0012349"  # The Kid (1921), stable public metadata.
TEST_SEARCH = "The Kid"
# MediaFusion always registers this movie catalog; a profile may hide it from
# the manifest while the route still works, so it is only a fallback.
FALLBACK_SEARCH_CATALOG = "mediafusion_search_movies"


def _get(url: str, timeout: float) -> tuple[int, str, int]:
    started = time.perf_counter()
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "DowFlow-MediaFusion-Probe/1"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(2_000_000)
        elapsed = int((time.perf_counter() - started) * 1000)
        return response.status, raw.decode("utf-8", "replace"), elapsed


def _json(text: str, label: str) -> dict:
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{label} non JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} non objet")
    return payload


def _base(url: str) -> tuple[str, str]:
    base = url.strip().rstrip("/")
    if base.endswith("/manifest.json"):
        base = base[: -len("/manifest.json")]
    parts = urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("URL MediaFusion invalide")
    origin = f"{parts.scheme}://{parts.netloc}"
    return origin, base


def _search_catalog(manifest: dict) -> tuple[str, bool]:
    """Return (catalog id, advertised in the manifest)."""
    catalogs = manifest.get("catalogs")
    if isinstance(catalogs, list):
        for catalog in catalogs:
            if not isinstance(catalog, dict) or catalog.get("type") != "movie":
                continue
            extra = catalog.get("extra")
            names = (
                {entry.get("name") for entry in extra if isinstance(entry, dict)}
                if isinstance(extra, list)
                else set()
            )
            if "search" in names:
                catalog_id = str(catalog.get("id") or "")
                if catalog_id:
                    return catalog_id, True
    return FALLBACK_SEARCH_CATALOG, False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vérifie une instance MediaFusion réelle")
    parser.add_argument("--url", default=DEFAULT_URL, help="base ou manifeste MediaFusion")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--search", default=TEST_SEARCH, help="termes du test de recherche")
    args = parser.parse_args(argv)

    try:
        origin, base = _base(args.url)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2

    result: dict[str, object] = {
        "base": base,
        "health": None,
        "manifest": None,
        "search": None,
        "stream": None,
        "ok": False,
    }
    try:
        status, text, elapsed = _get(f"{origin}/health", args.timeout)
        result["health"] = {
            "status": status,
            "body": text[:200],
            "timings_ms": elapsed,
        }

        status, text, elapsed = _get(f"{base}/manifest.json", args.timeout)
        manifest = _json(text, "manifeste")
        result["manifest"] = {
            "status": status,
            "id": manifest.get("id"),
            "name": manifest.get("name"),
            "version": manifest.get("version"),
            "types": manifest.get("types"),
            "resources": manifest.get("resources"),
            "timings_ms": elapsed,
        }

        catalog_id, advertised = _search_catalog(manifest)
        status, text, elapsed = _get(
            f"{base}/catalog/movie/{quote(catalog_id, safe='')}.json"
            f"?search={quote(args.search)}",
            args.timeout,
        )
        catalog = _json(text, "catalogue")
        metas = catalog.get("metas")
        if not isinstance(metas, list):
            raise ValueError("réponse catalogue sans liste 'metas'")
        result["search"] = {
            "status": status,
            "catalog": catalog_id,
            "advertised": advertised,
            "term": args.search,
            "count": len(metas),
            "sample": [
                {"id": item.get("id"), "name": item.get("name")}
                for item in metas[:3]
                if isinstance(item, dict)
            ],
            "timings_ms": elapsed,
        }

        status, text, elapsed = _get(
            f"{base}/stream/movie/{TEST_IMDB_ID}.json", args.timeout
        )
        streams = _json(text, "flux")
        stream_list = streams.get("streams")
        if not isinstance(stream_list, list):
            raise ValueError("réponse stream sans liste 'streams'")
        playable = [
            item
            for item in stream_list
            if isinstance(item, dict)
            and (item.get("url") or item.get("externalUrl") or item.get("infoHash"))
        ]
        result["stream"] = {
            "status": status,
            "count": len(stream_list),
            "playable": len(playable),
            "sample": [
                {
                    "name": item.get("name"),
                    "title": str(item.get("title") or "")[:160],
                }
                for item in stream_list[:3]
                if isinstance(item, dict)
            ],
            "timings_ms": elapsed,
        }
        result["ok"] = bool(
            result["health"] and result["manifest"] and result["search"] and result["stream"]
        )
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
