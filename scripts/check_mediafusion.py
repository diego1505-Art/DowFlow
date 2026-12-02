#!/usr/bin/env python3
"""Probe a running MediaFusion sidecar without importing DowFlow.

This is deliberately separate from the unit-test stub: it contacts the real
Rust API, validates the manifest and performs one stream request. It exits
non-zero when the service is not reachable or does not speak the Stremio
protocol.

Usage:
    python scripts/check_mediafusion.py
    python scripts/check_mediafusion.py --url http://127.0.0.1:8010/<secret>/manifest.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

DEFAULT_URL = os.environ.get("MEDIAFUSION_URL", "http://127.0.0.1:8010")
TEST_IMDB_ID = "tt0012349"  # The Kid (1921), stable public metadata.


def _get_json(url: str, timeout: float) -> tuple[int, object]:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "DowFlow-MediaFusion-Probe/1"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(2_000_000)
        return response.status, json.loads(raw.decode("utf-8"))


def _base(url: str) -> tuple[str, str]:
    base = url.strip().rstrip("/")
    if base.endswith("/manifest.json"):
        base = base[: -len("/manifest.json")]
    parts = urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("URL MediaFusion invalide")
    origin = f"{parts.scheme}://{parts.netloc}"
    return origin, base


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vérifie une instance MediaFusion réelle")
    parser.add_argument("--url", default=DEFAULT_URL, help="base ou manifeste MediaFusion")
    parser.add_argument("--timeout", type=float, default=15.0)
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
        "stream": None,
        "ok": False,
    }
    try:
        status, health = _get_json(f"{origin}/health", args.timeout)
        result["health"] = {"status": status, "payload": health}
        status, manifest = _get_json(f"{base}/manifest.json", args.timeout)
        if not isinstance(manifest, dict):
            raise ValueError("manifeste non objet")
        result["manifest"] = {
            "status": status,
            "id": manifest.get("id"),
            "name": manifest.get("name"),
            "version": manifest.get("version"),
            "types": manifest.get("types"),
            "resources": manifest.get("resources"),
        }
        status, streams = _get_json(
            f"{base}/stream/movie/{TEST_IMDB_ID}.json", args.timeout
        )
        stream_list = streams.get("streams") if isinstance(streams, dict) else None
        if not isinstance(stream_list, list):
            raise ValueError("réponse stream sans liste 'streams'")
        result["stream"] = {
            "status": status,
            "count": len(stream_list),
            "sample": [
                {
                    "name": item.get("name"),
                    "title": str(item.get("title") or "")[:160],
                }
                for item in stream_list[:3]
                if isinstance(item, dict)
            ],
        }
        result["ok"] = bool(result["health"] and result["manifest"])
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
