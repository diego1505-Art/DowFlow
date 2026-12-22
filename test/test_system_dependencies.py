"""Missing external tools are listed, asked one by one and installed."""

from __future__ import annotations

import hashlib
import json
import zipfile
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import system_dependencies


def _dependency(key: str) -> system_dependencies.Dependency:
    return next(item for item in system_dependencies.DEPENDENCIES if item.key == key)


def test_streaming_server_is_an_automatic_requirement() -> None:
    keys = [item.key for item in system_dependencies.DEPENDENCIES]
    assert keys == ["git", "node", "pnpm", "uv", "ffmpeg", "stremio_service"]
    streaming = _dependency("stremio_service")
    assert streaming.automatic is True
    assert streaming.label == "Stremio Streaming Server"
    assert all(
        not item.automatic
        for item in system_dependencies.DEPENDENCIES
        if item.key != "stremio_service"
    )


def test_automatic_dependencies_install_without_a_question(monkeypatch) -> None:
    state = {"git": False, "stremio_service": False}
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: True)
    monkeypatch.setattr(
        system_dependencies,
        "missing_dependencies",
        lambda: [
            dependency
            for dependency in system_dependencies.DEPENDENCIES
            if dependency.key in state and not state[dependency.key]
        ],
    )
    monkeypatch.setattr(system_dependencies, "refresh_path", lambda: None)
    installed: list[str] = []

    def fake_download(dependency, log):
        installed.append(dependency.key)
        state[dependency.key] = True

    monkeypatch.setattr(system_dependencies, "_install_from_download", fake_download)
    prompts: list[str] = []
    lines: list[str] = []

    def confirm(prompt: str) -> bool:
        prompts.append(prompt)
        return False

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert installed == ["stremio_service"]
    assert prompts == ["Install Git now? [O/n] "]
    assert missing == ["git"]
    assert any("Installed and ready: Stremio Streaming Server." in line for line in lines)


def test_all_tools_present_skips_the_prompt(monkeypatch) -> None:
    monkeypatch.setattr(system_dependencies, "missing_dependencies", lambda: [])
    lines: list[str] = []
    confirm = mock.Mock(return_value=False)

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert missing == []
    confirm.assert_not_called()
    assert "[OK] Required tools are installed." in lines


def test_each_missing_tool_gets_its_own_question(monkeypatch) -> None:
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
        return mock.Mock(returncode=0)

    monkeypatch.setattr(system_dependencies.subprocess, "run", fake_run)
    answers = iter([True, False])
    prompts: list[str] = []

    def confirm(prompt: str) -> bool:
        prompts.append(prompt)
        return next(answers)

    lines: list[str] = []

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert prompts == [
        "Install Git now? [O/n] ",
        "Install FFmpeg now? [O/n] ",
    ]
    assert len(commands) == 1
    assert commands[0][1:4] == ["install", "--id", "Git.Git"]
    assert missing == ["ffmpeg"]
    text = "\n".join(lines)
    assert "Installed and ready: Git." in text
    assert "FFmpeg skipped." in text
    assert "winget install --id Gyan.FFmpeg" in text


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
    assert prompts == [
        "Install Git now? [O/n] ",
        "Install FFmpeg now? [O/n] ",
    ]
    text = "\n".join(lines)
    assert "Missing tools:" in text
    assert "winget install --id Git.Git" in text
    assert "winget install --id Gyan.FFmpeg" in text
    assert "https://git-scm.com/download/win" in text
    assert "https://ffmpeg.org/download.html" in text


def test_accepting_installs_each_missing_tool(monkeypatch) -> None:
    state = {"git": False, "ffmpeg": False}
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: True)
    monkeypatch.setattr(system_dependencies, "_find_command", lambda name: None)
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
    prompts: list[str] = []

    def confirm(prompt: str) -> bool:
        prompts.append(prompt)
        return True

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert missing == []
    assert prompts == [
        "Install Git now? [O/n] ",
        "Install FFmpeg now? [O/n] ",
    ]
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


def test_without_winget_accepting_uses_the_official_downloads(monkeypatch) -> None:
    state = {"git": False, "node": False}
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: False)
    monkeypatch.setattr(
        system_dependencies,
        "missing_dependencies",
        lambda: [
            dependency
            for dependency in (_dependency("git"), _dependency("node"))
            if not state[dependency.key]
        ],
    )
    monkeypatch.setattr(system_dependencies, "refresh_path", lambda: None)
    downloaded: list[str] = []

    def fake_download(dependency, log):
        downloaded.append(dependency.key)
        state[dependency.key] = True

    monkeypatch.setattr(system_dependencies, "_install_from_download", fake_download)
    prompts: list[str] = []
    lines: list[str] = []

    def confirm(prompt: str) -> bool:
        prompts.append(prompt)
        return True

    missing = system_dependencies.ensure_system_dependencies(lines.append, confirm)

    assert missing == []
    assert prompts == [
        "Install Git now? [O/n] ",
        "Install Node.js 22+ now? [O/n] ",
    ]
    assert downloaded == ["git", "node"]
    text = "\n".join(lines)
    assert "WinGet is not available: DowFlow will use the official downloads." in text
    assert "Installed and ready: Git, Node.js 22+." in text


