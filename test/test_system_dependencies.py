"""Missing external tools are listed, offered and explained."""

from __future__ import annotations

from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import system_dependencies


def _dependency(key: str) -> system_dependencies.Dependency:
    return next(item for item in system_dependencies.DEPENDENCIES if item.key == key)


def test_streaming_server_is_part_of_the_tool_check() -> None:
    server = _dependency("streaming-server")
    assert server.winget_id == "Stremio.StremioService"
    assert "--id Stremio.StremioService" in server.manual


def test_all_tools_present_skips_the_prompt(monkeypatch) -> None:
    monkeypatch.setattr(system_dependencies, "missing_dependencies", lambda: [])
    lines: list[str] = []
    confirm = mock.Mock(return_value=False)

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert missing == []
    confirm.assert_not_called()
    assert "[OK] Required tools are installed." in lines


def test_declining_prints_the_manual_commands(monkeypatch) -> None:
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: True)
    monkeypatch.setattr(
        system_dependencies,
        "missing_dependencies",
        lambda: [_dependency("git"), _dependency("ffmpeg")],
    )
    lines: list[str] = []
    prompts: list[str] = []

    def confirm(prompt: str) -> bool:
        prompts.append(prompt)
        return False

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert missing == ["git", "ffmpeg"]
    assert prompts == ["Install the missing tools now? [y/N] "]
    text = "\n".join(lines)
    assert "Missing tools:" in text
    assert "winget install --id Git.Git" in text
    assert "winget install --id Gyan.FFmpeg" in text
    assert "https://git-scm.com/download/win" in text
    assert "https://ffmpeg.org/download.html" in text


def test_accepting_installs_each_missing_tool(monkeypatch) -> None:
    state = {"git": False, "ffmpeg": False}
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: True)
    monkeypatch.setattr(
        system_dependencies,
        "missing_dependencies",
        lambda: [
            dependency
            for dependency in (_dependency("git"), _dependency("ffmpeg"))
            if not state[dependency.key]
        ],
    )
    monkeypatch.setattr(system_dependencies, "refresh_path", lambda: None)
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        state["git"] = True
        state["ffmpeg"] = True
        return mock.Mock(returncode=0)

    monkeypatch.setattr(system_dependencies.subprocess, "run", fake_run)
    lines: list[str] = []

    missing = system_dependencies.ensure_system_dependencies(
        lines.append, lambda prompt: True
    )

    assert missing == []
    assert commands == [
        [
            "winget",
            "install",
            "--id",
            "Git.Git",
            "--exact",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        [
            "winget",
            "install",
            "--id",
            "Gyan.FFmpeg",
            "--exact",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
    ]
    assert any("Installed and ready: Git, FFmpeg." in line for line in lines)


def test_a_failed_install_keeps_the_manual_command(monkeypatch) -> None:
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: True)
    monkeypatch.setattr(
        system_dependencies, "missing_dependencies", lambda: [_dependency("uv")]
    )
    monkeypatch.setattr(system_dependencies, "refresh_path", lambda: None)
    monkeypatch.setattr(
        system_dependencies.subprocess,
        "run",
        lambda command, **kwargs: mock.Mock(returncode=1),
    )
    lines: list[str] = []

    missing = system_dependencies.ensure_system_dependencies(
        lines.append, lambda prompt: True
    )

    assert missing == ["uv"]
    text = "\n".join(lines)
    assert "WinGet could not install uv (code 1)." in text
    assert "winget install --id astral-sh.uv" in text


def test_without_winget_the_manual_commands_are_printed(monkeypatch) -> None:
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: False)
    monkeypatch.setattr(
        system_dependencies, "missing_dependencies", lambda: [_dependency("node")]
    )
    lines: list[str] = []
    confirm = mock.Mock(return_value=True)

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert missing == ["node"]
    confirm.assert_not_called()
    text = "\n".join(lines)
    assert "WinGet is not available" in text
    assert "winget install --id OpenJS.NodeJS.LTS" in text
