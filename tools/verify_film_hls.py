"""Replay the player's exact HLS sequence on a real torrent.

The player never reads a torrent directly: it probes the stream through
`/hlsv2/probe`, asks for a master playlist, then for the per-track playlists and
the segments. A Streaming Server whose FFmpeg cannot start fails every one of
those calls ("Probe process exited with code: 1", "stream ended") and the
player shows "Error occurred when downloading". This tool repeats that sequence
on a real film so the fixed chain can be checked without watching anything.

Usage (DowFlow must be running):

    python tools/verify_film_hls.py
    python tools/verify_film_hls.py --imdb tt1375666 tt0111161
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

STREAMING_SERVER = "http://127.0.0.1:11470"
COMET = "http://127.0.0.1:8000"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
FILMS = [("tt1375666", "Inception"), ("tt0111161", "Shawshank")]

PROBE_TIMEOUT = 45.0
PLAYLIST_TIMEOUT = 45.0
SEGMENT_TIMEOUT = 60.0
CACHE_DROP = True

SEEDS_PATTERN = re.compile(r"\U0001F464\s*(\d+)")


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(url: str, timeout: float, limit: int = 4_000_000) -> dict:
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _opener().open(request, timeout=timeout) as response:
            body = response.read(limit)
            return {"status": response.status, "seconds": round(time.monotonic() - started, 2), "body": body, "error": None}
    except urllib.error.HTTPError as error:
        return {"status": error.code, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": f"HTTP {error.code}"}
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"status": 0, "seconds": round(time.monotonic() - started, 2), "body": b"", "error": str(error)}


def best_torrent(imdb_id: str) -> dict | None:
    """The first seeded torrent Comet returns, which is what the UI lists first."""
    listing = get(f"{COMET}/stream/movie/{imdb_id}.json", timeout=25)
    if listing["error"]:
        return None
    try:
        streams = json.loads(listing["body"].decode("utf-8")).get("streams") or []
    except (UnicodeDecodeError, ValueError):
        return None
    torrents = [stream for stream in streams if isinstance(stream, dict) and stream.get("infoHash")]
    if not torrents:
        return None

    def seeds(stream: dict) -> int:
        match = SEEDS_PATTERN.search(f"{stream.get('title') or ''} {stream.get('description') or ''}")
        return int(match.group(1)) if match else 0

    return max(torrents, key=seeds)


def quoted(url: str) -> str:
    return urllib.parse.quote(url, safe="")


def verify(imdb_id: str, label: str) -> dict:
    torrent = best_torrent(imdb_id)
    if torrent is None:
        return {"id": imdb_id, "title": label, "step": "flux", "ok": False, "detail": "aucun torrent"}
    media = f"{STREAMING_SERVER}/{torrent['infoHash']}/{int(torrent.get('fileIdx') or 0)}"
    steps: list[dict] = []

    probe = get(f"{STREAMING_SERVER}/hlsv2/probe?mediaURL={quoted(media)}", timeout=PROBE_TIMEOUT)
    probe_ok = probe["error"] is None and b'"streams"' in probe["body"]
    steps.append({"step": "probe", "ok": probe_ok, "seconds": probe["seconds"], "detail": probe["error"] or f"{len(probe['body'])} o"})
    if not probe_ok:
        return {"id": imdb_id, "title": label, "steps": steps, "ok": False}

    master_url = (
        f"{STREAMING_SERVER}/hlsv2/verify/master.m3u8?mediaURL={quoted(media)}"
        "&videoCodecs=h264&audioCodecs=aac&maxAudioChannels=2"
    )
    master = get(master_url, timeout=PLAYLIST_TIMEOUT)
    master_ok = master["error"] is None and b"#EXTM3U" in master["body"]
    steps.append({"step": "master", "ok": master_ok, "seconds": master["seconds"], "detail": master["error"] or f"{len(master['body'])} o"})
    if not master_ok:
        return {"id": imdb_id, "title": label, "steps": steps, "ok": False}

    text = master["body"].decode("utf-8", "replace")
    video = next((line for line in text.splitlines() if line.startswith("video") and ".m3u8" in line), "")
    if not video:
        steps.append({"step": "playlist vidéo", "ok": False, "seconds": 0.0, "detail": "absente du master"})
        return {"id": imdb_id, "title": label, "steps": steps, "ok": False}

    playlist = get(f"{STREAMING_SERVER}/hlsv2/verify/{video}", timeout=PLAYLIST_TIMEOUT)
    playlist_ok = playlist["error"] is None and b"#EXTM3U" in playlist["body"]
    segments = playlist["body"].decode("utf-8", "replace").count(".m4s")
    steps.append({
        "step": "playlist vidéo",
        "ok": playlist_ok and segments > 0,
        "seconds": playlist["seconds"],
        "detail": playlist["error"] or f"{segments} segments",
    })
    if not playlist_ok or segments == 0:
        return {"id": imdb_id, "title": label, "steps": steps, "ok": False}

    init_line = next(
        (line for line in playlist["body"].decode("utf-8", "replace").splitlines() if "init.mp4" in line),
        "",
    )
    init_uri = init_line.split('URI="', 1)[1].split('"', 1)[0] if 'URI="' in init_line else ""
    if init_uri:
        init = get(f"{STREAMING_SERVER}/hlsv2/verify/{init_uri}", timeout=SEGMENT_TIMEOUT, limit=200_000)
        init_ok = init["error"] is None and init["body"][4:8] == b"ftyp"
        steps.append({"step": "init.mp4", "ok": init_ok, "seconds": init["seconds"], "detail": init["error"] or f"{len(init['body'])} o"})
        if not init_ok:
            return {"id": imdb_id, "title": label, "steps": steps, "ok": False}

    first_segment = next(
        (line for line in playlist["body"].decode("utf-8", "replace").splitlines() if ".m4s" in line),
        "",
    )
    segment = get(f"{STREAMING_SERVER}/hlsv2/verify/{first_segment}", timeout=SEGMENT_TIMEOUT, limit=500_000)
    segment_ok = segment["error"] is None and len(segment["body"]) > 1024
    steps.append({"step": "segment", "ok": segment_ok, "seconds": segment["seconds"], "detail": segment["error"] or f"{len(segment['body'])} o"})
    return {"id": imdb_id, "title": label, "info_hash": torrent["infoHash"], "steps": steps, "ok": segment_ok}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--imdb", nargs="*", default=[title_id for title_id, _ in FILMS])
    parser.add_argument("--json", default="")
    args = parser.parse_args()

    names = dict(FILMS)
    print(f"{'film':<14}{'étape':<15}{'ok':<5}{'durée':>8}  détail")
    results = []
    for imdb_id in args.imdb:
        result = verify(imdb_id, names.get(imdb_id, imdb_id))
        results.append(result)
        for step in result.get("steps", []):
            print(f"{result['title'][:13]:<14}{step['step']:<15}{'oui' if step['ok'] else 'NON':<5}{step['seconds']:>8.2f}  {step['detail']}")
        if "steps" not in result:
            print(f"{result['title'][:13]:<14}{result['step']:<15}{'NON':<5}{0:>8.2f}  {result['detail']}")
        print()

    passed = sum(1 for result in results if result["ok"])
    print(f"{passed}/{len(results)} films lus de bout en bout par le lecteur (HLS)")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2)
        print(f"détail : {args.json}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
