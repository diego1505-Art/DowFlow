"""The Python server must stop when the app that launched it closes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
import pytest

import parent_watchdog


def test_parent_ids_reads_the_configured_parent_and_skips_self(monkeypatch):
    monkeypatch.setenv("DOWFLOW_PARENT_PID", str(os.getpid()))
    assert os.getpid() not in parent_watchdog.parent_ids()

    monkeypatch.setenv("DOWFLOW_PARENT_PID", "424242")
    assert 424242 in parent_watchdog.parent_ids()


def test_wait_for_parent_exit_reports_a_dead_process():
    dead = 2**31 - 1
    assert parent_watchdog.wait_for_parent_exit([dead], 0.01) == dead


@pytest.mark.skipif(os.name == "nt", reason="Windows job objects")
def test_job_object_containment_is_windows_only(monkeypatch):
    monkeypatch.setattr(parent_watchdog, "_JOB_HANDLE", None)
    assert parent_watchdog.contain_process_tree() is False
    assert parent_watchdog.breakaway_flags() == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows job object")
def test_job_object_kills_children_and_grandchildren_when_owner_is_killed():
    """A hard-killed server must take its engines with it, even detached ones."""
    child_code = (
        "import subprocess, sys, time; "
        "grandchild = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(60)'], "
        "creationflags=0x08000000); "
        "print(grandchild.pid, flush=True); "
        "time.sleep(60)"
    )
    owner_code = (
        "import subprocess, sys, time\n"
        "import parent_watchdog\n"
        "assert parent_watchdog.contain_process_tree()\n"
        f"child_code = {child_code!r}\n"
        "child = subprocess.Popen([sys.executable, '-c', child_code], "
        "stdout=subprocess.PIPE, text=True)\n"
        "grandchild = child.stdout.readline().strip()\n"
        "print(child.pid, grandchild, flush=True)\n"
        "time.sleep(60)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", owner_code],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdout=subprocess.PIPE,
        text=True,
    )
    pids: list[int] = []
    try:
        assert process.stdout is not None
        fields = process.stdout.readline().split()
        assert len(fields) == 2, fields
        pids = [int(item) for item in fields]
        assert all(_pid_exists(pid) for pid in pids)
        process.kill()
        process.wait(timeout=10)
        deadline = time.time() + 10
        while time.time() < deadline and any(_pid_exists(pid) for pid in pids):
            time.sleep(0.1)
        assert not any(_pid_exists(pid) for pid in pids)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        for pid in pids:
            if _pid_exists(pid):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )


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
    monkeypatch.setattr(
        film_service, "stop_services", lambda timeout=None: events.append("film")
    )

    server_main._watch_parent(Registry())

    deadline = time.time() + 3
    while "exit" not in events and time.time() < deadline:
        time.sleep(0.01)

    assert events[:3] == ["film", "registry", "engines"]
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
    monkeypatch.setattr(
        film_service, "stop_services", lambda timeout=None: events.append("film")
    )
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

    assert events[:3] == ["film", "registry", "engines"]
    assert events[-1] == "exit"


def test_run_cleanup_with_fallback_force_kills_a_blocked_cleanup(monkeypatch):
    events: list[tuple[str, int | None]] = []
    release = threading.Event()
    monkeypatch.setattr(
        parent_watchdog,
        "force_kill_process_tree",
        lambda pid=None, timeout=5.0: events.append(("force", pid)),
    )

    finished = parent_watchdog.run_cleanup_with_fallback(
        lambda: release.wait(30), timeout=0.1
    )
    release.set()

    assert finished is False
    assert events and events[0][0] == "force"


def test_local_server_watchdog_force_kills_when_cleanup_blocks(monkeypatch):
    import film_service
    from dowflow_local_server import __main__ as server_main

    events: list[object] = []
    release = threading.Event()

    class Registry:
        class Manager:
            def stop(self) -> None:
                events.append("engines")

        manager = Manager()

        async def shutdown(self) -> None:
            events.append("registry")
            release.wait(30)

    monkeypatch.setattr(server_main, "parent_ids", lambda: [4242])
    monkeypatch.setattr(
        server_main, "wait_for_parent_exit", lambda parents, poll: 4242
    )
    monkeypatch.setattr(server_main, "_CLEANUP_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(
        parent_watchdog,
        "force_kill_process_tree",
        lambda pid=None, timeout=5.0: events.append(("force", pid)),
    )
    monkeypatch.setattr(server_main.os, "_exit", lambda code: events.append("exit"))
    monkeypatch.setattr(
        film_service, "stop_services", lambda timeout=None: events.append("film")
    )

    server_main._watch_parent(Registry())

    deadline = time.time() + 3
    while "exit" not in events and time.time() < deadline:
        time.sleep(0.01)

    assert "film" in events
    assert ("force", os.getpid()) in events
    assert "exit" in events
    release.set()


@pytest.mark.skipif(os.name != "nt", reason="Windows taskkill")
def test_blocked_registry_cleanup_still_stops_a_stale_film_service(
    monkeypatch, tmp_path
):
    import film_service
    from dowflow_local_server import __main__ as server_main

    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    release = threading.Event()
    events: list[object] = []
    state = tmp_path / "film-services.json"
    try:
        identity = film_service._process_identity(dummy.pid)
        assert identity is not None
        entry = {
            "name": "dummy",
            "pid": dummy.pid,
            "image": identity["image"],
            "cmdline": list(identity["cmdline"]),
            "create_time": identity["create_time"],
            "cwd": identity["cwd"],
        }
        state.write_text(json.dumps([entry]), encoding="utf-8")
        monkeypatch.setattr(film_service, "_STATE_FILE", state)
        monkeypatch.setattr(film_service, "_PROCESSES", {})
        monkeypatch.setattr(server_main, "parent_ids", lambda: [4242])
        monkeypatch.setattr(
            server_main, "wait_for_parent_exit", lambda parents, poll: 4242
        )
        monkeypatch.setattr(server_main, "_CLEANUP_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(
            parent_watchdog,
            "force_kill_process_tree",
            lambda pid=None, timeout=5.0: events.append(("force", pid)),
        )
        monkeypatch.setattr(server_main.os, "_exit", lambda code: events.append("exit"))

        class Registry:
            class Manager:
                def stop(self) -> None:
                    events.append("engines")

            manager = Manager()

            async def shutdown(self) -> None:
                events.append("registry")
                release.wait(30)

        server_main._watch_parent(Registry())
        deadline = time.time() + 5
        # The registry shutdown runs on the cleanup thread after the stale
        # film service stops; the timeout can fire first on a slow runner, so
        # wait for both events before checking them.
        while ("exit" not in events or "registry" not in events) and time.time() < deadline:
            time.sleep(0.01)
        dummy.wait(timeout=5)
        assert dummy.poll() is not None
        assert ("force", os.getpid()) in events
        assert "registry" in events
        assert "exit" in events
        assert json.loads(state.read_text(encoding="utf-8")) == []
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=5)
        release.set()


def _pid_exists(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    result = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="oem",
        errors="replace",
        timeout=5,
        check=False,
    )
    return str(pid) in (result.stdout or "")


@pytest.mark.skipif(os.name != "nt", reason="Windows process tree")
def test_a_blocked_cleanup_kills_the_child_process():
    script = (
        "import subprocess, sys, time\n"
        "import parent_watchdog\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "parent_watchdog.run_cleanup_with_fallback(lambda: time.sleep(60), timeout=0.2)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdout=subprocess.PIPE,
        text=True,
    )
    child_pid = 0
    try:
        assert process.stdout is not None
        child_pid = int(process.stdout.readline().strip())
        process.wait(timeout=10)
        deadline = time.time() + 5
        while time.time() < deadline and _pid_exists(child_pid):
            time.sleep(0.1)
        assert not _pid_exists(child_pid)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if child_pid and _pid_exists(child_pid):
            subprocess.run(
                ["taskkill", "/PID", str(child_pid), "/T", "/F"],
                capture_output=True,
                timeout=5,
                check=False,
            )
