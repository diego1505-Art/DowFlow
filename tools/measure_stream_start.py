"""Measure how long a stream takes to start through the local Streaming Server.

The addon tests prove that a stream exists; this tool measures the part the
user actually waits for: the time until the first media byte, and the speed the
torrent is downloaded at once it flows. The cache of each torrent is deleted
first so every run starts cold, and the same torrents are reused between runs
so a before/after comparison is meaningful.

The ordering options mirror the UI, so the tool measures the stream the details
page would put first:

    --order raw         the addon's own order (before any sorting)
    --order sources     every resolution mixed, sorted by peer count (old UI)
    --order resolution  resolution groups kept, sorted by peer count inside (new UI)

Usage (DowFlow must be running):

    python tools/measure_stream_start.py                          # new ordering
    python tools/measure_stream_start.py --order sources          # old ordering
    python tools/measure_stream_start.py --stream HASH:IDX --stream HASH:IDX
    python tools/measure_stream_start.py --keep-cache             # no cache deletion

The peak download speed is read from /stats.json while the sample downloads.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

STREAMING_SERVER = "http://127.0.0.1:11470"
LIST_TIMEOUT = 30.0
PLAY_TIMEOUT = 45.0
SAMPLE_BYTES = 8 * 1024 * 1024
USER_AGENT = "DowFlow-stream-measure"

SOURCES_PATTERN = re.compile(r"\U0001F464\s*(\d+)")
RESOLUTION_PATTERN = re.compile(r"\b(8k|4k|2k)\b|\b(\d{3,4})[pi]\b", re.IGNORECASE)
NAMED_RESOLUTIONS = {"8k": "4320", "4k": "2160", "2k": "1440"}

FILMS = [
    ("tt0111161", "Shawshank"),
    ("tt0068646", "Godfather"),
    ("tt0110912", "Pulp Fiction"),
]


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _cache_dir(info_hash: str) -> Path | None:
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        return None
    return Path(appdata) / "stremio" / "stremio-server" / "stremio-cache" / info_hash


def _drop_cache(info_hash: str) -> None:
    directory = _cache_dir(info_hash)
    if directory is not None and directory.exists():
        shutil.rmtree(directory, ignore_errors=True)


def _torrentio_streams(imdb_id: str) -> list[dict]:
    request = urllib.request.Request(
        f"https://torrentio.strem.fun/stream/movie/{imdb_id}.json",
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with _opener().open(request, timeout=LIST_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return []
    return [stream for stream in payload.get("streams", []) if isinstance(stream, dict)]


def _stream_text(stream: dict) -> str:
    return f"{stream.get('name', '')} {stream.get('title', '')}"


def _sources(stream: dict) -> int | None:
    match = SOURCES_PATTERN.search(_stream_text(stream))
    return None if match is None else int(match[1])


def _resolution(stream: dict) -> str | None:
    match = RESOLUTION_PATTERN.search(_stream_text(stream))
    if match is None:
        return None
    if match.group(1):
        return NAMED_RESOLUTIONS[match.group(1).lower()]
    return match.group(2)


def _sources_key(stream: dict) -> tuple[int, int]:
    count = _sources(stream)
    # No peer count (direct link, debrid) stays on top, like the UI does.
    return (0, 0) if count is None else (1, -count)


def _order_sources(streams: list[dict]) -> list[dict]:
    """Old UI: one list sorted by peer count, all resolutions mixed."""
    return [stream for _, stream in sorted(enumerate(streams), key=lambda e: (_sources_key(e[1]), e[0]))]


def _order_resolution(streams: list[dict]) -> list[dict]:
    """New UI: the addon's resolution groups, sorted by peer count inside each."""
    buckets: dict[str, list[dict]] = {}
    order: list[str] = []
    for index, stream in enumerate(streams):
        resolution = _resolution(stream)
        key = resolution if resolution is not None else f"?{index}"
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(stream)
    ordered: list[dict] = []
    for key in order:
        ordered.extend(_order_sources(buckets[key]))
    return ordered


def _apply_order(streams: list[dict], order: str) -> list[dict]:
    if order == "sources":
        return _order_sources(streams)
    if order == "resolution":
        return _order_resolution(streams)
    return streams


def _label(stream: dict) -> str:
    resolution = _resolution(stream) or "?"
    count = _sources(stream)
    return f"{resolution}p/{'?' if count is None else count}src"


def resolve_streams(
    count: int,
    films: list[tuple[str, str]] | None = None,
    order: str = "resolution",
) -> list[tuple[str, str, int, str]]:
    """The stream the UI puts first for each film, under the requested ordering."""
    chosen: list[tuple[str, str, int, str]] = []
    for imdb_id, title in (films or FILMS[:count]):
        torrents = [stream for stream in _torrentio_streams(imdb_id) if stream.get("infoHash")]
        if not torrents:
            continue
        ordered = _apply_order(torrents, order)
        first = ordered[0]
        chosen.append((title, first["infoHash"], int(first.get("fileIdx") or 0), _label(first)))
    return chosen


