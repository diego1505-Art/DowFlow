"""The Android server must stop when the Termux session that launched it closes."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import parent_watchdog

ROOT = Path(__file__).resolve().parent.parent


def test_parent_ids_reads_the_configured_parent_and_skips_self(monkeypatch):
    monkeypatch.setenv("DOWFLOW_PARENT_PID", str(os.getpid()))
    assert os.getpid() not in parent_watchdog.parent_ids()

    monkeypatch.setenv("DOWFLOW_PARENT_PID", "424242")
    assert 424242 in parent_watchdog.parent_ids()


def test_wait_for_parent_exit_reports_a_dead_process():
    dead = 2**31 - 1
    assert parent_watchdog.wait_for_parent_exit([dead], 0.01) == dead


def test_wait_for_parent_exit_reports_a_process_that_dies():
    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    result: list[int | None] = []
    try:
        thread = threading.Thread(
            target=lambda: result.append(
                parent_watchdog.wait_for_parent_exit([dummy.pid], 0.05)
            ),
            daemon=True,
        )
        thread.start()
        time.sleep(0.1)
        dummy.kill()
        dummy.wait(timeout=5)
        thread.join(timeout=5)
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=5)
    assert result == [dummy.pid]


def test_posix_has_no_job_object():
    assert parent_watchdog.contain_process_tree() is False
    assert parent_watchdog.breakaway_flags() == 0


def test_force_kill_process_tree_kills_the_process():
    dummy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    try:
        assert parent_watchdog.force_kill_process_tree(dummy.pid) is True
        dummy.wait(timeout=5)
        assert dummy.poll() == -signal.SIGKILL
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=5)


def test_run_cleanup_with_fallback_returns_true_when_cleanup_finishes(monkeypatch):
    ran: list[str] = []
    monkeypatch.setattr(
        parent_watchdog,
        "force_kill_process_tree",
        lambda *args, **kwargs: ran.append("forced") or True,
    )
    finished = parent_watchdog.run_cleanup_with_fallback(lambda: ran.append("clean"), 1.0)
    assert finished is True
    assert ran == ["clean"]


def test_run_cleanup_with_fallback_force_kills_a_blocked_cleanup(monkeypatch):
    events: list[tuple[str, int | None]] = []
    release = threading.Event()
    monkeypatch.setattr(
        parent_watchdog,
        "force_kill_process_tree",
        lambda pid=None, timeout=5.0: events.append(("force", pid)),
    )

    finished = parent_watchdog.run_cleanup_with_fallback(
        lambda: release.wait(30), timeout=0.1, pid=1234
    )
    release.set()

    assert finished is False
    assert events == [("force", 1234)]


def test_install_console_shutdown_runs_cleanup_on_sigterm(tmp_path):
    marker = tmp_path / "cleaned.txt"
    script = (
        "import os, signal, time\n"
        "import parent_watchdog\n"
        f"marker = {str(marker)!r}\n"
        "parent_watchdog.install_console_shutdown(\n"
        "    lambda: open(marker, 'w', encoding='utf-8').write('ok')\n"
        ")\n"
        "os.kill(os.getpid(), signal.SIGTERM)\n"
        "time.sleep(5)\n"
    )
    process = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        timeout=15,
        check=False,
    )
    assert process.returncode == 0
    assert marker.read_text(encoding="utf-8") == "ok"
