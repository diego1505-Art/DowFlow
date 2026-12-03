#!/usr/bin/env python3
"""Measure the release worker without opening a network listener.

Run from this directory after `cargo build --release`:
    python bench.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent
BINARY = ROOT / "target" / "release" / ("mediafusion-worker.exe" if sys.platform == "win32" else "mediafusion-worker")


def read_response(process: subprocess.Popen[str]) -> dict:
    assert process.stdout is not None
    line = process.stdout.readline()
    if not line:
        raise RuntimeError("worker closed stdout before a response")
    return json.loads(line)


def send(process: subprocess.Popen[str], request: dict) -> dict:
    assert process.stdin is not None
    process.stdin.write(json.dumps(request) + "\n")
    process.stdin.flush()
    return read_response(process)


def rss(process: psutil.Process) -> int:
    return process.memory_info().rss


def main() -> int:
    if not BINARY.is_file():
        raise SystemExit(f"missing release binary: {BINARY}")
    started = time.perf_counter()
    child = subprocess.Popen(
        [str(BINARY)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    ps = psutil.Process(child.pid)
    try:
        ping = send(child, {"id": "startup", "op": "ping"})
        startup_ms = (time.perf_counter() - started) * 1000
        if not ping.get("ok"):
            raise RuntimeError(f"ping failed: {ping}")
        idle = rss(ps)
        connections = ps.net_connections(kind="inet")
        fixture_results = {}
        for source, filename in (
            ("torrentio", "torrentio.json"),
            ("zilean", "zilean.json"),
            ("torznab", "torznab.xml"),
        ):
            payload = (ROOT / "fixtures" / filename).read_text(encoding="utf-8")
            response = send(
                child,
                {
                    "id": source,
                    "op": "fixture",
                    "source": source,
                    "payload": payload,
                    "media_type": "movie",
                },
            )
            fixture_results[source] = {
                "ok": response.get("ok"),
                "streams": len(response.get("streams") or []),
                "elapsed_ms": response.get("elapsed_ms"),
                "rss_bytes": rss(ps),
            }
        after_fixtures = rss(ps)

        # Live request to a non-routable TEST-NET address: no listener, bounded
        # by the worker's own timeout. Sample RSS while it is in flight.
        holder: list[dict] = []

        def read_live() -> None:
            holder.append(read_response(child))

        request = {
            "id": "live-timeout",
            "op": "search",
            "source": "torrentio",
            "base_url": "http://192.0.2.1",
            "imdb_id": "tt15239678",
            "title": "Dune: Part Two",
            "timeout_ms": 350,
        }
        assert child.stdin is not None
        child.stdin.write(json.dumps(request) + "\n")
        child.stdin.flush()
        thread = threading.Thread(target=read_live, daemon=True)
        thread.start()
        samples = []
        while thread.is_alive():
            samples.append(rss(ps))
            time.sleep(0.02)
        thread.join(timeout=2)
        if not holder:
            raise RuntimeError("live request produced no response")
        live_result = {
            "ok": holder[0].get("ok"),
            "error": (holder[0].get("error") or {}).get("code"),
            "elapsed_ms": holder[0].get("elapsed_ms"),
        }
        peak = max([idle, after_fixtures, *samples])

        post_connections = ps.net_connections(kind="inet")
        shutdown = send(child, {"id": "stop", "op": "shutdown"})
        child.wait(timeout=10)
        report = {
            "binary": str(BINARY),
            "binary_bytes": BINARY.stat().st_size,
            "startup_ms": round(startup_ms, 2),
            "rss_idle_bytes": idle,
            "rss_after_fixtures_bytes": after_fixtures,
            "rss_peak_during_live_request_bytes": peak,
            "listeners": [str(c.laddr) for c in connections if c.status == "LISTEN"],
            "connections_seen": len(connections),
            "listeners_after_live_request": [
                str(c.laddr) for c in post_connections if c.status == "LISTEN"
            ],
            "fixtures": fixture_results,
            "live_timeout": live_result,
            "shutdown_ok": bool(shutdown.get("ok")),
            "exit_code": child.returncode,
        }
        print(json.dumps(report, indent=2))
        return 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
