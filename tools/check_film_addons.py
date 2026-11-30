"""Check every addon shipped by DowFlow against a batch of titles.

For each addon the tool reads its manifest, keeps the resources it declares,
then asks it for the streams of every title and reports how many it returned,
how long the answer took and whether at least one stream can be played
(an infoHash for a torrent or an https URL for a direct link).

Usage (DowFlow must be running for the local addons):

    python tools/check_film_addons.py
    python tools/check_film_addons.py --movies tt0133093 tt1375666
    python tools/check_film_addons.py --json logs/film-addon-check.json
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# The addons DowFlow installs on the profile (src/common/dependencyAddons.js).
ADDONS = [
    ("Cinemeta", "https://v3-cinemeta.strem.io"),
    ("OpenSubtitles v3", "https://opensubtitles-v3.strem.io"),
    ("Local Files", "http://127.0.0.1:11470/local-addon"),
    ("Comet", "http://127.0.0.1:8000"),
    ("Torrentio", "https://torrentio.strem.fun"),
    ("AnimES", "https://pigamer37.alwaysdata.net"),
    ("My Lists", "https://mylistsaddon.com"),
    ("Hyper", "https://hyper.stravo.site/local"),
    ("Stravo II", "https://v2.stravo.site/local"),
]

# Well-known titles that were never opened in DowFlow (the library holds other
# ids), split by era so a catalogue regression shows up.
MOVIES = [
    ("tt0111161", "The Shawshank Redemption"),
    ("tt0068646", "The Godfather"),
    ("tt0110912", "Pulp Fiction"),
    ("tt0133093", "The Matrix"),
    ("tt0110413", "Léon: The Professional"),
    ("tt0120737", "The Lord of the Rings: The Fellowship of the Ring"),
    ("tt1375666", "Inception"),
    ("tt0816692", "Interstellar"),
    ("tt0468569", "The Dark Knight"),
    ("tt6751668", "Parasite"),
    ("tt4154796", "Avengers: Endgame"),
    ("tt15398776", "Oppenheimer"),
]

SERIES = [
    ("tt0903747", "Breaking Bad"),
    ("tt0944947", "Game of Thrones"),
]

REQUEST_TIMEOUT = 25.0
WORKERS = 10


def fetch(url: str, timeout: float = REQUEST_TIMEOUT) -> dict:
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": "DowFlow-addon-check"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        return {"status": error.code, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": f"HTTP {error.code}"}
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"status": 0, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": str(error)}
    return {"status": status, "seconds": round(time.monotonic() - started, 2), "body": body, "error": None}


def parse(result: dict) -> dict | None:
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


def addon_manifest(name: str, base: str) -> dict:
    result = fetch(f"{base}/manifest.json")
    manifest = parse(result)
    return {
        "name": name,
        "base": base,
        "ok": manifest is not None,
        "seconds": result["seconds"],
        "error": result["error"],
        "resources": manifest.get("resources", []) if manifest else [],
    }


def has_resource(manifest: dict, resource: str, kind: str) -> bool:
    for entry in manifest["resources"]:
        if isinstance(entry, str) and entry == resource:
            return True
        if isinstance(entry, dict) and entry.get("name") == resource:
            types = entry.get("types") or []
            return kind in types
    return False


def check_stream(manifest: dict, kind: str, title_id: str) -> dict:
    result = fetch(f"{manifest['base']}/stream/{kind}/{title_id}.json")
    payload = parse(result)
    streams = payload.get("streams", []) if isinstance(payload, dict) else []
    streams = [stream for stream in streams if isinstance(stream, dict)]
    return {
        "addon": manifest["name"],
        "status": result["status"],
        "seconds": result["seconds"],
        "count": len(streams),
        "playable": sum(1 for stream in streams if playable(stream)),
        "error": result["error"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--movies", nargs="*", default=[title_id for title_id, _ in MOVIES])
    parser.add_argument("--series", nargs="*", default=[title_id for title_id, _ in SERIES])
    parser.add_argument("--json", default="", help="write the full result to this path")
    args = parser.parse_args()

    names = {title_id: name for title_id, name in [*MOVIES, *SERIES]}
    titles = [("movie", title_id) for title_id in args.movies]
    titles += [("series", f"{title_id}:1:1") for title_id in args.series]

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        manifests = list(pool.map(lambda addon: addon_manifest(*addon), ADDONS))

    print("== Manifests ==")
    for manifest in manifests:
        state = "ok" if manifest["ok"] else f"ECHEC ({manifest['error']})"
        resources = ",".join(
            entry if isinstance(entry, str) else f"{entry.get('name')}[{'+'.join(entry.get('types') or [])}]"
            for entry in manifest["resources"]
        )
        print(f"  {manifest['name']:<18} {state:<28} {manifest['seconds']:>5.2f}s  {resources}")

    stream_addons = [
        manifest for manifest in manifests
        if manifest["ok"] and has_resource(manifest, "stream", "movie")
    ]
    print(f"\n== Streams ({len(titles)} titres x {len(stream_addons)} addons de streams) ==")

    jobs = [(manifest, kind, title_id) for kind, title_id in titles for manifest in stream_addons]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        checks = list(pool.map(lambda job: check_stream(*job), jobs))

    by_title: dict[str, list[dict]] = {}
    for check, (kind, title_id) in zip(checks, [job[1:] for job in jobs]):
        by_title.setdefault(f"{kind}:{title_id}", []).append(check)

    header = f"{'titre':<34}" + "".join(f"{manifest['name'][:11]:>13}" for manifest in stream_addons)
    print(header)
    for key, results in by_title.items():
        short_id = key.split(":", 1)[1].split(":")[0]
        label = f"{names.get(short_id, short_id)}"[:33]
        cells = "".join(f"{result['count']:>13}" if not result["error"] else f"{'ERR':>13}" for result in results)
        print(f"{label:<34}{cells}")

    print("\n== Bilan par addon ==")
    for manifest in stream_addons:
        results = [check for check in checks if check["addon"] == manifest["name"]]
        answered = [result for result in results if not result["error"]]
        with_streams = [result for result in answered if result["count"] > 0]
        unplayable = [result for result in with_streams if result["playable"] == 0]
        average = sum(result["seconds"] for result in answered) / len(answered) if answered else 0.0
        print(
            f"  {manifest['name']:<18} repond {len(answered)}/{len(results)}"
            f"  flux {len(with_streams)}/{len(results)}"
            f"  sans lien jouable {len(unplayable)}"
            f"  latence moy {average:.2f}s"
        )
        for result in results:
            if result["error"]:
                print(f"      {result['error'][:110]}")

    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"manifests": manifests, "checks": checks}, indent=2), encoding="utf-8")
        print(f"\nResultat complet: {path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