def _peak_speed(info_hash: str, stop: threading.Event) -> dict:
    """Sample /stats.json until ``stop`` is set and keep the highest speed."""
    peak = {"speed": 0, "peers": 0}
    while not stop.is_set():
        try:
            with _opener().open(f"{STREAMING_SERVER}/stats.json", timeout=3) as response:
                engine = json.loads(response.read().decode("utf-8")).get(info_hash) or {}
            peak["speed"] = max(peak["speed"], int(engine.get("downloadSpeed") or 0))
            peak["peers"] = max(peak["peers"], int(engine.get("peers") or 0))
        except (urllib.error.URLError, OSError, ValueError):
            pass
        stop.wait(1.0)
    return peak


def measure(info_hash: str, file_idx: int) -> dict:
    url = f"{STREAMING_SERVER}/{info_hash}/{file_idx}"
    stop = threading.Event()
    measured: dict = {}

    def sample_speed() -> None:
        measured.update(_peak_speed(info_hash, stop))

    poller = threading.Thread(target=sample_speed, daemon=True)
    poller.start()
    request = urllib.request.Request(url, headers={"Range": f"bytes=0-{SAMPLE_BYTES - 1}"})
    started = time.monotonic()
    try:
        with _opener().open(request, timeout=PLAY_TIMEOUT) as response:
            first = response.read(64)
            first_byte = time.monotonic() - started
            received = len(first)
            while received < SAMPLE_BYTES:
                chunk = response.read(min(262144, SAMPLE_BYTES - received))
                if not chunk:
                    break
                received += len(chunk)
        total = time.monotonic() - started
        result = {
            "first_byte": round(first_byte, 2),
            "bytes": received,
            "seconds": round(total, 2),
            "error": None,
        }
    except (urllib.error.URLError, OSError, ValueError) as error:
        result = {"first_byte": None, "bytes": 0, "seconds": round(time.monotonic() - started, 2), "error": str(error)}
    finally:
        stop.set()
        poller.join(timeout=3)
    result["peak_speed"] = measured.get("speed", 0)
    result["peers"] = measured.get("peers", 0)
    return result


def _show_order(imdb_id: str, count: int) -> None:
    torrents = [stream for stream in _torrentio_streams(imdb_id) if stream.get("infoHash")]
    if not torrents:
        print(f"{imdb_id}: aucun flux")
        return
    print(f"{imdb_id}: {len(torrents)} flux, 5 premiers")
    for label, ordered in (
        ("sources  ", _order_sources(torrents)),
        ("résolution", _order_resolution(torrents)),
    ):
        picks = ", ".join(_label(stream) for stream in ordered[:count])
        print(f"  {label}: {picks}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", action="append", default=[], help="HASH:FILEIDX, repeatable")
    parser.add_argument("--keep-cache", action="store_true", help="do not delete the torrent cache")
    parser.add_argument("--films", type=int, default=len(FILMS), help="number of films to resolve (default 3)")
    parser.add_argument("--imdb", action="append", default=[], help="IMDB id to resolve instead of the default films")
    parser.add_argument(
        "--order",
        choices=("raw", "sources", "resolution"),
        default="resolution",
        help="ordering the UI applies before the first stream is picked",
    )
    parser.add_argument("--show-order", type=int, default=0, metavar="N", help="print the first N streams of both orderings and exit")
    args = parser.parse_args()

    imdb_ids = args.imdb or [imdb_id for imdb_id, _ in FILMS[: args.films]]

    if args.show_order:
        for imdb_id in imdb_ids:
            _show_order(imdb_id, args.show_order)
        return 0

    if args.stream:
        streams = []
        for index, value in enumerate(args.stream, start=1):
            info_hash, _, file_idx = value.partition(":")
            streams.append((f"stream {index}", info_hash, int(file_idx or 0), "manuel"))
    else:
        films = [(imdb_id, imdb_id) for imdb_id in args.imdb] if args.imdb else None
        streams = resolve_streams(args.films, films, args.order)

    print(f"ordre : {args.order}")
    print(f"{'cible':<13}{'flux':>12}{'pairs':>6}{'1er octet':>11}{'Mo':>6}{'duree':>8}{'pointe':>10}  statut")
    started = time.monotonic()
    for label, info_hash, file_idx, pick in streams:
        if not args.keep_cache:
            _drop_cache(info_hash)
        result = measure(info_hash, file_idx)
        megabytes = round(result["bytes"] / (1024 * 1024), 1)
        speed = round(result["peak_speed"] / (1024 * 1024), 1)
        status = f"ERREUR {result['error']}" if result["error"] else "ok"
        print(
            f"{label:<13}{pick:>12}{result['peers']:>6}{str(result['first_byte']):>11}"
            f"{megabytes:>6}{result['seconds']:>8}{speed:>9}M  {status}"
        )
    print(f"\ntotal {round(time.monotonic() - started, 1)} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
