#!/usr/bin/env python3
"""Live sweep through the DowFlow addon and every configured engine.

The unit test suite is offline.  This tool is the opposite: it takes real IMDb
movies from a public metadata catalog, asks each addon for streams, and
validates the answers.  It never invents a result: an empty answer is reported
as empty, a failure as a failure.

Examples
--------
    python tools/live_addon_sweep.py --limit 100
    python tools/live_addon_sweep.py --limit 20 --seed 42 --verbose

The report is written to ``logs/live-sweep-<timestamp>.json`` (logs/ is
git-ignored).  Exit code is 0 only when every movie received a valid HTTP/JSON
answer from the DowFlow addon; stream counts are reported, not asserted,
because a random catalog contains titles no engine can serve yet.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "data" / "dowflow-extension.json"
LOG_DIR = ROOT / "logs"
CINEMETA = "https://v3-cinemeta.strem.io/catalog/movie"
CATALOGS = (
    ("top", ""),
    ("year", ""),
    ("imdbRating", ""),
    ("top", "genre=Action"),
    ("top", "genre=Comedy"),
    ("top", "genre=Drama"),
    ("top", "genre=Horror"),
    ("top", "genre=Sci-Fi"),
    ("top", "genre=Thriller"),
    ("top", "genre=Animation"),
    ("top", "genre=Documentary"),
    ("imdbRating", "genre=Action"),
)
USER_AGENT = "DowFlowLiveSweep/1.0"


def safe_base(url: str) -> str:
    """Keep the origin and path shape, but never print credentials."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if path.count("/") > 1:
        path = "/<configured-path>"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def load_targets(config_path: Path, addon_url: str) -> tuple[list[dict], list[dict]]:
    """Read the live extension config and return (enabled, disabled) targets."""
    targets = [
        {
            "id": "dowflow",
            "label": "DowFlow (addon local)",
            "base": addon_url.rstrip("/"),
        }
    ]
    skipped: list[dict] = []
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"Config illisible ({config_path}): {exc}", file=sys.stderr)
        return targets, skipped

    for engine_id, engine in (config.get("engines") or {}).items():
        url = str(engine.get("url") or "").strip()
        enabled = bool(engine.get("enabled"))
        if enabled and url:
            targets.append(
                {
                    "id": engine_id,
                    "label": f"{engine_id} (moteur direct)",
                    "base": url.rstrip("/"),
                }
            )
        else:
            skipped.append(
                {
                    "id": engine_id,
                    "reason": "désactivé" if not enabled else "URL absente",
                }
            )
    return targets, skipped


async def fetch_catalog(client: httpx.AsyncClient, wanted: int) -> list[dict]:
    """Collect distinct movies from the public Cinemeta movie catalogs.

    Cinemeta ignores ``skip`` on these catalogs and returns at most 50 entries,
    so diversity comes from the year / rating / genre catalogs instead.
    """
    movies: list[dict] = []
    seen: set[str] = set()
    for catalog_id, extra in CATALOGS:
        if len(movies) >= wanted:
            break
        url = f"{CINEMETA}/{catalog_id}"
        if extra:
            url += f"/{extra}"
        try:
            response = await client.get(url + ".json", timeout=30.0)
            response.raise_for_status()
            metas = response.json().get("metas") or []
        except Exception as exc:  # noqa: BLE001 - one dead catalog must not stop the sweep
            print(f"  catalogue {catalog_id}/{extra or '-'} ignoré: {exc}", file=sys.stderr)
            continue
        added = 0
        for meta in metas:
            item_id = str(meta.get("id") or "")
            if not item_id.startswith("tt") or item_id in seen:
                continue
            seen.add(item_id)
            added += 1
            movies.append(
                {
                    "id": item_id,
                    "name": meta.get("name") or item_id,
                    "year": meta.get("year") or meta.get("releaseInfo") or "",
                }
            )
        print(f"  catalogue {catalog_id}/{extra or '-'}: +{added} films ({len(movies)} uniques)")
    return movies


