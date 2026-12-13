"""Tests for the Movies / Series stack: FFmpeg, Comet guard and cache pruning."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import film_service


class PrepareStreamingFfmpegTests(unittest.TestCase):
    """The pinned service ships its DLLs in ffmpeg/, away from its binaries."""

    def _service_dir(self, folder: str) -> Path:
        directory = Path(folder) / "stremio-service"
        (directory / "ffmpeg").mkdir(parents=True)
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            (directory / name).write_bytes(b"exe")
        return directory

    def test_libraries_are_placed_beside_the_binaries(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._service_dir(folder)
            for name in ("avcodec-58.dll", "avutil-56.dll"):
                (directory / "ffmpeg" / name).write_bytes(b"dll")

            film_service._prepare_streaming_ffmpeg(directory)

            for name in ("avcodec-58.dll", "avutil-56.dll"):
                self.assertTrue((directory / name).is_file(), name)

    def test_a_second_call_places_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._service_dir(folder)
            (directory / "ffmpeg" / "avcodec-58.dll").write_bytes(b"dll")
            film_service._prepare_streaming_ffmpeg(directory)
            placed = directory / "avcodec-58.dll"
            stamp = placed.stat().st_mtime_ns

            film_service._prepare_streaming_ffmpeg(directory)

            self.assertEqual(placed.stat().st_mtime_ns, stamp)

    def test_a_missing_libraries_folder_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "ffmpeg.exe").write_bytes(b"exe")

            film_service._prepare_streaming_ffmpeg(directory)

            self.assertEqual([item.name for item in directory.iterdir()], ["ffmpeg.exe"])


class CometGuardTests(unittest.TestCase):
    """A Comet that is running but silent must be replaced, not trusted."""

    def _comet_dir(self, folder: str) -> Path:
        directory = Path(folder) / "comet"
        (directory / ".venv" / "Scripts").mkdir(parents=True)
        (directory / ".venv" / "Scripts" / "python.exe").write_bytes(b"exe")
        return directory

    def _start(self, answers, processes, directory, age=3600.0, stopped=True):
        remaining = iter(answers)
        with (
            mock.patch.object(film_service, "responds", side_effect=lambda _url: next(remaining, False)),
            mock.patch.object(film_service, "comet_dir", return_value=directory),
            mock.patch.object(film_service, "_comet_processes", return_value=processes),
            mock.patch.object(film_service, "_process_age", return_value=age),
            mock.patch.object(film_service, "_stop_process", return_value=stopped) as stop,
            mock.patch.object(film_service, "_terminate") as terminate,
            mock.patch.object(film_service, "_spawn") as spawn,
            mock.patch.object(film_service, "COMET_RESTART_GRACE", 0.0),
            mock.patch("film_service.time.sleep"),
        ):
            error = film_service._start_comet()
        return error, spawn, stop, terminate

    def test_a_comet_that_answers_is_left_running(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)

            error, spawn, stop, terminate = self._start([False, True], [4242], directory)

            self.assertIsNone(error)
            spawn.assert_not_called()
            stop.assert_not_called()
            terminate.assert_not_called()

    def test_a_young_comet_is_never_killed(self) -> None:
        """Starting or migrating: a kill here can leave the database broken."""
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)

            error, spawn, stop, terminate = self._start([], [4242], directory, age=60.0)

            self.assertIsNone(error)
            stop.assert_not_called()
            spawn.assert_not_called()
            terminate.assert_not_called()

    def test_a_comet_of_unknown_age_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)

            error, spawn, stop, terminate = self._start([], [4242], directory, age=None)

            self.assertIsNone(error)
            stop.assert_not_called()
            spawn.assert_not_called()
            terminate.assert_not_called()

    def test_a_long_stuck_comet_is_closed_then_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)

            error, spawn, stop, terminate = self._start([], [4242], directory)

            self.assertIsNone(error)
            stop.assert_called_once_with(4242, film_service.COMET_STOP_TIMEOUT)
            terminate.assert_not_called()
            spawn.assert_called_once()

    def test_a_stuck_comet_that_cannot_be_stopped_is_not_duplicated(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)

            error, spawn, stop, _terminate = self._start([], [4242], directory, stopped=False)

            self.assertIn("could not be stopped", error or "")
            stop.assert_called_once_with(4242, film_service.COMET_STOP_TIMEOUT)
            spawn.assert_not_called()

    def test_a_graceful_close_that_works_never_forces(self) -> None:
        with (
            mock.patch.object(film_service.subprocess, "run") as run,
            mock.patch.object(film_service, "_image_name", return_value=None),
            mock.patch.object(film_service, "_terminate") as terminate,
            mock.patch("film_service.time.sleep"),
        ):
            self.assertTrue(film_service._stop_process(4242, 5.0))

        self.assertEqual(run.call_args.args[0][:2], ["taskkill", "/PID"])
        self.assertNotIn("/F", run.call_args.args[0], "a stuck Comet is closed, not killed")
        terminate.assert_not_called()

    def test_a_close_request_that_is_ignored_falls_back_to_a_forced_stop(self) -> None:
        with (
            mock.patch.object(film_service.subprocess, "run"),
            mock.patch.object(film_service, "_image_name", return_value="python.exe"),
            mock.patch.object(film_service, "_terminate", return_value=True) as terminate,
            mock.patch("film_service.time.sleep"),
        ):
            self.assertFalse(film_service._stop_process(4242, 5.0))

        terminate.assert_called_once_with(4242)

    def test_no_comet_process_means_a_plain_start(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)

            error, spawn, stop, terminate = self._start([False], [], directory)

            self.assertIsNone(error)
            stop.assert_not_called()
            terminate.assert_not_called()
            spawn.assert_called_once()

    def test_a_reachable_server_is_never_probed_further(self) -> None:
        with (
            mock.patch.object(film_service, "responds", return_value=True),
            mock.patch.object(film_service, "_comet_processes") as processes,
            mock.patch.object(film_service, "_spawn") as spawn,
        ):
            self.assertIsNone(film_service._start_comet())

        processes.assert_not_called()
        spawn.assert_not_called()


class StreamingCacheTests(unittest.TestCase):
    def _entry(self, root: Path, name: str, size: int, age_days: float) -> Path:
        entry = root / name
        entry.mkdir()
        (entry / "piece.bin").write_bytes(b"x" * size)
        stamp = time.time() - age_days * 86400
        os.utime(entry, (stamp, stamp))
        return entry

    def test_idle_entries_are_dropped_and_recent_ones_kept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = self._entry(root, "oldhash", 128, film_service.CACHE_IDLE_DAYS + 5)
            fresh = self._entry(root, "freshhash", 128, 1)

            with mock.patch.object(film_service, "_streaming_cache_root", return_value=root):
                film_service._prune_streaming_cache()

            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())

    def test_the_oldest_entry_goes_first_above_the_ceiling(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            older = self._entry(root, "a", 100, 3)
            newer = self._entry(root, "b", 100, 1)

            with (
                mock.patch.object(film_service, "_streaming_cache_root", return_value=root),
                mock.patch.object(film_service, "CACHE_MAX_BYTES", 150),
            ):
                film_service._prune_streaming_cache()

            self.assertFalse(older.exists(), "the oldest entry frees the ceiling first")
            self.assertTrue(newer.exists())

    def test_cache_is_not_touched_while_the_server_runs(self) -> None:
        with (
            mock.patch.object(film_service, "streaming_server_dir", return_value=None),
            mock.patch.object(film_service, "responds", return_value=True),
            mock.patch.object(film_service, "_prune_streaming_cache") as prune,
        ):
            self.assertIsNone(film_service._start_streaming_server())

        prune.assert_not_called()


class FirstLaunchStremioTests(unittest.TestCase):
    """A fresh clone gets the pinned DowFlow fork, never plain upstream."""

    def _runtime(self, root: Path, commands: list[list[str]]) -> list[str]:
        (root / "scripts").mkdir(exist_ok=True)
        (root / "scripts" / "build_stremio_fork.py").write_text("", encoding="utf-8")

        def fake_step(command, cwd, timeout=1800.0):
            commands.append(command)
            return True, ""

        with (
            mock.patch.object(film_service, "SOURCE_DIR", root),
            mock.patch.object(
                film_service.shutil,
                "which",
                lambda name: f"{name}.exe" if name in {"node", "git"} else None,
            ),
            mock.patch.object(film_service, "_pnpm_command", return_value=["pnpm"]),
            mock.patch.object(film_service, "_run_step", side_effect=fake_step),
        ):
            return film_service.ensure_runtime(lambda message: None)

    def test_the_pinned_fork_is_built_from_scratch(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            commands: list[list[str]] = []

            problems = self._runtime(Path(folder), commands)

            self.assertEqual(problems, [])
            self.assertTrue(
                any("build_stremio_fork.py" in " ".join(command) for command in commands),
                commands,
            )

    def test_an_existing_checkout_is_never_rebuilt(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            web = root / "films" / "stremio-web"
            (web / "build").mkdir(parents=True)
            (web / "package.json").write_text("{}", encoding="utf-8")
            (web / "build" / "index.html").write_text("", encoding="utf-8")
            commands: list[list[str]] = []

            problems = self._runtime(root, commands)

            self.assertEqual(problems, [])
            self.assertFalse(
                any("build_stremio_fork.py" in " ".join(command) for command in commands),
                commands,
            )

    def test_a_failed_build_is_rebuilt_on_the_next_launch(self) -> None:
        """A checkout without its bundle must not stay black for ever."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            web = root / "films" / "stremio-web"
            web.mkdir(parents=True)
            (web / "package.json").write_text("{}", encoding="utf-8")
            commands: list[list[str]] = []

            with mock.patch.object(
                film_service, "_stremio_fork_checkout_ready", return_value=True
            ):
                problems = self._runtime(root, commands)

            self.assertEqual(problems, [])
            self.assertTrue(
                any("build_stremio_fork.py" in " ".join(command) for command in commands),
                commands,
            )

    def test_a_foreign_checkout_is_not_moved_to_the_fork(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            web = root / "films" / "stremio-web"
            web.mkdir(parents=True)
            (web / "package.json").write_text("{}", encoding="utf-8")
            commands: list[list[str]] = []

            with mock.patch.object(
                film_service, "_stremio_fork_checkout_ready", return_value=False
            ):
                problems = self._runtime(root, commands)

            self.assertEqual(len(problems), 1)
            self.assertIn("not the pinned", problems[0])
            self.assertFalse(
                any("build_stremio_fork.py" in " ".join(command) for command in commands),
                commands,
            )


class FilmStatusTests(unittest.TestCase):
    """The Movies page needs a real bundle to open in the central server."""

    def _status(self, directory: Path, *, central: bool = True) -> dict:
        with (
            mock.patch.object(film_service, "stremio_web_dir", return_value=directory),
            mock.patch.object(film_service, "_central_mode", return_value=central),
            mock.patch.object(
                film_service, "_probe_all", return_value=(True, True, True, True)
            ),
        ):
            return film_service.status()

    def test_a_checkout_without_its_bundle_is_not_available(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "package.json").write_text("{}", encoding="utf-8")

            data = self._status(directory)

        self.assertFalse(data["services"]["stremio_web"]["available"])
        self.assertFalse(data["ready"])

    def test_a_built_checkout_is_available(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "build").mkdir()
            (directory / "build" / "index.html").write_text("", encoding="utf-8")

            data = self._status(directory)

        self.assertTrue(data["services"]["stremio_web"]["available"])
        self.assertTrue(data["ready"])

    def test_the_prebuilt_bundle_of_an_installed_edition_is_available(
        self,
    ) -> None:
        """An installed edition ships no films/ folder, only its bundle."""
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder) / "stremio" / "build"
            bundle.mkdir(parents=True)
            (bundle / "index.html").write_text("", encoding="utf-8")

            with (
                mock.patch.object(film_service, "IS_FROZEN", True),
                mock.patch.object(
                    film_service.sys, "_MEIPASS", folder, create=True
                ),
                mock.patch.object(
                    film_service, "stremio_web_dir", return_value=None
                ),
                mock.patch.object(
                    film_service, "_central_mode", return_value=True
                ),
                mock.patch.object(
                    film_service, "_probe_all", return_value=(True, True, True, True)
                ),
            ):
                data = film_service.status()

        self.assertTrue(data["services"]["stremio_web"]["available"])
        self.assertTrue(data["ready"])


if __name__ == "__main__":
    unittest.main()
