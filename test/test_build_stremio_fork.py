"""The fork build must find pnpm even when PATHEXT hides its .cmd shim."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
import pytest

import film_tooling

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_stremio_fork.py"


def _script():
    spec = importlib.util.spec_from_file_location("build_stremio_fork", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _only_node(monkeypatch, node: str | None) -> None:
    monkeypatch.setattr(
        film_tooling.shutil, "which", lambda name: node if name == "node" else None
    )


def test_the_npm_shim_is_found_without_cmd_in_pathext(monkeypatch, tmp_path) -> None:
    module = _script()
    appdata = tmp_path / "Roaming"
    shim = appdata / "npm" / "pnpm.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    _only_node(monkeypatch, None)

    command = module.package_manager()

    assert str(shim) in command
    if os.name == "nt":
        assert command[:2] == ["cmd", "/c"]


def test_corepack_beside_node_is_the_fallback(monkeypatch, tmp_path) -> None:
    module = _script()
    node = tmp_path / "nodejs" / "node.exe"
    node.parent.mkdir(parents=True)
    node.write_text("", encoding="utf-8")
    beside_node = node.parent / "corepack.cmd"
    beside_node.write_text("", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path / "no-appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-local"))
    _only_node(monkeypatch, str(node))

    command = module.package_manager()

    assert command[-1] == "pnpm"
    assert str(beside_node) in command


@pytest.mark.skipif(os.name != "nt", reason="PATHEXT only exists on Windows")
def test_a_pathext_without_cmd_gets_the_usual_extensions(monkeypatch) -> None:
    monkeypatch.setenv("PATHEXT", ".EXE;C:\\Tools\\WindowsSecurity.exe")

    environment = film_tooling.child_environment()

    assert ".CMD" in environment["PATHEXT"]
    assert ".BAT" in environment["PATHEXT"]


def test_the_pinned_commit_is_fetched_shallow(monkeypatch, tmp_path) -> None:
    module = _script()
    monkeypatch.setattr(module, "FORK_DIR", tmp_path / "films" / "stremio-web")
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    commands: list[list[str]] = []

    def fake_run(command, cwd, capture=False):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module, "run", fake_run)

    module.clone_pinned({"repository": "https://example/stremio-web.git", "commit": "abc1234"})

    joined = [" ".join(command) for command in commands]
    assert any("fetch --depth 1 origin abc1234" in command for command in joined), joined
    assert not any(
        command.startswith("git clone") or " clone " in command for command in joined
    ), joined


def test_an_incomplete_checkout_is_removed_instead_of_blocking(monkeypatch, tmp_path) -> None:
    # A first launch stopped after `git init` used to block every later launch
    # with "move it away first".
    module = _script()
    fork = tmp_path / "films" / "stremio-web"
    (fork / ".git").mkdir(parents=True)
    monkeypatch.setattr(module, "FORK_DIR", fork)
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    def fake_run(command, cwd, capture=False):
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module, "run", fake_run)

    module.clone_pinned({"repository": "https://example/stremio-web.git", "commit": "abc1234"})

    assert not (fork / ".git").exists(), "the incomplete checkout was removed"


def test_a_refused_shallow_fetch_falls_back_to_a_clone(monkeypatch, tmp_path) -> None:
    module = _script()
    monkeypatch.setattr(module, "FORK_DIR", tmp_path / "films" / "stremio-web")
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    commands: list[list[str]] = []

    def fake_run(command, cwd, capture=False):
        commands.append(command)
        refused = "fetch" in command and "--depth" in command
        return subprocess.CompletedProcess(command, 1 if refused else 0, stdout="", stderr="")

    monkeypatch.setattr(module, "run", fake_run)

    module.clone_pinned({"repository": "https://example/stremio-web.git", "commit": "abc1234"})

    assert any("clone" in command and "--no-checkout" in command for command in commands), commands


def test_a_failed_build_points_at_its_log(monkeypatch, tmp_path) -> None:
    # The first warning only showed webpack progress lines, so the full build
    # output now lives in logs/stremio-fork-build.log.
    module = _script()
    monkeypatch.setattr(module, "FORK_DIR", tmp_path / "films" / "stremio-web")
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "package_manager", lambda: ["pnpm"])
    monkeypatch.setattr(
        module,
        "run",
        lambda command, cwd, log=None: subprocess.CompletedProcess(command, 1),
    )

    with pytest.raises(SystemExit, match="stremio-fork-build.log"):
        module.build()

    log = tmp_path / "logs" / "stremio-fork-build.log"
    assert log.is_file()


def test_a_failed_build_shows_the_error_from_the_log(monkeypatch, tmp_path) -> None:
    module = _script()
    monkeypatch.setattr(module, "FORK_DIR", tmp_path / "films" / "stremio-web")
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "package_manager", lambda: ["pnpm"])

    def fake_run(command, cwd, log=None):
        log.write("ERROR Failed to switch pnpm to v11.8.0\nspawnSync pnpm ENOENT\n")
        log.flush()
        return subprocess.CompletedProcess(command, 4294963238)

    monkeypatch.setattr(module, "run", fake_run)

    with pytest.raises(SystemExit) as raised:
        module.build()

    assert "Failed to switch pnpm" in str(raised.value)


def test_a_machine_without_pnpm_says_so(monkeypatch, tmp_path) -> None:
    module = _script()
    monkeypatch.setenv("APPDATA", str(tmp_path / "no-appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-local"))
    _only_node(monkeypatch, None)

    with pytest.raises(SystemExit, match="pnpm is required"):
        module.package_manager()


def test_a_checkout_with_an_old_patch_is_reset_and_reapplied(monkeypatch, tmp_path) -> None:
    module = _script()
    fork = tmp_path / "films" / "stremio-web"
    patch = tmp_path / "patch.diff"
    monkeypatch.setattr(module, "FORK_DIR", fork)
    monkeypatch.setattr(module, "patch_path", lambda data: patch)
    commands: list[list[str]] = []

    def fake_run(command, cwd, capture=False):
        commands.append(command)
        if command[:3] == ["git", "apply", "--reverse"]:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="conflict")
        if command[:3] == ["git", "apply", "--check"]:
            reset_done = any(c[:2] == ["git", "reset"] for c in commands)
            return subprocess.CompletedProcess(
                command,
                0 if reset_done else 1,
                stdout="",
                stderr="" if reset_done else "conflict",
            )
        if command[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(command, 0, stdout="abc1234\n", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module, "run", fake_run)

    module.apply_patch({"commit": "abc1234", "patch_sha256": "sha"})

    joined = [" ".join(command) for command in commands]
    assert "git reset --hard abc1234" in joined, joined
    assert "git clean -fd" in joined, joined
    assert joined.index("git reset --hard abc1234") < joined.index(f"git apply {patch}"), joined
    assert joined[-1] == f"git apply {patch}", joined


def test_check_refuses_an_old_patch_without_touching_the_checkout(
    monkeypatch, tmp_path
) -> None:
    module = _script()
    fork = tmp_path / "films" / "stremio-web"
    patch = tmp_path / "patch.diff"
    monkeypatch.setattr(module, "FORK_DIR", fork)
    monkeypatch.setattr(module, "patch_path", lambda data: patch)
    commands: list[list[str]] = []

    def fake_run(command, cwd, capture=False):
        commands.append(command)
        if command[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(command, 0, stdout="abc1234\n", stderr="")
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="conflict")

    monkeypatch.setattr(module, "run", fake_run)

    with pytest.raises(SystemExit, match="older patch"):
        module.apply_patch({"commit": "abc1234", "patch_sha256": "sha"}, repair=False)

    joined = [" ".join(command) for command in commands]
    assert not any(command.startswith("git reset") for command in joined), joined
    assert not any(command.startswith("git clean") for command in joined), joined
    assert f"git apply {patch}" not in joined, joined


def test_the_build_stamp_records_the_patch_checksum(monkeypatch, tmp_path) -> None:
    module = _script()
    fork = tmp_path / "films" / "stremio-web"
    (fork / "build").mkdir(parents=True)
    monkeypatch.setattr(module, "FORK_DIR", fork)

    stamp = module.write_build_stamp({"patch_sha256": "abc123"})

    assert stamp.name == ".dowflow-patch-sha256"
    assert stamp.read_text(encoding="utf-8").strip() == "abc123"
