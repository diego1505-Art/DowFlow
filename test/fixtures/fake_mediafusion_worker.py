"""Deterministic stand-in for the MediaFusion Rust worker in unit tests.

It speaks the same JSON-lines protocol but never touches the network.
"""

import json
import sys
import time

FLUSH = True


def emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main() -> int:
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            emit(
                {
                    "id": None,
                    "ok": False,
                    "elapsed_ms": 0,
                    "error": {"code": "invalid_json", "message": "bad"},
                }
            )
            continue
        request_id = request.get("id")
        operation = request.get("op")
        source = request.get("source")
        if operation == "shutdown":
            emit({"id": request_id, "ok": True, "elapsed_ms": 0})
            break
        if operation == "ping":
            emit({"id": request_id, "ok": True, "elapsed_ms": 0})
            continue
        if operation == "metadata":
            emit(
                {
                    "id": request_id,
                    "ok": True,
                    "source": "torrent_metadata",
                    "elapsed_ms": 1,
                    "metadata": {
                        "info_hash": request.get("info_hash", "a" * 40),
                        "name": "fake.mkv",
                        "total_size": 123,
                        "files": [
                            {"index": 0, "path": "fake.mkv", "size": 123, "is_video": True}
                        ],
                        "selected": {"index": 0, "path": "fake.mkv", "reason": "largest_video"},
                    },
                }
            )
            continue
        if source == "crash":
            return 3
        if source == "slow":
            time.sleep(3)
        if source == "noise":
            print("worker debug line")
            sys.stdout.flush()
        if source == "mismatch":
            emit({"id": "wrong", "ok": True, "elapsed_ms": 0, "streams": []})
            continue
        if source == "worker_error":
            emit(
                {
                    "id": request_id,
                    "ok": False,
                    "elapsed_ms": 0,
                    "error": {"code": "refused", "message": "source refusée"},
                    "outcome": {
                        "kind": "http_error",
                        "http_status": 500,
                        "message": "HTTP 500",
                    },
                }
            )
            continue
        if source == "stderr":
            sys.stderr.write("apikey=SECRET123 token=abc\n")
            sys.stderr.flush()
        if source == "huge":
            # A real Torrentio answer is one JSON line well above asyncio's
            # default 64 KiB reader limit.
            emit(
                {
                    "id": request_id,
                    "ok": True,
                    "source": source,
                    "elapsed_ms": 1,
                    "streams": [
                        {
                            "info_hash": "b" * 40,
                            "name": "x" * 200_000,
                            "source": source,
                            "seeders": 1,
                            "size": 1,
                            "files": [],
                        }
                    ],
                }
            )
            continue
        stream = {
            "info_hash": "a" * 40,
            "name": f"{source}.mkv",
            "source": source,
            "seeders": 10,
            "size": 123456789,
            "resolution": "1080p",
            "quality": "WEB-DL",
            "codec": "h264",
            "languages": ["en"],
            "hdr": [],
            "seasons": [],
            "episodes": [],
            "is_cached": True,
            "files": [{"file_index": 0, "season_number": 1, "episode_number": 1}],
        }
        emit(
            {
                "id": request_id,
                "ok": True,
                "source": source,
                "elapsed_ms": 1,
                "streams": [stream],
            }
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
