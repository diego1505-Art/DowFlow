"""Engine registry for independent Stremio services."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from ..delivery.config import EngineConfig, EnginesConfig
from .adapters import ENGINE_CLASSES
from .local_sources import LocalSourceEngine
from .stremio import StremioEngine


class EngineRegistry:
    def __init__(self, engines: dict[str, StremioEngine]):
        self.engines = engines

    def get(self, engine_id: str) -> StremioEngine | None:
        return self.engines.get(engine_id)

    async def status_all(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        async def one(engine_id: str, engine: StremioEngine) -> dict[str, Any]:
            try:
                return await engine.health(force=force)
            except Exception as exc:  # health should not break the addon
                return {
                    "id": engine_id,
                    "label": engine.label,
                    "enabled": engine.enabled,
                    "configured": bool(engine.base_url),
                    "online": False,
                    "status": None,
                    "priority": engine.priority,
                    "timeout": engine.timeout,
                    "max_results": engine.max_results,
                    "message": str(exc),
                    "error_kind": "unexpected",
                    "manifest": None,
                    "capabilities": {
                        "resources": [],
                        "types": [],
                        "id_prefixes": [],
                        "catalogs": [],
                    },
                }

        items = list(self.engines.items())
        states = await asyncio.gather(
            *(one(engine_id, engine) for engine_id, engine in items)
        )
        return {
            engine_id: state
            for (engine_id, _engine), state in zip(items, states)
        }

    async def aclose(self) -> None:
        await asyncio.gather(
            *(engine.aclose() for engine in self.engines.values()),
            return_exceptions=True,
        )

    @property
    def enabled(self) -> list[StremioEngine]:
        return [engine for engine in self.engines.values() if engine.enabled]

    def priorities(self) -> dict[str, int]:
        return {engine_id: engine.priority for engine_id, engine in self.engines.items()}

    def __iter__(self):
        return iter(self.engines.values())

    def __len__(self) -> int:
        return len(self.engines)


def build_registry(
    config: EnginesConfig,
    *,
    comet_fallback_url: str = "",
    comet_fallback_timeout: float = 25.0,
    sources_db_path: str = "",
) -> EngineRegistry:
    engines: dict[str, StremioEngine] = {}
    for engine_id, engine_class in ENGINE_CLASSES.items():
        engine_config: EngineConfig = getattr(config, engine_id)
        if engine_id == "comet":
            url = engine_config.url or comet_fallback_url
            timeout = engine_config.timeout or comet_fallback_timeout
            if url != engine_config.url or timeout != engine_config.timeout:
                engine_config = EngineConfig(
                    enabled=engine_config.enabled,
                    url=url,
                    priority=engine_config.priority,
                    timeout=timeout,
                    max_results=engine_config.max_results,
                )
        engines[engine_id] = engine_class(engine_config)
    # The MediaFusion worker is not a Stremio HTTP addon: it keeps the same
    # UnifiedSearch contract but owns a local Rust process instead of a URL.
    local_config = config.local_sources
    if sources_db_path and not local_config.dmm_hashlist_db:
        local_config = replace(local_config, dmm_hashlist_db=sources_db_path)
    engines["local_sources"] = LocalSourceEngine(local_config)
    return EngineRegistry(engines)
