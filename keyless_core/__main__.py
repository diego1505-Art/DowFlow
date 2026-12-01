"""Run the keyless core: ``python -m keyless_core``."""

from __future__ import annotations

import argparse

from .config import Settings
from .http import make_server
from .meta import CinemetaResolver
from .service import KeylessCore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="DowFlow keyless core — agrégateur local de flux keyless (Stremio)."
    )
    parser.add_argument("--host", default=None, help="127.0.0.1 uniquement")
    parser.add_argument("--port", type=int, default=None, help="port local (défaut 7010)")
    arguments = parser.parse_args(argv)

    settings = Settings.from_env()
    if arguments.host or arguments.port:
        settings = Settings(
            host=arguments.host or settings.host,
            port=arguments.port or settings.port,
            timeout=settings.timeout,
            limit=settings.limit,
            cache_ttl=settings.cache_ttl,
            prowlarr_url=settings.prowlarr_url,
            prowlarr_api_key=settings.prowlarr_api_key,
            torrents_api_url=settings.torrents_api_url,
            bitmagnet_url=settings.bitmagnet_url,
            apibay_url=settings.apibay_url,
        ).validated()

    core = KeylessCore(settings, resolver=CinemetaResolver(timeout=min(settings.timeout, 6.0)))
    core.warm_up()
    server = make_server(core, settings)
    enabled = [provider.name for provider in core.providers if provider.enabled]
    print(
        f"[keyless] http://{settings.host}:{settings.port} "
        f"— briques actives: {', '.join(enabled) or 'aucune'}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
