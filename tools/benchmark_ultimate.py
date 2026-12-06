"""Deterministic before/after benchmark for the unified search.

It uses no network and no real engine.  The same fake engines are loaded twice:
once from the preserved pre-phase backup, once from the current tree.

    ./.venv/Scripts/python.exe tools/benchmark_ultimate.py --package-root . --json logs/benchmark-after.json
    ./.venv/Scripts/python.exe tools/benchmark_ultimate.py --package-root backups/dowflow-ultimate-performance-20261130-215723 --json logs/benchmark-before.json

The measured latency is the complete /stream data path.  The new ``first_result``
column is the internal first-engine latency; the response still waits for the
short grace period so a slow engine cannot hold the player for the full timeout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_implementation(package_root: Path):
    sys.path.insert(0, str(package_root.resolve()))
    from dowflow_extension.core.unified import UnifiedSearch
    from dowflow_extension.delivery.config import PreferencesConfig
    from dowflow_extension.engines.registry import EngineRegistry

    try:
        from dowflow_extension.core.performance import AdaptivePerformance
    except ImportError:  # pre-phase backups still expose performance settings
        AdaptivePerformance = None
    return UnifiedSearch, PreferencesConfig, EngineRegistry, AdaptivePerformance


class FakeEngine:
    def __init__(self, engine_id: str, delay: float, streams: int):
        self.engine_id = engine_id
        self.label = engine_id
        self.enabled = True
        self.priority = 50
        self.timeout = 5.0
        self.delay = delay
        self.streams = streams

    def supports(self, media_type: str) -> bool:
        return True

    async def fetch_streams(self, media_type: str, item_id: str):
        await asyncio.sleep(self.delay)
        return [
            {
                "name": f"{self.engine_id} {2160 if index == 0 else 1080}p",
                "url": f"https://cdn.example/{self.engine_id}/{item_id}/{index}.mp4",
                "behaviorHints": {
                    "dowflowEngine": self.engine_id,
                    "filename": f"{item_id}.{2160 if index == 0 else 1080}p.mkv",
                },
            }
            for index in range(self.streams)
        ]


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def run(package_root: Path, runs: int, json_path: Path | None) -> dict:
    (
        UnifiedSearch,
        PreferencesConfig,
        EngineRegistry,
        AdaptivePerformance,
    ) = load_implementation(package_root)
    # The pre-phase backup accepts performance fields; the current tree uses
    # the automatic controller.  Both runs receive the same fixed 200 ms grace
    # and no retries so the latency comparison stays reproducible.
    fields = PreferencesConfig.__dataclass_fields__
    values: dict = {"max_results": 60, "overall_timeout": 5.0}
    if "adaptive_timeouts" in fields:
        values["adaptive_timeouts"] = True
    if "engine_retries" in fields:
        values["engine_retries"] = 0
    if "max_concurrent_searches" in fields:
        values["max_concurrent_searches"] = 3
    if "first_result_grace" in fields:
        values["first_result_grace"] = 0.2
    preferences = PreferencesConfig(**values)
    performance = None
    if AdaptivePerformance is not None:
        performance = AdaptivePerformance(
            max_concurrent_searches=3,
            engine_retries=0,
            first_result_grace=0.2,
        )

    async def scenario() -> dict:
        registry = EngineRegistry(
            {
                "fast": FakeEngine("fast", 0.03, 2),
                "medium": FakeEngine("medium", 0.08, 1),
                "slow": FakeEngine("slow", 0.80, 1),
            }
        )
        unified = (
            UnifiedSearch(registry, preferences, performance=performance)
            if performance is not None
            else UnifiedSearch(registry, preferences)
        )
        totals: list[float] = []
        firsts: list[float] = []
        counts: list[int] = []
        for index in range(runs):
            started = time.perf_counter()
            result = await unified.search("movie", f"tt-bench-{index}")
            totals.append((time.perf_counter() - started) * 1000)
            counts.append(len(result["streams"]))
            first = result.get("meta", {}).get("first_result_ms")
            if first is not None:
                firsts.append(float(first))
        return {
            "runs": runs,
            "total_p50_ms": round(percentile(totals, 0.5), 1),
            "total_p95_ms": round(percentile(totals, 0.95), 1),
            "first_p50_ms": round(percentile(firsts, 0.5), 1) if firsts else None,
            "returned_p50": percentile(counts, 0.5),
            "returned_min": min(counts),
            "returned_max": max(counts),
        }

    result = asyncio.run(scenario())
    output = {"package_root": str(package_root), **result}
    if json_path is not None:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-root", type=Path, default=ROOT)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()
    run(args.package_root, max(1, args.runs), args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
