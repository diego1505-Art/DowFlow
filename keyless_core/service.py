"""Aggregation: fan out to the local bricks, dedupe, cache, cap.

The core never raises for an unreachable brick.  Each provider runs in its own
thread with its own timeout and its failure is reported in ``meta.errors``, so
one dead indexer cannot empty the list.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .cache import TTLCache
from .config import Settings
from .providers import Provider, SearchQuery, build_providers
from .streams import normalize_streams

POOLS = ("wa", "loo", "all")


def _as_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def split_item_id(item_id: str) -> tuple[str, int | None, int | None]:
    """Split a Stremio series id (``tt0903747:1:2``) into its three parts.

    Stremio sends the season and the episode inside the id, so a resolver or an
    indexer must never receive ``tt0903747:1:2`` as an IMDb id: that answers
    404 and silently empties the list.
    """
    parts = str(item_id or "").split(":")
    base = parts[0].strip()
    season = _as_int(parts[1]) if len(parts) > 1 else None
    episode = _as_int(parts[2]) if len(parts) > 2 else None
    return base, season, episode


class KeylessCore:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        providers: list[Provider] | None = None,
        resolver: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.settings = (settings or Settings.from_env()).validated()
        self.providers = list(providers) if providers is not None else build_providers(self.settings)
        # Optional and injectable: the tests never touch the network.
        self.resolver = resolver
        self.cache = TTLCache(self.settings.cache_ttl, clock=clock)

    # ── providers ───────────────────────────────────────────────────────────

    def providers_for(self, pool: str) -> list[Provider]:
        wanted = pool if pool in POOLS else "all"
        return [
            provider
            for provider in self.providers
            if provider.enabled and (wanted == "all" or wanted in provider.pools)
        ]

    # ── search ──────────────────────────────────────────────────────────────

    def search(
        self,
        media_type: str,
        item_id: str,
        *,
        pool: str = "all",
        limit: int | None = None,
        title: str = "",
        year: str = "",
        season: Any = None,
        episode: Any = None,
    ) -> dict[str, Any]:
        resolved_pool = pool if pool in POOLS else "all"
        # The caller may ask for fewer streams, never for more than the global
        # ceiling (120 by default): that cap is what keeps the addon fast.
        requested = int(limit or self.settings.limit)
        resolved_limit = max(1, min(requested, self.settings.limit))
        base_id, id_season, id_episode = split_item_id(item_id)
        resolved_season = _as_int(season) if _as_int(season) is not None else id_season
        resolved_episode = _as_int(episode) if _as_int(episode) is not None else id_episode
        if not title and self.resolver is not None and base_id.lower().startswith("tt"):
            # A title search needs words: resolve the IMDb id once, then cache.
            try:
                title, resolved_year = self.resolver.resolve(media_type, base_id)
            except Exception:  # metadata is a bonus, never a failure
                title, resolved_year = "", ""
            if not year:
                year = resolved_year
        query = SearchQuery(
            media_type=media_type,
            item_id=base_id,
            title=title or "",
            year=str(year or ""),
            season=resolved_season,
            episode=resolved_episode,
        )
        cache_key = "|".join(
            (
                resolved_pool,
                media_type,
                item_id,
                str(query.season),
                str(query.episode),
                query.search_text,
                str(resolved_limit),
            )
        )
        cached = self.cache.get(cache_key)
        if cached is not None:
            result = dict(cached)
            result["meta"] = {**result.get("meta", {}), "cache_hit": True, "elapsed_ms": 0}
            return result

        started = time.perf_counter()
        providers = self.providers_for(resolved_pool)
        raw: list[dict] = []
        errors: list[dict[str, Any]] = []
        answered = 0

        if providers:
            with ThreadPoolExecutor(max_workers=min(8, len(providers))) as pool_executor:
                futures = {
                    pool_executor.submit(provider.search, query): provider
                    for provider in providers
                }
                for future, provider in futures.items():
                    try:
                        found = future.result(timeout=self.settings.timeout + 2.0)
                    except Exception as exc:  # one broken brick never stops the rest
                        provider.last_error = str(exc)
                        errors.append(
                            {
                                "provider": provider.name,
                                "label": provider.label,
                                "message": str(exc) or exc.__class__.__name__,
                            }
                        )
                        continue
                    answered += 1
                    if isinstance(found, list):
                        raw.extend(found)

        streams = normalize_streams(raw, limit=resolved_limit)
        streams.sort(key=_sort_key)
        streams = streams[:resolved_limit]

        result = {
            "streams": streams,
            "meta": {
                "pool": resolved_pool,
                "media_type": media_type,
                "item_id": item_id,
                "title": query.search_text,
                "counts": {
                    "raw": len(raw),
                    "returned": len(streams),
                    "providers_attempted": len(providers),
                    "providers_answered": answered,
                },
                "errors": errors,
                "limit": resolved_limit,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "cache_hit": False,
            },
        }
        if streams:
            self.cache.set(cache_key, result)
        return result

    def warm_up(self, *, media_type: str = "movie", item_id: str = "tt0133093") -> None:
        """Open the outbound TLS sessions before the first user search.

        The first HTTPS call of a process pays the full handshake (~2 s here);
        the following ones resume the session (~60 ms).  Doing it in a daemon
        thread keeps the startup instant and removes the cold-start spike the
        configuration page would otherwise show.
        """

        def run() -> None:
            query = SearchQuery(media_type=media_type, item_id=item_id, title="The Matrix", year="1999")
            for provider in self.providers_for("all"):
                try:
                    provider.search(query)
                except Exception:  # a warm-up never blocks or fails startup
                    continue
            if self.resolver is not None:
                try:
                    self.resolver.resolve(media_type, item_id)
                except Exception:
                    pass

        threading.Thread(target=run, name="keyless-warmup", daemon=True).start()

    # ── diagnostics ─────────────────────────────────────────────────────────

    def health(self) -> dict[str, Any]:
        providers = [provider.status() for provider in self.providers]
        return {
            "ok": True,
            "service": "DowFlow keyless core",
            "version": 1,
            "bind": f"{self.settings.host}:{self.settings.port}",
            "settings": self.settings.public_dict(),
            "providers": providers,
            "enabled_providers": [item["id"] for item in providers if item["enabled"]],
            "cache": self.cache.status(),
            "pools": list(POOLS),
        }


def _sort_key(stream: dict) -> tuple:
    """Best first: seeders, then size, then name."""
    title = str(stream.get("title") or "")
    seeders = 0
    marker = " seeders"
    if marker in title:
        try:
            seeders = int(title.split(marker)[0].split("·")[-1].strip())
        except (IndexError, ValueError):
            seeders = 0
    hints = stream.get("behaviorHints") or {}
    size = hints.get("videoSize") or 0
    try:
        size = int(size)
    except (TypeError, ValueError):
        size = 0
    return (-seeders, -size, str(hints.get("filename") or ""))