def _validate_streams(payload: object) -> tuple[list[dict], int]:
    if isinstance(payload, dict):
        raw = payload.get("streams")
    elif isinstance(payload, list):
        raw = payload
    else:
        raise ValueError("réponse JSON sans objet ni liste")
    if not isinstance(raw, list):
        raise ValueError("champ streams absent ou invalide")
    streams = [stream for stream in raw if isinstance(stream, dict)]
    malformed = 0
    for stream in streams:
        has_target = bool(stream.get("url") or stream.get("infoHash") or stream.get("externalUrl"))
        if not stream.get("name") or not has_target:
            malformed += 1
    return streams, malformed


async def check_movie(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    target: dict,
    movie: dict,
    timeout: float,
) -> dict:
    url = f"{target['base']}/stream/movie/{movie['id']}.json"
    started = time.perf_counter()
    row = {
        "target": target["id"],
        "movie": movie["id"],
        "title": movie["name"],
        "year": movie["year"],
        "url": f"{safe_base(target['base'])}/stream/movie/{movie['id']}.json",
        "http_status": None,
        "ok": False,
        "count": 0,
        "malformed": 0,
        "aggregated": 0,
        "latency_ms": 0,
        "error": "",
        "sample": [],
    }
    async with semaphore:
        try:
            response = await client.get(url, timeout=timeout)
            row["http_status"] = response.status_code
            response.raise_for_status()
            streams, malformed = _validate_streams(response.json())
            aggregated = sum(
                1
                for stream in streams
                if (stream.get("behaviorHints") or {}).get("dowflowEngines")
            )
            row.update(ok=True, count=len(streams), malformed=malformed, aggregated=aggregated)
            row["sample"] = [
                {
                    "name": str(stream.get("name") or "")[:120],
                    "title": str(stream.get("title") or stream.get("description") or "")[:160],
                    "engines": (stream.get("behaviorHints") or {}).get("dowflowEngines") or [],
                }
                for stream in streams[:3]
            ]
        except Exception as exc:  # noqa: BLE001 - every failure is data here
            row["error"] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            row["latency_ms"] = int((time.perf_counter() - started) * 1000)
    return row


