"""Measure DowFlow Extension latency on a running local instance.

Read-only: it only issues HTTP requests and reads process metrics.  Results are
written to logs/audit-latency-<timestamp>.json so a before/after comparison is
possible.

    ./.venv/Scripts/python.exe tools/audit_latency.py
    ./.venv/Scripts/python.exe tools/audit_latency.py --compare logs/audit-latency-before.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

try:
    import psutil
except Exception:  # pragma: no cover - optional
    psutil = None

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8090"
COMET = "http://127.0.0.1:8000"

PAGES = ["/configure", "/dowflow", "/manifest.json", "/catalog/movie/dowflow-local-movies.json"]
APIS = [
    "/unified/status",
    "/system/status",
    "/delivery/status",
    "/api/config",
    "/health",
    "/reliability/status",
]
SEARCHES = [
    ("film", "/stream/movie/tt0012349.json"),
    ("serie", "/stream/series/tt8014982:1:1.json"),
]


def _pct(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return ordered[index]


def summarize(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "min": round(min(values), 1) if values else 0.0,
        "p50": round(statistics.median(values), 1) if values else 0.0,
        "p95": round(_pct(values, 0.95), 1),
        "max": round(max(values), 1) if values else 0.0,
        "mean": round(statistics.fmean(values), 1) if values else 0.0,
    }


def timed(client: httpx.Client, url: str) -> dict[str, Any]:
    """Return first-byte and total latency plus payload summary."""
    started = time.perf_counter()
    first = None
    body = b""
    try:
        with client.stream("GET", url) as response:
            for chunk in response.iter_bytes():
                if first is None:
                    first = time.perf_counter()
                body += chunk
            total = time.perf_counter()
            status = response.status_code
    except Exception as exc:  # network error is a measurement
        return {
            "error": str(exc)[:200],
            "total_ms": round((time.perf_counter() - started) * 1000, 1),
            "status": None,
        }
    streams = None
    if body[:1] in (b"{", b"["):
        try:
            payload = json.loads(body)
            if isinstance(payload, dict) and isinstance(payload.get("streams"), list):
                streams = len(payload["streams"])
        except ValueError:
            pass
    return {
        "status": status,
        "ttfb_ms": round(((first or total) - started) * 1000, 1),
        "total_ms": round((total - started) * 1000, 1),
        "bytes": len(body),
        "streams": streams,
    }


def measure(base: str, path: str, repeats: int, client: httpx.Client) -> dict[str, Any]:
    samples = [timed(client, f"{base}{path}") for _ in range(repeats)]
    ok = [item for item in samples if "error" not in item]
    return {
        "path": path,
        "status": ok[0]["status"] if ok else None,
        "bytes": ok[0]["bytes"] if ok else 0,
        "streams": ok[0].get("streams") if ok else None,
        "ttfb_ms": summarize([item["ttfb_ms"] for item in ok]),
        "total_ms": summarize([item["total_ms"] for item in ok]),
        "errors": [item["error"] for item in samples if "error" in item],
    }


def process_metrics() -> dict[str, Any]:
    if psutil is None:
        return {"error": "psutil absent"}
    result: dict[str, Any] = {}
    for process in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmdline = " ".join(process.info["cmdline"] or [])
            name = process.info["name"] or ""
        except Exception:
            continue
        key = None
        if "dowflow_extension" in cmdline:
            key = "dowflow_extension"
        elif "comet.main" in cmdline or "comet.main" in name:
            key = "comet"
        elif "wastream" in cmdline:
            key = "wastream"
        elif "dist/index.js" in cmdline and "loostream" in cmdline:
            key = "loostream"
        if key is None or key in result:
            continue
        try:
            info = process.as_dict(attrs=["cpu_percent", "memory_info"])
            result[key] = {
                "pid": process.pid,
                "cpu_percent": info["cpu_percent"],
                "rss_mb": round(info["memory_info"].rss / 1024**2, 1),
            }
        except Exception:
            continue
    return result


def cpu_sample(seconds: float = 4.0, interval: float = 0.5) -> dict[str, Any]:
    if psutil is None:
        return {"error": "psutil absent"}
    targets = {}
    for process in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmdline = " ".join(process.info["cmdline"] or [])
        except Exception:
            continue
        if "dowflow_extension" in cmdline and "dowflow_extension" not in targets:
            targets["dowflow_extension"] = process
        elif "comet.main" in cmdline and "comet" not in targets:
            targets["comet"] = process
    for process in targets.values():
        process.cpu_percent(interval=None)
    peak = {name: 0.0 for name in targets}
    total = {name: 0.0 for name in targets}
    rounds = max(1, int(seconds / interval))
    for _ in range(rounds):
        time.sleep(interval)
        for name, process in targets.items():
            try:
                value = process.cpu_percent(interval=None)
            except Exception:
                continue
            peak[name] = max(peak[name], value)
            total[name] += value
    return {
        "seconds": seconds,
        "peak_cpu_percent": {name: round(value, 1) for name, value in peak.items()},
        "mean_cpu_percent": {
            name: round(value / rounds, 1) for name, value in total.items()
        },
        "rss_mb": {
            name: round(process.memory_info().rss / 1024**2, 1)
            for name, process in targets.items()
        },
    }


def local_stages(comet_payload: dict[str, Any], repeats: int = 30) -> dict[str, Any]:
    """Time the local fusion/ranking stages on a real Comet payload."""
    import sys

    sys.path.insert(0, str(ROOT))
    from dowflow_extension.core.ranking import filter_streams, rank_streams
    from dowflow_extension.delivery.config import PreferencesConfig
    from dowflow_extension.engines.normalize import normalize_streams

    preferences = PreferencesConfig()
    raw = comet_payload.get("streams") if isinstance(comet_payload, dict) else comet_payload
    streams = normalize_streams(raw or [], engine="comet", label="Comet", max_streams=200)
    filter_ms: list[float] = []
    rank_ms: list[float] = []
    for _ in range(repeats):
        started = time.perf_counter()
        filtered = filter_streams(streams, preferences)
        filter_ms.append((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        rank_streams(
            filtered,
            preferences,
            engine_priorities={"comet": 100},
            latency_ms={"comet": 250},
            reliability={},
        )
        rank_ms.append((time.perf_counter() - started) * 1000)
    return {
        "streams": len(streams),
        "filter_ms": summarize(filter_ms),
        "rank_ms": summarize(rank_ms),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--compare", default="", help="JSON audit to compare against")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base": BASE,
        "pages": {},
        "apis": {},
        "searches": {},
        "direct_engines": {},
        "local_stages": {},
        "cpu_idle": {},
        "processes": {},
        "cold_start": {},
    }

    # A cold client: no connection reuse at all (models a new page load).
    with httpx.Client(timeout=120.0, trust_env=False) as cold, httpx.Client(
        timeout=120.0, trust_env=False
    ) as warm:
        report["cold_start"]["configure"] = timed(cold, f"{BASE}/configure")
        report["cold_start"]["dowflow"] = timed(cold, f"{BASE}/dowflow")

        for path in PAGES:
            report["pages"][path] = measure(BASE, path, args.repeats, warm)
        for path in APIS:
            report["apis"][path] = measure(BASE, path, args.repeats, warm)
        for label, path in SEARCHES:
            report["searches"][label] = measure(BASE, path, max(2, args.repeats - 2), warm)

        for path in ("/manifest.json", "/stream/movie/tt0012349.json"):
            report["direct_engines"][path] = measure(COMET, path, 3, warm)
            direct = report["direct_engines"][path]
            direct["note"] = "client persistant (connexion réutilisée)"

        with httpx.Client(timeout=60.0, trust_env=False) as one_shot:
            fresh = [timed(one_shot, f"{BASE}/configure") for _ in range(3)]
        report["pages"]["/configure (client neuf à chaque appel)"] = {
            "total_ms": summarize([item["total_ms"] for item in fresh]),
            "ttfb_ms": summarize([item["ttfb_ms"] for item in fresh]),
        }

        try:
            payload = httpx.get(f"{COMET}/stream/movie/tt0012349.json", timeout=60.0, trust_env=False).json()
            report["local_stages"] = local_stages(payload)
        except Exception as exc:
            report["local_stages"] = {"error": str(exc)[:200]}

    report["processes"] = process_metrics()
    report["cpu_idle"] = cpu_sample()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.output) if args.output else ROOT / "logs" / f"audit-latency-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Audit écrit dans {out}\n")
    print(f"{'endpoint':46} {'p50':>8} {'p95':>8} {'ttfb p50':>10} {'n':>3} {'flux':>5}")
    for group in ("pages", "apis", "searches"):
        for path, item in report[group].items():
            total = item.get("total_ms", {})
            if not total:
                continue
            print(
                f"{path[:46]:46} {total['p50']:>8} {total['p95']:>8} "
                f"{item.get('ttfb_ms', {}).get('p50', 0):>10} {total['n']:>3} "
                f"{str(item.get('streams')):>5}"
            )
    for path, item in report["direct_engines"].items():
        total = item.get("total_ms", {})
        print(f"Comet {path[:40]:40} {total.get('p50', 0):>8} {total.get('p95', 0):>8}")
    stages = report["local_stages"]
    if "filter_ms" in stages:
        print(
            f"\nFusion/classement local ({stages['streams']} flux) : "
            f"filtre p50 {stages['filter_ms']['p50']} ms, "
            f"classement p50 {stages['rank_ms']['p50']} ms"
        )
    print(f"CPU idle : {report['cpu_idle']}")

    if args.compare:
        try:
            before = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"\nComparaison impossible : {exc}")
            return 0
        print("\nComparaison avant/après (p50 total) :")
        for group in ("pages", "apis", "searches"):
            for path, item in report[group].items():
                old = (before.get(group) or {}).get(path, {}).get("total_ms", {}).get("p50")
                new = item.get("total_ms", {}).get("p50")
                if old and new:
                    print(f"  {path:44} {old:>8} -> {new:>8} ms  ({new - old:+.1f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
