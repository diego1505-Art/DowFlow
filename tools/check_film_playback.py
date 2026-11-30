"""Open the first stream of each film through the local Streaming Server.

The stream list of an addon only proves that the catalogue answers. This tool
goes one step further: it takes the first playable stream of every film from
the requested addons and asks the Streaming Server for the first 400 KB, which
is what the player does when it starts. A torrent is reported as playing when
the server answers with the media bytes; a direct link is fetched as is.

Usage (DowFlow must be running):

    python tools/check_film_playback.py
    python tools/check_film_playback.py --films tt0133093 tt6751668
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request

STREAMING_SERVER = "http://127.0.0.1:11470"
ADDONS = [
    ("Torrentio", "https://torrentio.strem.fun"),
    ("Comet", "http://127.0.0.1:8000"),
]
FILMS = [
    ("tt0111161", "The Shawshank Redemption"),
    ("tt0068646", "The Godfather"),
    ("tt0110912", "Pulp Fiction"),
    ("tt0133093", "The Matrix"),
    ("tt1375666", "Inception"),
    ("tt6751668", "Parasite"),
]
SAMPLE_BYTES = 400_000
LIST_TIMEOUT = 30.0
PLAY_TIMEOUT = 60.0


def fetch(url: str, timeout: float, limit: int) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "DowFlow-playback-check"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            first = response.read(min(64, limit))
            first_byte = time.monotonic() - started
            rest = response.read(max(0, limit - len(first))) if limit > len(first) else b""
            return {
                "status": response.status,
                "type": response.headers.get("Content-Type", ""),
                "first_byte": round(first_byte, 2),
                "bytes": len(first) + len(rest),
                "body": first + rest,
                "error": None,
            }
    except urllib.error.HTTPError as error:
        return {"status": error.code, "type": "", "first_byte": None, "bytes": 0, "body": b"", "error": f"HTTP {error.code}"}
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"status": 0, "type": "", "first_byte": None, "bytes": 0, "body": b"", "error": str(error)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--films", nargs="*", default=[title_id for title_id, _ in FILMS])
    args = parser.parse_args()
    names = dict(FILMS)

    print(f"{'film':<30}{'addon':<11}{'flux':<9}{'statut':<8}{'type':<26}{'1er octet':>11}{'octets':>9}")
    opened = 0
    total = len(args.films) * len(ADDONS)
    for title_id in args.films:
        for addon, base in ADDONS:
            listing = fetch(f"{base}/stream/movie/{title_id}.json", LIST_TIMEOUT, 8_000_000)
            try:
                streams = json.loads(listing["body"]).get("streams", []) if listing["body"] else []
            except ValueError:
                streams = []
            streams = [stream for stream in streams if isinstance(stream, dict)]
            chosen = next((stream for stream in streams if stream.get("infoHash")), None)
            if chosen is None:
                chosen = next((stream for stream in streams if str(stream.get("url", "")).startswith("http")), None)
            if chosen is None:
                print(f"{names.get(title_id, title_id)[:29]:<30}{addon:<11}{'-':<9}{'aucun flux':<8}")
                continue
            if chosen.get("infoHash"):
                url = f"{STREAMING_SERVER}/{chosen['infoHash']}/{chosen.get('fileIdx', 0)}"
                kind = "torrent"
            else:
                url = chosen["url"]
                kind = "lien"
            result = fetch(url, PLAY_TIMEOUT, SAMPLE_BYTES)
            state = f"ERREUR {result['error']}" if result["error"] else str(result["status"])
            print(
                f"{names.get(title_id, title_id)[:29]:<30}{addon:<11}{kind:<9}{state:<8}"
                f"{result['type'][:25]:<26}{str(result['first_byte']):>11}{result['bytes']:>9}"
            )
            if not result["error"] and result["bytes"] > 0:
                opened += 1
    print(f"\n{opened}/{total} lectures ouvertes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