def percentile(values: list[float], fraction: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return int(ordered[index])


def summarize(rows: list[dict]) -> dict:
    latencies = [float(row["latency_ms"]) for row in rows if row["ok"]]
    return {
        "requests": len(rows),
        "http_ok": sum(1 for row in rows if row["ok"]),
        "non_empty": sum(1 for row in rows if row["ok"] and row["count"] > 0),
        "empty": sum(1 for row in rows if row["ok"] and row["count"] == 0),
        "errors": sum(1 for row in rows if not row["ok"]),
        "streams": sum(int(row["count"]) for row in rows),
        "malformed": sum(int(row["malformed"]) for row in rows),
        "aggregated": sum(int(row["aggregated"]) for row in rows),
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
        "max_latency_ms": int(max(latencies)) if latencies else 0,
        "movies_with_aggregated_streams": sum(1 for row in rows if row.get("aggregated")),
    }


async def check_manifests(client: httpx.AsyncClient, targets: list[dict]) -> dict:
    manifests = {}
    for target in targets:
        entry = {"ok": False, "id": "", "name": "", "version": "", "error": ""}
        try:
            response = await client.get(f"{target['base']}/manifest.json", timeout=15.0)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not payload.get("id"):
                raise ValueError("manifeste sans id")
            entry.update(
                ok=True,
                id=str(payload.get("id")),
                name=str(payload.get("name") or ""),
                version=str(payload.get("version") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
        manifests[target["id"]] = entry
    return manifests


async def main_async(args: argparse.Namespace) -> int:
    targets, skipped = load_targets(CONFIG_PATH, args.addon_url)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    limits = httpx.Limits(max_connections=16, max_keepalive_connections=8)
    async with httpx.AsyncClient(headers=headers, limits=limits, follow_redirects=True) as client:
        manifests = await check_manifests(client, targets)
        print("Manifestes :")
        for target in targets:
            manifest = manifests[target["id"]]
            state = "OK" if manifest["ok"] else f"ERREUR {manifest['error']}"
            print(f"  - {target['id']}: {state}")
        for target in skipped:
            print(f"  - {target['id']}: ignoré ({target['reason']})")

        catalog = await fetch_catalog(client, wanted=max(args.limit * 2, 150))
        if len(catalog) < args.limit:
            print(f"Catalogue trop court: {len(catalog)} films pour {args.limit} demandés", file=sys.stderr)
            return 2
        rng = random.Random(args.seed)
        movies = rng.sample(catalog, args.limit)
        print(
            f"\n{args.limit} films aléatoires (seed={args.seed}) sur {len(catalog)} du catalogue Cinemeta."
        )

        semaphores = {
            "dowflow": asyncio.Semaphore(max(1, args.addon_concurrency)),
        }
        for target in targets[1:]:
            semaphores[target["id"]] = asyncio.Semaphore(max(1, args.engine_concurrency))

        started = time.perf_counter()
        tasks = []
        for movie in movies:
            for target in targets:
                tasks.append(
                    check_movie(
                        client,
                        semaphores[target["id"]],
                        target,
                        movie,
                        timeout=args.timeout,
                    )
                )
        rows: list[dict] = []
        for completed, task in enumerate(asyncio.as_completed(tasks), start=1):
            rows.append(await task)
            if completed % 25 == 0 or completed == len(tasks):
                print(f"  {completed}/{len(tasks)} requêtes terminées...", flush=True)
        elapsed = time.perf_counter() - started

    by_target: dict[str, list[dict]] = {target["id"]: [] for target in targets}
    for row in rows:
        by_target[row["target"]].append(row)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "seed": args.seed,
        "limit": args.limit,
        "catalog": "Cinemeta (top, year, imdbRating, genres)",
        "elapsed_seconds": round(elapsed, 2),
        "targets": {
            target["id"]: {
                "label": target["label"],
                "base": safe_base(target["base"]),
                "manifest": manifests[target["id"]],
                "summary": summarize(by_target[target["id"]]),
            }
            for target in targets
        },
        "skipped": skipped,
        "movies": movies,
        "results": rows,
    }
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report_path = LOG_DIR / f"live-sweep-{stamp}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nDurée: {elapsed:.1f}s — rapport: {report_path.relative_to(ROOT)}")
    for target in targets:
        summary = report["targets"][target["id"]]["summary"]
        print(f"\n{target['label']}")
        print(
            f"  {summary['http_ok']}/{summary['requests']} réponses valides, "
            f"{summary['non_empty']} films avec flux, {summary['empty']} vides, "
            f"{summary['errors']} erreurs"
        )
        print(
            f"  {summary['streams']} flux, {summary['aggregated']} étiquetés par les moteurs, "
            f"{summary['malformed']} incomplets, "
            f"latence p50 {summary['latency_p50_ms']} ms / p95 {summary['latency_p95_ms']} ms"
        )

    dowflow = summarize(by_target["dowflow"])
    if args.verbose:
        for row in by_target["dowflow"]:
            if not row["ok"] or not row["count"]:
                print(
                    f"  {row['movie']} {row['title'][:40]!r}: "
                    f"{'ERREUR ' + row['error'] if not row['ok'] else 'aucun flux'} "
                    f"({row['latency_ms']} ms)"
                )

    return 0 if dowflow["http_ok"] == dowflow["requests"] and dowflow["errors"] == 0 else 1


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100, help="nombre de films (défaut: 100)")
    parser.add_argument("--seed", type=int, default=20261201, help="graine du tirage aléatoire")
    parser.add_argument("--addon-url", default="http://127.0.0.1:8090", help="URL de l'addon DowFlow")
    parser.add_argument("--timeout", type=float, default=45.0, help="timeout par requête (s)")
    parser.add_argument("--addon-concurrency", type=int, default=3)
    parser.add_argument("--engine-concurrency", type=int, default=6)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit doit être positif")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
