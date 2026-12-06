"""Tests for the DowFlow Music (Liner) launcher lookup in an installed build."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import app
import launcher


class LinerLauncherTests(unittest.TestCase):
    def _spec_for(self, executable: Path, *, attach_to_menu: bool = False):
        return launcher.liner_launcher_spec(
            frozen=True,
            executable=executable.resolve(),
            source_dir=executable.parent,
            attach_to_menu=attach_to_menu,
        )

    def test_menu_edition_finds_music_installed_beside_it(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "DowFlow"
            menu = root / "menu"
            music = root / "submenus" / "music"
            menu.mkdir(parents=True)
            music.mkdir(parents=True)
            executable = menu / "DowFlow.exe"
            executable.write_text("exe", encoding="utf-8")
            liner = music / "dowflow-music.exe"
            liner.write_text("exe", encoding="utf-8")

            spec = self._spec_for(executable)

            self.assertIsNotNone(spec, "the menu must find the installed Music edition")
            self.assertEqual(spec[0], [str(liner.resolve()), "liner://home"])
            self.assertEqual(spec[1], music.resolve())

    def test_only_the_menu_launch_marks_music_as_attached(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            music = Path(folder) / "DowFlow" / "submenus" / "music"
            music.mkdir(parents=True)
            executable = music / "dowflow-music.exe"
            executable.write_text("exe", encoding="utf-8")

            spec = self._spec_for(executable, attach_to_menu=True)

            self.assertIsNotNone(spec)
            self.assertEqual(
                spec[0],
                [
                    str(executable.resolve()),
                    "liner://home",
                    "--attach-dowflow-menu",
                ],
            )

    def test_music_edition_finds_its_own_executable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            music = Path(folder) / "DowFlow" / "submenus" / "music"
            music.mkdir(parents=True)
            executable = music / "dowflow-music.exe"
            executable.write_text("exe", encoding="utf-8")

            spec = self._spec_for(executable)

            self.assertIsNotNone(spec)
            self.assertEqual(
                spec[0],
                [str(executable.resolve()), "liner://home"],
            )

    def test_no_music_edition_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            menu = Path(folder) / "DowFlow" / "menu"
            menu.mkdir(parents=True)
            executable = menu / "DowFlow.exe"
            executable.write_text("exe", encoding="utf-8")

            self.assertIsNone(self._spec_for(executable))


class MusicLaunchEndpointTests(unittest.TestCase):
    """Opening Music leaves the menu available and reports a failed launch."""

    def _post(self, code: int):
        with mock.patch.object(launcher, "launch_music", return_value=code):
            return app.app.test_client().post("/api/music/open")

    def test_a_failed_launch_keeps_the_menu_available(self) -> None:
        response = self._post(1)

        self.assertEqual(response.status_code, 500)
        self.assertFalse(response.get_json()["success"])

    def test_a_running_music_app_leaves_the_menu_open(self) -> None:
        with mock.patch.object(launcher, "launch_music", return_value=0) as launch:
            response = app.app.test_client().post("/api/music/open")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        launch.assert_called_once_with(app.SOURCE_DIR, attach_to_menu=True)

    def test_source_mode_uses_the_fresh_build(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "src"
            liner = source / "desktop" / "liner"
            (liner / "release" / "win-unpacked").mkdir(parents=True)
            (liner / "release-build" / "win-unpacked").mkdir(parents=True)
            (liner / "package.json").write_text("{}", encoding="utf-8")
            (liner / "release" / "win-unpacked" / "dowflow-music.exe").write_text(
                "exe", encoding="utf-8"
            )
            fresh = liner / "release-build" / "win-unpacked" / "dowflow-music.exe"
            fresh.write_text("exe", encoding="utf-8")

            spec = launcher.liner_launcher_spec(
                frozen=False,
                executable=Path("DowFlow.exe"),
                source_dir=source,
            )

            self.assertIsNotNone(spec)
            # The fresh local build runs on its own Electron profile so the
            # installed Music edition cannot empty its playlists or library.
            executable, *flags = spec[0]
            self.assertEqual(executable, str(fresh))
            self.assertEqual(
                flags,
                [
                    f"--user-data-dir={source / 'music-profile'}",
                    "liner://home",
                ],
            )
            self.assertTrue((source / "music-profile").is_dir())

    def test_source_launch_returns_to_music_without_attaching_normally(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            command = launcher.liner_launch_command(Path(folder))
            menu_command = launcher.liner_launch_command(
                Path(folder), attach_to_menu=True
            )

        self.assertIn("liner://home", command)
        self.assertNotIn("--attach-dowflow-menu", command)
        self.assertIn("--attach-dowflow-menu", menu_command)

class MusicBuildFreshnessTests(unittest.TestCase):
    """start.bat music must rebuild the packaged app when sources changed."""

    def _tree(self, folder: str, source_age: float, build_age: float) -> Path:
        root = Path(folder)
        liner = root / "desktop" / "liner"
        (liner / "src").mkdir(parents=True)
        source = liner / "src" / "App.tsx"
        source.write_text("source", encoding="utf-8")
        package = liner / "package.json"
        package.write_text("{}", encoding="utf-8")
        executable = liner / "release-build" / "win-unpacked" / "dowflow-music.exe"
        executable.parent.mkdir(parents=True)
        executable.write_text("exe", encoding="utf-8")
        now = time.time()
        # package.json counts as a source, so it gets the source age too: left at
        # "now", it made the comparison hinge on a one-millisecond margin that a
        # coarser filesystem clock can invert.
        aged = ((source, source_age), (package, source_age), (executable, build_age))
        for path, age in aged:
            os.utime(path, (now - age, now - age))
        return root

    def test_missing_packaged_app_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "desktop" / "liner").mkdir(parents=True)
            self.assertFalse(launcher.liner_build_is_current(root))

    def test_newer_source_triggers_a_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._tree(folder, source_age=0, build_age=600)
            self.assertFalse(launcher.liner_build_is_current(root))

    def test_fresh_build_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = self._tree(folder, source_age=600, build_age=0)
            self.assertTrue(launcher.liner_build_is_current(root))

    def test_a_rebuilt_intermediate_output_does_not_hide_an_old_package(self) -> None:
        """dist/dist-electron can be newer than the packaged app: ignore them."""
        with tempfile.TemporaryDirectory() as folder:
            # Sources are newer than the executable, but an intermediate build
            # output is newer still: only the packaged app may prove freshness.
            root = self._tree(folder, source_age=0, build_age=600)
            intermediate = root / "desktop" / "liner" / "dist-electron"
            intermediate.mkdir(parents=True, exist_ok=True)
            (intermediate / "main.js").write_text("built", encoding="utf-8")

            self.assertFalse(launcher.liner_build_is_current(root))


if __name__ == "__main__":
    unittest.main()
