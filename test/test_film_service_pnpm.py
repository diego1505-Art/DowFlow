"""A working pnpm must be found even when PATHEXT hides its .cmd shim."""

from __future__ import annotations

import os
import subprocess

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
import pytest

import film_service
import film_tooling


def test_the_npm_shim_is_found_without_cmd_in_pathext(monkeypatch, tmp_path) -> None:
    appdata = tmp_path / "Roaming"
    shim = appdata / "npm" / "pnpm.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(
        film_tooling.shutil,
        "which",
        lambda name: "node.exe" if name == "node" else None,
    )

    command = film_service._pnpm_command()

    assert command is not None
    assert str(shim) in command
    if os.name == "nt":
        assert command[:2] == ["cmd", "/c"]


def test_the_standalone_install_is_found(monkeypatch, tmp_path) -> None:
    local = tmp_path / "Local"
    binary = local / "pnpm" / "pnpm.exe"
    binary.parent.mkdir(parents=True)
    binary.write_text("", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(film_tooling.shutil, "which", lambda name: None)

    command = film_service._pnpm_command()

    assert command == [str(binary)]


def test_corepack_beside_node_is_the_fallback(monkeypatch, tmp_path) -> None:
    node = tmp_path / "nodejs" / "node.exe"
    node.parent.mkdir(parents=True)
    node.write_text("", encoding="utf-8")
    beside_node = node.parent / "corepack.cmd"
    beside_node.write_text("", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path / "no-appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-local"))
    monkeypatch.setattr(
        film_tooling.shutil,
        "which",
        lambda name: str(node) if name == "node" else None,
    )

    command = film_service._pnpm_command()

    assert command is not None
    assert command[-1] == "pnpm"
    assert str(beside_node) in command


def test_a_machine_without_pnpm_returns_none(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "no-appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-local"))
    monkeypatch.setattr(film_tooling.shutil, "which", lambda name: None)

    assert film_service._pnpm_command() is None


def test_a_setup_step_receives_the_repaired_environment(monkeypatch, tmp_path) -> None:
    seen: dict = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(film_service.subprocess, "run", fake_run)

    assert film_service._run_step(["git", "clone"], tmp_path) == (True, "")
    assert seen["env"]["PATHEXT"] == film_tooling.child_environment()["PATHEXT"]


@pytest.mark.skipif(os.name != "nt", reason="PATHEXT only exists on Windows")
def test_a_pathext_without_cmd_gets_the_usual_extensions(monkeypatch) -> None:
    # pnpm runs npm scripts through cmd.exe, which finds webpack.cmd only when
    # .CMD is in PATHEXT; a user-level PATHEXT without it broke the build.
    monkeypatch.setenv("PATHEXT", ".EXE;C:\\Tools\\WindowsSecurity.exe")

    environment = film_service._child_environment()

    assert ".CMD" in environment["PATHEXT"]
    assert ".BAT" in environment["PATHEXT"]
    assert "WindowsSecurity.exe" in environment["PATHEXT"]


def test_a_complete_pathext_is_kept(monkeypatch) -> None:
    standard = ".COM;.EXE;.BAT;.CMD;.VBS"
    monkeypatch.setenv("PATHEXT", standard)

    assert film_service._child_environment()["PATHEXT"] == standard


def test_a_failed_step_shows_the_error_not_the_progress(monkeypatch, tmp_path) -> None:
    # The first warning only said `webpack.Progress 100%`, which hides why the
    # build stopped.
    captured = (
        "<s> [webpack.Progress] 99% sealing\n"
        "<s> [webpack.Progress] 100%\n"
        "ERROR in ./src/app.js\n"
        "Module not found: Can't resolve './missing'\n"
    )

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, stdout=captured, stderr="")

    monkeypatch.setattr(film_service.subprocess, "run", fake_run)

    ok, detail = film_service._run_step(["cmd", "/c", "pnpm", "run", "build"], tmp_path)

    assert ok is False
    assert "Module not found" in detail
    assert "webpack.Progress" not in detail



