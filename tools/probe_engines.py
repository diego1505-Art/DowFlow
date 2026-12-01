"""Probe every configured engine with real film ids and print a table.

Usage:
    .venv/Scripts/python.exe tools/probe_engines.py [tt1375666 ...]

Each engine is queried through its own Stremio ``/stream`` route, exactly like
the configuration page does.  Nothing is invented: the script reports what the
engine answered, its latency and whether the returned streams are playable
(magnet/infoHash present).
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "data" / "dowflow-extension.json"
DEFAULT_IDS = [
    "tt1375666",
    "tt0111161",
    "tt0133093",
    "tt0120737",
    "tt6751668",
    "tt0068646",
    "tt0903747:1:2",
    "tt0944947:1:1",
]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def engines() -> list[tuple[str, str]]:
    engines = json.loads(CONFIG.read_text(encoding="utf-8"))["engines"]
    return [
        (name, str(cfg.get("url") or "").strip())
        for name, cfg in engines.items()
        if cfg.get("enabled")
    ]


def probe(url: str, media_type: str, item_id: str) -> dict:
    target = f"{url.rstrip('/')}/stream/{media_type}/{item_id}.json"
    started = time.perf_counter()
    try:
        with OPENER.open(
            urllib.request.Request(target, headers={"Accept": "application/json"}), timeout=30
        ) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace") or "null")
        elapsed = int((time.perf_counter() - started) * 1000)
    except urllib.error.HTTPError as exc:
        return {"ok": False, "ms": int((time.perf_counter() - started) * 1000),
                "count": 0, "playable": 0, "error": f"HTTP {exc.code}"}
    except Exception as exc:  # network, timeout, JSON
        return {"ok": False, "ms": int((time.perf_counter() - started) * 1000),
                "count": 0, "playable": 0, "error": str(exc)[:70]}

    streams = payload.get("streams") if isinstance(payload, dict) else (
        payload if isinstance(payload, list) else None
    )
    if streams is None:
        return {"ok": False, "ms": elapsed, "count": 0, "playable": 0,
                "error": "réponse sans liste de flux"}
    # A stream is playable when DowFlow can open it: a magnet/infoHash or an
    # HTTP URL (LooStream serves its own /moviebox/stream links, for example).
    playable = sum(
        1
        for stream in streams
        if isinstance(stream, dict)
        and (
            stream.get("infoHash")
            or str(stream.get("url") or "").startswith(("magnet:", "http://", "https://"))
        )
    )
    meta = (payload.get("meta") or {}) if isinstance(payload, dict) else {}
    return {
        "ok": True,
        "ms": int(meta.get("elapsed_ms") or elapsed),
        "count": len(streams),
        "playable": playable,
        "error": "; ".join(
            f"{item.get('provider') or item.get('engine')}: {item.get('message', '')[:40]}"
            for item in (meta.get("errors") or [])
        )[:80],
        "first": ((str(streams[0].get("title") or " ").splitlines() or [""])[-1][:70])
        if streams
        else "",
    }


def main(argv: list[str]) -> int:
    try:  # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ids = argv or DEFAULT_IDS
    found = engines()
    if not found:
        print("Aucun moteur activé dans data/dowflow-extension.json")
        return 1
    rows: list[tuple[str, str, dict]] = []
    for item_id in ids:
        # An id with an episode suffix (tt0903747:1:2) is a series.
        media_type = "series" if ":" in item_id else "movie"
        for name, url in found:
            result = probe(url, media_type, item_id)
            rows.append((item_id, name, result))
            state = (
                f"{result['count']} flux / {result['ms']} ms"
                if result["ok"]
                else f"échec · {result['ms']} ms"
            )
            print(f"{item_id:12} {name:10} {state}", flush=True)
    print()
    print("| Film | Moteur | Flux | Jouables | Latence | État |")
    print("| --- | --- | --- | --- | --- | --- |")
    for item_id, name, result in rows:
        if not result["ok"]:
            print(f"| {item_id} | {name} | 0 | 0 | {result['ms']} ms | ❌ {result['error']} |")
            continue
        print(
            f"| {item_id} | {name} | {result['count']} | {result['playable']} | "
            f"{result['ms']} ms | {'✅' if result['playable'] else '⚠️ 0 jouable'}"
            f"{' · ' + result['error'] if result['error'] else ''} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
