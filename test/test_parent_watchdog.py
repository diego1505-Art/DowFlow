"""The Python server must stop when the app that launched it closes."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import parent_watchdog


def test_parent_ids_reads_the_configured_parent_and_skips_self(monkeypatch):
    monkeypatch.setenv("DOWFLOW_PARENT_PID", str(os.getpid()))
    assert os.getpid() not in parent_watchdog.parent_ids()

    monkeypatch.setenv("DOWFLOW_PARENT_PID", "424242")
    assert 424242 in parent_watchdog.parent_ids()


def test_wait_for_parent_exit_reports_a_dead_process():
    dead = 2**31 - 1
    assert parent_watchdog.wait_for_parent_exit([dead], 0.01) == dead


def test_local_server_watchdog_stops_services_without_psutil(monkeypatch):
    import film_service
    from dowflow_local_server import __main__ as server_main

    events: list[str] = []

    class Registry:
        class Manager:
            def stop(self) -> None:
                events.append("engines")

        manager = Manager()

        async def shutdown(self) -> None:
            events.append("registry")

    monkeypatch.setattr(server_main, "parent_ids", lambda: [4242])
    monkeypatch.setattr(
        server_main, "wait_for_parent_exit", lambda parents, poll: 4242
    )
    monkeypatch.setattr(server_main.os, "_exit", lambda code: events.append("exit"))
    monkeypatch.setattr(film_service, "stop_services", lambda: events.append("film"))

    server_main._watch_parent(Registry())

    deadline = time.time() + 3
    while "exit" not in events and time.time() < deadline:
        time.sleep(0.01)

    assert events[:3] == ["registry", "engines", "film"]
    assert events[-1] == "exit"


def test_watch_parent_stops_services_when_the_launcher_exits(monkeypatch):
    import film_service
    from dowflow_local_server import __main__ as server_main

    events: list[str] = []

    class Registry:
        class Manager:
            def stop(self) -> None:
                events.append("engines")

        manager = Manager()

        async def shutdown(self) -> None:
            events.append("registry")

    dummy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"]
    )
    monkeypatch.setenv("DOWFLOW_PARENT_PID", str(dummy.pid))
    monkeypatch.setattr(server_main.os, "_exit", lambda code: events.append("exit"))
    monkeypatch.setattr(film_service, "stop_services", lambda: events.append("film"))
    try:
        server_main._watch_parent(Registry())
        dummy.kill()
        dummy.wait(timeout=5)
        deadline = time.time() + 5
        while "exit" not in events and time.time() < deadline:
            time.sleep(0.01)
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait()

    assert events[:3] == ["registry", "engines", "film"]
    assert events[-1] == "exit"
