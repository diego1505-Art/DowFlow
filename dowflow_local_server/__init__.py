"""DowFlow Local Server: the single loopback entry point."""

from __future__ import annotations

__all__ = ["create_local_server", "run"]


def create_local_server(*args, **kwargs):
    from .app import create_local_server as _create

    return _create(*args, **kwargs)


def run(*args, **kwargs):
    from .__main__ import run as _run

    return _run(*args, **kwargs)
