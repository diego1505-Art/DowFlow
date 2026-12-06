"""The launcher's per-launch desktop session token."""
from __future__ import annotations

import os

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher


def test_central_server_environment_carries_a_per_launch_token(monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_DESKTOP_TOKEN", raising=False)

    first = launcher._server_environment(8765, True)
    second = launcher._server_environment(8765, True)

    assert first["DOWFLOW_LOCAL_SERVER"] == "1"
    assert first["DOWFLOW_LOCAL_SERVER_PORT"] == "8765"
    assert first["DOWFLOW_PARENT_PID"] == str(os.getpid())
    assert len(first["DOWFLOW_DESKTOP_TOKEN"]) >= 32
    # One token per launch: a token known to a previous run is useless now.
    assert first["DOWFLOW_DESKTOP_TOKEN"] != second["DOWFLOW_DESKTOP_TOKEN"]
    # It is handed to the child only; the launcher process does not carry it.
    assert "DOWFLOW_DESKTOP_TOKEN" not in os.environ


def test_legacy_server_environment_keeps_its_historical_behaviour(monkeypatch) -> None:
    monkeypatch.delenv("DOWFLOW_DESKTOP_TOKEN", raising=False)

    environment = launcher._server_environment(5001, False)

    assert "DOWFLOW_LOCAL_SERVER" not in environment
    assert "DOWFLOW_DESKTOP_TOKEN" not in environment
    assert environment["DOWFLOW_PORT"] == "5001"
