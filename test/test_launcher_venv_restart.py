"""Tests for the first-launch restart inside the project interpreter."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher


def _fake_python(root: Path) -> Path:
    python = root / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_bytes(b"")
    return python


def test_guard_variable_skips_the_restart(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DOWFLOW_LAUNCHER_VENV", "1")
    run = mock.Mock()
    monkeypatch.setattr(launcher.subprocess, "run", run)

    assert launcher._restart_inside_venv(tmp_path) is None
    run.assert_not_called()


def test_an_already_running_venv_interpreter_does_not_restart(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv("DOWFLOW_LAUNCHER_VENV", raising=False)
    python = _fake_python(tmp_path)
    monkeypatch.setattr(launcher, "_venv_python", lambda root: python)
    monkeypatch.setattr(launcher.sys, "executable", str(python))
    run = mock.Mock()
    monkeypatch.setattr(launcher.subprocess, "run", run)

    assert launcher._restart_inside_venv(tmp_path) is None
    run.assert_not_called()


def test_a_missing_venv_is_created_then_the_launcher_restarts(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv("DOWFLOW_LAUNCHER_VENV", raising=False)
    python = _fake_python(tmp_path)
    answers = iter([None, python])
    monkeypatch.setattr(launcher, "_venv_python", lambda root: next(answers))
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return mock.Mock(returncode=0)

    monkeypatch.setattr(launcher.subprocess, "run", fake_run)

    assert launcher._restart_inside_venv(tmp_path) == 0

    assert calls[0][0] == [launcher.sys.executable, "-m", "venv", str(tmp_path / ".venv")]
    child, options = calls[1]
    assert child[0] == str(python)
    assert child[1] == str(Path(launcher.__file__).resolve())
    assert options["cwd"] == str(tmp_path)
    assert options["env"]["DOWFLOW_LAUNCHER_VENV"] == "1"


def test_the_child_exit_code_is_returned(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("DOWFLOW_LAUNCHER_VENV", raising=False)
    python = _fake_python(tmp_path)
    monkeypatch.setattr(launcher, "_venv_python", lambda root: python)
    monkeypatch.setattr(
        launcher.subprocess, "run", lambda *args, **kwargs: mock.Mock(returncode=7)
    )

    assert launcher._restart_inside_venv(tmp_path) == 7


def test_the_restart_never_uses_os_execve(monkeypatch, tmp_path) -> None:
    # os.execve with an environment crashed Windows Python 3.14 (0xC0000005)
    # and left the first launch dead right after the venv was created.
    monkeypatch.delenv("DOWFLOW_LAUNCHER_VENV", raising=False)
    python = _fake_python(tmp_path)
    monkeypatch.setattr(launcher, "_venv_python", lambda root: python)
    monkeypatch.setattr(
        launcher.subprocess, "run", lambda *args, **kwargs: mock.Mock(returncode=0)
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("os.execve must not restart the launcher")

    monkeypatch.setattr(launcher.os, "execve", forbidden)

    assert launcher._restart_inside_venv(tmp_path) == 0


def test_a_failed_venv_creation_is_reported(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("DOWFLOW_LAUNCHER_VENV", raising=False)
    monkeypatch.setattr(launcher, "_venv_python", lambda root: None)
    monkeypatch.setattr(
        launcher.subprocess, "run", lambda *args, **kwargs: mock.Mock(returncode=1)
    )

    assert launcher._restart_inside_venv(tmp_path) == 1