def test_a_failed_download_keeps_the_manual_command(monkeypatch) -> None:
    monkeypatch.setattr(system_dependencies, "_winget_available", lambda: False)
    monkeypatch.setattr(
        system_dependencies, "missing_dependencies", lambda: [_dependency("git")]
    )
    monkeypatch.setattr(system_dependencies, "refresh_path", lambda: None)

    def fake_download(dependency, log):
        raise RuntimeError("network down")

    monkeypatch.setattr(system_dependencies, "_install_from_download", fake_download)
    lines: list[str] = []

    missing = system_dependencies.ensure_system_dependencies(
        lines.append, lambda prompt: True
    )

    assert missing == ["git"]
    text = "\n".join(lines)
    assert "Git could not be installed: network down" in text
    assert "winget install --id Git.Git" in text


def _write_zip(path, files: dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_install_archive_checks_the_hash_and_extracts_the_folder(tmp_path, monkeypatch) -> None:
    archive = tmp_path / "node.zip"
    checksum = _write_zip(
        archive,
        {
            "node-v24.0.0-win-x64/node.exe": b"node",
            "node-v24.0.0-win-x64/npm.cmd": b"npm",
        },
    )
    monkeypatch.setattr(
        system_dependencies,
        "_download",
        lambda url, destination, label="": destination.write_bytes(archive.read_bytes()),
    )
    destination = tmp_path / "tools" / "node"

    system_dependencies._install_archive(
        "https://example.test/node.zip", checksum, destination, "node.exe"
    )

    assert (destination / "node.exe").read_bytes() == b"node"
    assert (destination / "npm.cmd").read_bytes() == b"npm"


def test_install_archive_rejects_a_bad_hash(tmp_path, monkeypatch) -> None:
    archive = tmp_path / "uv.zip"
    _write_zip(archive, {"uv.exe": b"uv"})
    monkeypatch.setattr(
        system_dependencies,
        "_download",
        lambda url, destination, label="": destination.write_bytes(archive.read_bytes()),
    )
    destination = tmp_path / "tools" / "uv"

    with mock.patch("builtins.print"):
        try:
            system_dependencies._install_archive(
                "https://example.test/uv.zip", "0" * 64, destination, "uv.exe"
            )
        except RuntimeError as error:
            assert "checksum mismatch" in str(error)
        else:
            raise AssertionError("a bad checksum must be rejected")
    assert not destination.exists()


def test_extract_zip_rejects_unsafe_paths(tmp_path) -> None:
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("../outside.txt", b"no")
    destination = tmp_path / "extracted"

    try:
        system_dependencies._extract_zip(archive, destination)
    except ValueError as error:
        assert "Unsafe path" in str(error)
    else:
        raise AssertionError("a path outside the folder must be rejected")
    assert not (tmp_path / "outside.txt").exists()


def test_git_archive_picks_the_official_mingit_zip(monkeypatch) -> None:
    payload = {
        "assets": [
            {
                "name": "Git-2.56.1.2-64-bit.exe",
                "browser_download_url": "https://example.test/git.exe",
            },
            {
                "name": "MinGit-2.56.1.2-busybox-64-bit.zip",
                "browser_download_url": "https://example.test/busybox.zip",
            },
            {
                "name": "MinGit-2.56.1.2-64-bit.zip",
                "browser_download_url": "https://example.test/mingit.zip",
                "digest": "sha256:" + "a" * 64,
            },
        ],
        "body": "",
    }
    monkeypatch.setattr(
        system_dependencies, "_read_url", lambda url: json.dumps(payload).encode()
    )

    url, checksum = system_dependencies._git_archive()

    assert url == "https://example.test/mingit.zip"
    assert checksum == "a" * 64


def test_node_archive_picks_a_supported_lts(monkeypatch) -> None:
    index = [
        {"version": "v25.1.0", "lts": False},
        {"version": "v20.10.0", "lts": "Iron"},
        {"version": "v24.5.0", "lts": "Krypton"},
    ]
    checksums = (
        "b" * 64 + "  node-v24.5.0-win-x64.zip\n"
        + "c" * 64 + "  node-v24.5.0-win-x64.7z\n"
    )

    def fake_read(url: str) -> bytes:
        if url == system_dependencies.NODE_INDEX_URL:
            return json.dumps(index).encode()
        assert url == "https://nodejs.org/dist/v24.5.0/SHASUMS256.txt"
        return checksums.encode()

    monkeypatch.setattr(system_dependencies, "_read_url", fake_read)

    url, checksum = system_dependencies._node_archive()

    assert url == "https://nodejs.org/dist/v24.5.0/node-v24.5.0-win-x64.zip"
    assert checksum == "b" * 64
