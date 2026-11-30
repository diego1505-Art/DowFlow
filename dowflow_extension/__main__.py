"""Run DowFlow Extension on loopback."""

from __future__ import annotations

import uvicorn

from .settings import load_settings


def main() -> None:
    settings = load_settings()
    uvicorn.run(
        "dowflow_extension.app:app",
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
