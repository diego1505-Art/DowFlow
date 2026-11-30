"""Stress-test every stream addon DowFlow uses, on a random pool of titles.

The pool is drawn at random from Cinemeta (a fixed seed, so a run can be
replayed) and mixes films with episodes of random series. Two phases:

    catalogue  asks every stream addon for every title and records how many
               streams came back, how many are playable, and the latency
    playback   picks up to --per-addon playable results per addon and really
               opens them: torrents through the local Streaming Server (cache
               dropped first, so the start is cold), direct links as is

Calendar, metadata and subtitle addons are deliberately left out.

Usage (DowFlow must be running):

    python tools/stress_film_addons.py --phase catalogue
    python tools/stress_film_addons.py --phase playback --per-addon 8
    python tools/stress_film_addons.py --phase both
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

STREAMING_SERVER = "http://127.0.0.1:11470"
CINEMETA = "https://v3-cinemeta.strem.io"
REQUEST_TIMEOUT = 25.0
PLAY_TIMEOUT = 60.0
SAMPLE_BYTES = 400_000
WORKERS = 12
# Some addons hand out signed CDN links that close the connection for anything
# that is not a browser (NoTorrent redirects, Hyper/Stravo CDNs). The pool is
# measured with the UA the DowFlow webview sends, not a curl one.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

# Fallback list, used only when the shared profile cannot be read. The real
# run always covers what is installed on the DowFlow profile (see
# installed_addons), never an addon the user uninstalled.
ADDONS = [
    ("Comet", "http://127.0.0.1:8000"),
    ("Torrentio", "https://torrentio.strem.fun"),
    ("AnimES", "https://pigamer37.alwaysdata.net"),
    ("Hyper", "https://hyper.stravo.site/local"),
    ("Stravo II", "https://v2.stravo.site/local"),
    ("TorrentClaw", "https://torrentclaw.com/api/stremio"),
]


PROFILE_FILE = Path(__file__).resolve().parents[1] / "film-library.json"


def installed_addons() -> list[tuple[str, str]]:
    """The addons really installed on the profile the app shares.

    DowFlow keeps the Stremio profile in film-library.json, so the test covers
    exactly the list the Installed page shows: metadata, subtitle and catalog
    only addons drop out later, when their manifest is asked for a stream
    resource.
    """
    try:
        stored = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return list(ADDONS)
    found: list[tuple[str, str]] = []
    for addon in (stored.get("profile") or {}).get("addons") or []:
        if not isinstance(addon, dict):
            continue
        url = str(addon.get("transportUrl") or "").rstrip("/")
        if not url:
            continue
        base = url[: -len("/manifest.json")] if url.endswith("/manifest.json") else url
        name = (addon.get("manifest") or {}).get("name") or base
        found.append((name, base))
    return found or list(ADDONS)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(url: str, timeout: float = REQUEST_TIMEOUT, retries: int = 2) -> dict:
    """GET a URL, waiting out a 429 (Torrentio and Hyper burst-limit the pool)."""
    started = time.monotonic()
    for attempt in range(retries + 1):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with _opener().open(request, timeout=timeout) as response:
                body = response.read()
                status = response.status
            return {"status": status, "seconds": round(time.monotonic() - started, 2), "body": body, "error": None}
        except urllib.error.HTTPError as error:
            if error.code == 429 and attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            return {"status": error.code, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": f"HTTP {error.code}"}
        except (urllib.error.URLError, OSError, ValueError) as error:
            return {"status": 0, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": str(error)}
    return {"status": 0, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": "epuise"}


def parse(result: dict):
    if result["error"]:
        return None
    try:
        return json.loads(result["body"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def playable(stream: dict) -> bool:
    if isinstance(stream.get("infoHash"), str) and stream["infoHash"]:
        return True
    url = stream.get("url")
    return isinstance(url, str) and url.startswith(("http://", "https://"))


SOURCES_PATTERN = re.compile(r"\U0001F464\s*(\d+)")
RESOLUTION_PATTERN = re.compile(r"\b(8k|4k|2k)\b|\b(\d{3,4})[pi]\b", re.IGNORECASE)
NAMED_RESOLUTIONS = {"8k": "4320", "4k": "2160", "2k": "1440"}


def _text(stream: dict) -> str:
    return f"{stream.get('name') or ''} {stream.get('title') or ''} {stream.get('description') or ''}"


def ui_order(streams: list[dict]) -> list[dict]:
    """The order the details page shows: resolution groups kept, sources sorted inside."""
    buckets: dict[str, list[dict]] = {}
    for index, stream in enumerate(streams):
        match = RESOLUTION_PATTERN.search(_text(stream))
        resolution = None
        if match is not None:
            resolution = NAMED_RESOLUTIONS.get(match.group(1).lower()) if match.group(1) else match.group(2)
        buckets.setdefault(resolution or f"?{index}", []).append(stream)

    def sources_key(stream: dict) -> tuple[int, int]:
        match = SOURCES_PATTERN.search(_text(stream))
        return (0, 0) if match is None else (1, -int(match.group(1)))

    ordered: list[dict] = []
    for bucket in buckets.values():
        ordered.extend(sorted(bucket, key=sources_key))
    return ordered


def cinemeta_catalog(kind: str, catalog: str, pages: int) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for page in range(pages):
        result = fetch(f"{CINEMETA}/catalog/{kind}/{catalog}/skip={page * 100}.json")
        payload = parse(result)
        if not payload:
            break
        metas = payload.get("metas") or []
        for meta in metas:
            title_id = meta.get("imdb_id") or meta.get("id") or ""
            if str(title_id).startswith("tt"):
                found.append((str(title_id), meta.get("name") or str(title_id)))
        if len(metas) < 100:
            break
    return found


def build_pool(movies: int, episodes: int, seed: int) -> list[tuple[str, str, str]]:
    """(type, id, label) for random films and random episodes."""
    rng = random.Random(seed)
    pool: list[tuple[str, str, str]] = []

    film_ids: list[tuple[str, str]] = []
    for catalog in ("top", "imdbRating"):
        film_ids.extend(cinemeta_catalog("movie", catalog, 2))
    film_ids = list(dict.fromkeys(film_ids))
    rng.shuffle(film_ids)
    for title_id, title in film_ids[:movies]:
        pool.append(("movie", title_id, title))

    series_ids: list[tuple[str, str]] = []
    for catalog in ("top", "imdbRating"):
        series_ids.extend(cinemeta_catalog("series", catalog, 2))
    series_ids = list(dict.fromkeys(series_ids))
    rng.shuffle(series_ids)

    taken = 0
    for series_id, title in series_ids:
        if taken >= episodes:
            break
        payload = parse(fetch(f"{CINEMETA}/meta/series/{series_id}.json"))
        videos = (payload or {}).get("meta", {}).get("videos") or []
        videos = [video for video in videos if video.get("season") and video.get("episode")]
        if not videos:
            continue
        rng.shuffle(videos)
        for video in videos:
            if taken >= episodes:
                break
            label = f"{title} S{video['season']}E{video['episode']}"
            pool.append(("series", f"{series_id}:{video['season']}:{video['episode']}", label))
            taken += 1

    return pool


def stream_types(base: str) -> set[str] | None:
    payload = parse(fetch(f"{base}/manifest.json"))
    if not payload:
        return None
    supported: set[str] = set()
    for entry in payload.get("resources") or []:
        if isinstance(entry, str):
            if entry == "stream":
                supported |= set(payload.get("types") or [])
        elif entry.get("name") == "stream":
            supported |= set(entry.get("types") or [])
    return supported


def catalogue_one(addon: str, base: str, kind: str, title_id: str, label: str) -> dict:
    result = fetch(f"{base}/stream/{kind}/{title_id}.json")
    payload = parse(result)
    streams = [stream for stream in (payload or {}).get("streams", []) if isinstance(stream, dict)]
    notices = sum(1 for stream in streams if (stream.get("behaviorHints") or {}).get("tcAction") == "notice")
    chosen = next((stream for stream in ui_order(streams) if playable(stream)), None)
    chosen_raw = next((stream for stream in streams if playable(stream)), None)
    return {
        "notices": notices,
        "chosen_raw": None if chosen_raw is None else {"infoHash": chosen_raw.get("infoHash"), "url": chosen_raw.get("url")},
        "addon": addon,
        "kind": kind,
        "id": title_id,
        "title": label,
        "status": result["status"],
        "seconds": result["seconds"],
        "count": len(streams),
        "playable": sum(1 for stream in streams if playable(stream)),
        "error": result["error"],
        "chosen": None if chosen is None else {
            "infoHash": chosen.get("infoHash"),
            "fileIdx": chosen.get("fileIdx") or 0,
            "url": chosen.get("url"),
            "name": (chosen.get("name") or "")[:80],
            "resolution": chosen.get("name") or chosen.get("description") or "",
        },
    }


def _cache_dir(info_hash: str) -> Path | None:
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        return None
    return Path(appdata) / "stremio" / "stremio-server" / "stremio-cache" / info_hash


def open_torrents() -> set[str]:
    """Hashes the Streaming Server still has open."""
    try:
        with urllib.request.urlopen(f"{STREAMING_SERVER}/stats.json", timeout=5) as response:
            stats = json.load(response)
    except (urllib.error.URLError, OSError, ValueError):
        return set()
    if not isinstance(stats, dict):
        return set()
    return {str(key).lower() for key in stats}


def drop_cache(info_hash: str) -> None:
    # Deleting the folder of a torrent the server is still writing makes it log
    # ENOENT and fail a playback that was fine; only a closed torrent is safe.
    if info_hash.lower() in open_torrents():
        return
    directory = _cache_dir(info_hash)
    if directory is not None and directory.exists():
        shutil.rmtree(directory, ignore_errors=True)


def play(check: dict, cold: bool, budget: float = 0.0) -> dict:
    """Open a stream and report when the first media byte arrived.

    ``budget`` caps the wait for that first byte: a title counts as started
    only if the player would have had something to show within that time.
    """
    chosen = check["chosen"] or {}
    if chosen.get("infoHash"):
        if cold:
            drop_cache(chosen["infoHash"])
        url = f"{STREAMING_SERVER}/{chosen['infoHash']}/{chosen.get('fileIdx') or 0}"
        route = "torrent"
    else:
        url = chosen.get("url") or ""
        route = "lien"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Range": f"bytes=0-{SAMPLE_BYTES - 1}"})
    started = time.monotonic()
    try:
        with _opener().open(request, timeout=budget if budget > 0 else PLAY_TIMEOUT) as response:
            first = response.read(64)
            first_byte = time.monotonic() - started
            received = len(first)
            if budget <= 0:
                while received < SAMPLE_BYTES:
                    chunk = response.read(min(262144, SAMPLE_BYTES - received))
                    if not chunk:
                        break
                    received += len(chunk)
        return {
            "addon": check["addon"], "title": check["title"], "id": check["id"], "route": route,
            "first_byte": round(first_byte, 2), "bytes": received,
            "seconds": round(time.monotonic() - started, 2), "error": None,
            "content_type": response.headers.get("Content-Type", ""),
        }
    except urllib.error.HTTPError as error:
        return {"addon": check["addon"], "title": check["title"], "id": check["id"], "route": route,
                "first_byte": None, "bytes": 0, "seconds": round(time.monotonic() - started, 2), "error": f"HTTP {error.code}"}
    except (urllib.error.URLError, OSError, ValueError) as error:
        message = f"no first byte in {budget:.1f}s" if budget > 0 else str(error)
        return {"addon": check["addon"], "title": check["title"], "id": check["id"], "route": route,
                "first_byte": None, "bytes": 0, "seconds": round(time.monotonic() - started, 2), "error": message}


def percentile(values: list[float], part: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(part * (len(ordered) - 1))))
    return ordered[index]


def run_playback(args, supported: list[tuple[str, str]], checks: list[dict], pool) -> int:
    if not checks:
        print("Fais tourner --phase catalogue d'abord: la lecture réutilise ses résultats.")
        return 1
    playback: list[dict] = []
    print("\n== Lecture ==\n")
    for name, _ in supported:
        candidates = [check for check in checks if check["addon"] == name and check.get("chosen")]
        # Alternate films and episodes so both are really opened.
        picked: list[dict] = []
        buckets: dict[str, list[dict]] = {"movie": [], "series": []}
        for check in candidates:
            if len(buckets[check["kind"]]) < args.per_addon // 2 + 1:
                buckets[check["kind"]].append(check)
        for index in range(args.per_addon):
            for kind in ("movie", "series"):
                if buckets[kind] and len(picked) < args.per_addon:
                    picked.append(buckets[kind].pop(0))
                    break
        if not picked:
            print(f"{name:<13} aucun flux à ouvrir")
            continue
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda check: play(check, not args.warm, args.budget), picked))
        ok = [result for result in results if not result["error"] and result["bytes"] > 0]
        first_bytes = [result["first_byte"] for result in ok if result["first_byte"] is not None]
        print(
            f"{name:<13} {len(ok)}/{len(results)} ouvertes"
            f"  1er octet p50 {percentile(first_bytes, 0.5):.1f}s"
            f"  max {max(first_bytes or [0]):.1f}s"
            f"  en {round(time.monotonic() - started, 1)} s"
        )
        for result in results:
            if result["error"] or result["bytes"] == 0:
                print(f"      ECHEC {result['route']:<7} {result['title'][:38]:<39} {str(result['error'])[:60]}")
        playback.extend(results)
    write_report(args, pool, checks, playback)
    return 0


def write_report(args, pool, checks: list[dict], playback: list[dict]) -> None:
    if not args.json:
        return
    path = Path(args.json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pool": pool, "checks": checks, "playback": playback}, indent=2), encoding="utf-8")
    print(f"\nDétail complet: {path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("catalogue", "playback", "both"), default="both")
    parser.add_argument("--movies", type=int, default=70, help="random films in the pool")
    parser.add_argument("--episodes", type=int, default=50, help="random episodes in the pool")
    parser.add_argument("--per-addon", type=int, default=8, help="videos really opened per addon")
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--warm", action="store_true", help="keep the torrent cache (no cold start)")
    parser.add_argument("--budget", type=float, default=0.0, help="seconds allowed for the first byte of each title (0 = read the sample)")
    parser.add_argument("--json", default="logs/addon-stress.json")
    args = parser.parse_args()

    saved = Path(args.json)
    restored = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
    if args.phase == "playback" and restored.get("pool"):
        pool = [tuple(entry) for entry in restored["pool"]]
        checks = restored.get("checks") or []
        addons = installed_addons()
        with ThreadPoolExecutor(max_workers=WORKERS) as executor:
            types = dict(zip([name for name, _ in addons], executor.map(lambda addon: stream_types(addon[1]), addons)))
        supported = [(name, base) for name, base in ADDONS if types.get(name)]
        print(f"Reprise de {len(checks)} requetes depuis {saved}")
        return run_playback(args, supported, checks, pool)

    print(f"Pool: {args.movies} films + {args.episodes} episodes (seed {args.seed})")
    pool = build_pool(args.movies, args.episodes, args.seed)
    print(f"  {sum(1 for kind, _, _ in pool if kind == 'movie')} films, "
          f"{sum(1 for kind, _, _ in pool if kind == 'series')} episodes\n")

    addons = installed_addons()
    print(f"Addons installés: {len(addons)}")
    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        types = dict(zip([name for name, _ in addons], executor.map(lambda addon: stream_types(addon[1]), addons)))

    supported = [(name, base) for name, base in addons if types.get(name)]
    for name, base in addons:
        if not types.get(name):
            print(f"  {name}: pas de resource stream, ignoré")

    checks: list[dict] = []
    if args.phase in ("catalogue", "both"):
        jobs = []
        for name, base in supported:
            kinds = types[name]
            for kind, title_id, label in pool:
                if kind in kinds or (kind == "series" and "series" in kinds):
                    jobs.append((name, base, kind, title_id, label))
        print(f"== Catalogue: {len(jobs)} requetes de flux ==")
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=WORKERS) as executor:
            checks = list(executor.map(lambda job: catalogue_one(*job), jobs))
        print(f"  termine en {round(time.monotonic() - started, 1)} s\n")

        print(f"{'addon':<13}{'repond':>9}{'avec flux':>11}{'flux tot':>10}{'pubs':>6}{'p50':>7}{'p95':>7}{'max':>7}  erreurs")
        for name, _ in supported:
            rows = [check for check in checks if check["addon"] == name]
            answered = [row for row in rows if not row["error"]]
            with_streams = [row for row in answered if row["count"] > 0]
            latencies = [row["seconds"] for row in answered]
            errors = [row["error"] for row in rows if row["error"]]
            print(
                f"{name:<13}{len(answered):>4}/{len(rows):<4}{len(with_streams):>8}/{len(rows):<4}"
                f"{sum(row['count'] for row in answered):>10}{sum(row.get('notices', 0) for row in answered):>6}"
                f"{percentile(latencies, 0.5):>7.2f}{percentile(latencies, 0.95):>7.2f}"
                f"{max(latencies or [0]):>7.2f}  {len(errors)}"
            )
            if errors:
                from collections import Counter
                for message, count in Counter(errors).most_common(3):
                    print(f"      x{count} {message[:110]}")

    if args.phase in ("playback", "both"):
        return run_playback(args, supported, checks, pool)
    write_report(args, pool, checks, [])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
