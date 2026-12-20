"""Tests for the Movies / Series stack: FFmpeg, Comet guard and cache pruning."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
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


class StreamingServerLookupTests(unittest.TestCase):
    """The WinGet install must be found wherever it was extracted."""

    def test_program_files_install_is_found(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            service = root / "StremioService"
            service.mkdir()
            (service / "stremio-service.exe").write_bytes(b"exe")
            with (
                mock.patch.object(film_service, "SOURCE_DIR", root / "app"),
                mock.patch.dict(
                    os.environ,
                    {
                        "DOWFLOW_STREAMING_SERVER_DIR": "",
                        "ProgramFiles": str(root),
                        "ProgramFiles(x86)": str(root / "x86"),
                        "LOCALAPPDATA": str(root / "local"),
                    },
                ),
            ):
                self.assertEqual(film_service.streaming_server_dir(), service)

    def test_winget_portable_package_is_found(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            local = root / "Local"
            package = (
                local
                / "Microsoft"
                / "WinGet"
                / "Packages"
                / "Stremio.StremioService_8wekyb3d8bbwe"
            )
            nested = package / "stremio-service"
            nested.mkdir(parents=True)
            (nested / "stremio-service.exe").write_bytes(b"exe")
            with (
                mock.patch.object(film_service, "SOURCE_DIR", root / "app"),
                mock.patch.dict(
                    os.environ,
                    {
                        "DOWFLOW_STREAMING_SERVER_DIR": "",
                        "LOCALAPPDATA": str(local),
                        "ProgramFiles": str(root / "ProgramFiles"),
                        "ProgramFiles(x86)": str(root / "ProgramFiles32"),
                    },
                ),
            ):
                self.assertEqual(film_service.streaming_server_dir(), nested)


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


class CometEnvTests(unittest.TestCase):
    """Comet must start with the .env DowFlow copies from .env-sample."""

    def test_empty_json_settings_are_repaired_and_comments_kept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder) / ".env"
            env.write_text(
                "DATABASE_URL= # keep\n"
                "DATABASE_READ_REPLICA_URLS='' # Optional JSON array\n"
                "SCRAPER_TIMEOUT_OVERRIDES=\n"
                "INDEXER_LANGUAGES=[\"fr\"] # explicit\n",
                encoding="utf-8",
            )

            self.assertTrue(film_service._repair_comet_env(env))
            repaired = env.read_text(encoding="utf-8")

            self.assertIn("DATABASE_READ_REPLICA_URLS=[] # Optional JSON array", repaired)
            self.assertIn("SCRAPER_TIMEOUT_OVERRIDES={}", repaired)
            self.assertIn("DATABASE_URL= # keep", repaired)
            self.assertIn("INDEXER_LANGUAGES=[\"fr\"] # explicit", repaired)
            self.assertFalse(film_service._repair_comet_env(env))

    def test_starting_comet_repairs_an_existing_env(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "comet"
            (directory / ".venv" / "Scripts").mkdir(parents=True)
            (directory / ".venv" / "Scripts" / "python.exe").write_bytes(b"exe")
            env = directory / ".env"
            env.write_text("DATABASE_READ_REPLICA_URLS=''\n", encoding="utf-8")

            with (
                mock.patch.object(film_service, "comet_dir", return_value=directory),
                mock.patch.object(film_service, "_comet_processes", return_value=[]),
                mock.patch.object(film_service, "_spawn") as spawn,
            ):
                error = film_service._start_comet(running=False)

            self.assertIsNone(error)
            self.assertEqual(
                env.read_text(encoding="utf-8").strip(),
                "DATABASE_READ_REPLICA_URLS=[]",
            )
            spawn.assert_called_once()

    def test_concurrent_stack_requests_start_comet_once(self) -> None:
        calls: list[int] = []
        started = False

        def fake_start(running=False):
            nonlocal started
            if running:
                return None
            calls.append(1)
            started = True
            time.sleep(0.05)
            return None

        with (
            mock.patch.object(
                film_service,
                "_probe_all",
                side_effect=lambda: (False, started, False, False),
            ),
            mock.patch.object(film_service, "_start_streaming_server", return_value=None),
            mock.patch.object(film_service, "_start_comet", side_effect=fake_start),
            mock.patch.object(film_service, "_start_extension", return_value=None),
            mock.patch.object(film_service, "_start_stremio_web", return_value=None),
            mock.patch.object(film_service, "_central_mode", return_value=False),
            mock.patch.object(film_service, "_apply_streaming_tuning", return_value=None),
        ):
            threads = [
                threading.Thread(target=film_service.ensure_stack) for _ in range(2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(len(calls), 1)

    def test_concurrent_direct_comet_starts_spawn_once(self) -> None:
        spawn_calls: list[tuple] = []

        def fake_processes(_directory: Path) -> list[int]:
            if spawn_calls:
                return [4242]
            # Without a lock the second caller enters here too, before the
            # first one has spawned, and both start Comet.
            time.sleep(0.1)
            return []

        def fake_spawn(*args, **kwargs) -> None:
            spawn_calls.append(args)

        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "comet"
            (directory / ".venv" / "Scripts").mkdir(parents=True)
            (directory / ".venv" / "Scripts" / "python.exe").write_bytes(b"exe")
            (directory / ".env").write_text("", encoding="utf-8")
            with (
                mock.patch.object(film_service, "comet_dir", return_value=directory),
                mock.patch.object(
                    film_service, "_comet_processes", side_effect=fake_processes
                ),
                mock.patch.object(
                    film_service, "_wait_for_manifest", return_value=True
                ),
                mock.patch.object(film_service, "_spawn", side_effect=fake_spawn),
            ):
                threads = [
                    threading.Thread(
                        target=film_service._start_comet, kwargs={"running": False}
                    )
                    for _ in range(2)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()

        self.assertEqual(len(spawn_calls), 1)


class ServiceStateTests(unittest.TestCase):
    """A stale service must be stoppable without the optional psutil package."""

    def _state(self, folder: str, entries: list[dict]) -> Path:
        path = Path(folder) / "film-services.json"
        path.write_text(json.dumps(entries), encoding="utf-8")
        return path

    def test_stop_services_uses_the_image_name_without_psutil(self) -> None:
        entry = {
            "name": "streaming_server",
            "pid": 4242,
            "image": "streaming-server.exe",
        }
        with tempfile.TemporaryDirectory() as folder:
            state = self._state(folder, [entry])
            with (
                mock.patch.object(film_service, "_STATE_FILE", state),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(
                    film_service,
                    "_process_identity",
                    return_value={"image": "streaming-server.exe", "cmdline": ()},
                ),
                mock.patch.object(
                    film_service, "_terminate", return_value=True
                ) as terminate,
            ):
                stopped = film_service.stop_services()

            self.assertEqual(stopped, ["streaming_server"])
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), [])
            terminate.assert_called_once_with(4242)

    def test_stop_services_keeps_an_unproven_entry(self) -> None:
        entry = {
            "name": "streaming_server",
            "pid": 4242,
            "image": "streaming-server.exe",
        }
        with tempfile.TemporaryDirectory() as folder:
            state = self._state(folder, [entry])
            with (
                mock.patch.object(film_service, "_STATE_FILE", state),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(
                    film_service,
                    "_process_identity",
                    return_value={"image": "other.exe", "cmdline": ()},
                ),
                mock.patch.object(film_service, "_terminate") as terminate,
            ):
                stopped = film_service.stop_services()

            self.assertEqual(stopped, [])
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), [entry])
            terminate.assert_not_called()

    def test_stop_services_keeps_an_entry_when_the_kill_fails(self) -> None:
        entry = {
            "name": "streaming_server",
            "pid": 4242,
            "image": "streaming-server.exe",
        }
        with tempfile.TemporaryDirectory() as folder:
            state = self._state(folder, [entry])
            with (
                mock.patch.object(film_service, "_STATE_FILE", state),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(
                    film_service,
                    "_process_identity",
                    return_value={"image": "streaming-server.exe", "cmdline": ()},
                ),
                mock.patch.object(film_service, "_terminate", return_value=False),
            ):
                stopped = film_service.stop_services()

            self.assertEqual(stopped, [])
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), [entry])

    def test_stop_services_stops_at_the_deadline(self) -> None:
        entries = [
            {"name": "streaming_server", "pid": 4242, "image": "streaming-server.exe"},
            {"name": "comet", "pid": 4343, "image": "python.exe"},
        ]
        with tempfile.TemporaryDirectory() as folder:
            state = self._state(folder, entries)
            with (
                mock.patch.object(film_service, "_STATE_FILE", state),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(film_service, "_terminate") as terminate,
            ):
                stopped = film_service.stop_services(timeout=0)

            self.assertEqual(stopped, [])
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), entries)
            terminate.assert_not_called()

    def test_stop_services_keeps_an_entry_when_the_check_fails(self) -> None:
        entry = {
            "name": "streaming_server",
            "pid": 4242,
            "image": "streaming-server.exe",
        }
        with tempfile.TemporaryDirectory() as folder:
            state = self._state(folder, [entry])
            with (
                mock.patch.object(film_service, "_STATE_FILE", state),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(film_service, "_process_identity", return_value=None),
                mock.patch.object(film_service, "_pid_alive", return_value=True),
                mock.patch.object(film_service, "_terminate") as terminate,
            ):
                stopped = film_service.stop_services()

            self.assertEqual(stopped, [])
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), [entry])
            terminate.assert_not_called()

    def test_stop_services_drops_a_gone_entry(self) -> None:
        entry = {
            "name": "streaming_server",
            "pid": 4242,
            "image": "streaming-server.exe",
        }
        with tempfile.TemporaryDirectory() as folder:
            state = self._state(folder, [entry])
            with (
                mock.patch.object(film_service, "_STATE_FILE", state),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(film_service, "_process_identity", return_value=None),
                mock.patch.object(film_service, "_pid_alive", return_value=False),
                mock.patch.object(film_service, "_terminate") as terminate,
            ):
                stopped = film_service.stop_services()

            self.assertEqual(stopped, [])
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")), [])
            terminate.assert_not_called()

    def test_process_identity_falls_back_to_the_image_name(self) -> None:
        with (
            mock.patch.dict(sys.modules, {"psutil": None}),
            mock.patch.object(
                film_service, "_image_name", return_value="streaming-server.exe"
            ),
            mock.patch.object(film_service, "_command_line", return_value=None),
        ):
            identity = film_service._process_identity(4242)

        self.assertEqual(
            identity,
            {
                "image": "streaming-server.exe",
                "cmdline": (),
                "create_time": None,
                "cwd": "",
            },
        )

    def test_process_identity_falls_back_to_the_command_line(self) -> None:
        with (
            mock.patch.dict(sys.modules, {"psutil": None}),
            mock.patch.object(film_service, "_image_name", return_value="python.exe"),
            mock.patch.object(
                film_service, "_command_line", return_value="python.exe -m comet"
            ),
        ):
            identity = film_service._process_identity(4242)

        self.assertEqual(
            identity,
            {
                "image": "python.exe",
                "cmdline": ("python.exe -m comet",),
                "create_time": None,
                "cwd": "",
            },
        )

    def test_state_identity_refuses_a_shared_image_without_a_command_line(self) -> None:
        self.assertFalse(
            film_service._state_identity_matches(
                {"image": "python.exe", "cmdline": ["python.exe", "-m", "comet"]},
                {"image": "python.exe", "cmdline": ()},
            )
        )

    def test_state_identity_matches_the_command_line(self) -> None:
        self.assertTrue(
            film_service._state_identity_matches(
                {"image": "python.exe", "cmdline": ["python.exe", "-m", "comet"]},
                {"image": "python.exe", "cmdline": ("python.exe -m comet",)},
            )
        )

    def test_pid_alive_reports_an_exited_process_with_an_open_handle(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows handle behaviour")
        dummy = subprocess.Popen([sys.executable, "-c", "pass"])
        try:
            dummy.wait(timeout=5)
            self.assertFalse(film_service._pid_alive(dummy.pid))
        finally:
            if dummy.poll() is None:
                dummy.kill()
                dummy.wait()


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

    def _upstream(self, root: Path, sha: str) -> None:
        directory = root / "stremio"
        directory.mkdir(exist_ok=True)
        (directory / "UPSTREAM.json").write_text(
            json.dumps({"patch_sha256": sha}), encoding="utf-8"
        )

    def test_a_bundle_from_an_older_patch_is_rebuilt(self) -> None:
        """A pull updates the patch; the ignored bundle must follow it."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self._upstream(root, "new-patch")
            web = root / "films" / "stremio-web"
            (web / "build").mkdir(parents=True)
            (web / "package.json").write_text("{}", encoding="utf-8")
            (web / "build" / "index.html").write_text("", encoding="utf-8")
            (web / "build" / ".dowflow-patch-sha256").write_text(
                "old-patch\n", encoding="utf-8"
            )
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

    def test_a_bundle_with_the_current_patch_stamp_is_not_rebuilt(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self._upstream(root, "new-patch")
            web = root / "films" / "stremio-web"
            (web / "build").mkdir(parents=True)
            (web / "package.json").write_text("{}", encoding="utf-8")
            (web / "build" / "index.html").write_text("", encoding="utf-8")
            (web / "build" / ".dowflow-patch-sha256").write_text(
                "new-patch\n", encoding="utf-8"
            )
            commands: list[list[str]] = []

            problems = self._runtime(root, commands)

            self.assertEqual(problems, [])
            self.assertFalse(
                any("build_stremio_fork.py" in " ".join(command) for command in commands),
                commands,
            )

    def test_runtime_creates_a_usable_comet_env_from_sample(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            comet = root / "films" / "comet"
            (comet / ".venv").mkdir(parents=True)
            (comet / ".env-sample").write_text(
                "DATABASE_READ_REPLICA_URLS=''\nSCRAPER_TIMEOUT_OVERRIDES=\"\"\n",
                encoding="utf-8",
            )
            commands: list[list[str]] = []

            with mock.patch.object(
                film_service, "_stremio_bundle_is_current", return_value=True
            ):
                problems = self._runtime(root, commands)

            self.assertEqual(problems, [])
            env_text = (comet / ".env").read_text(encoding="utf-8")
            self.assertIn("DATABASE_READ_REPLICA_URLS=[]", env_text)
            self.assertIn("SCRAPER_TIMEOUT_OVERRIDES={}", env_text)

    def test_a_machine_without_git_gets_a_clear_message(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            (root / "scripts" / "build_stremio_fork.py").write_text(
                "", encoding="utf-8"
            )
            commands: list[list[str]] = []

            def fake_step(command, cwd, timeout=1800.0):
                commands.append(command)
                return True, ""

            with (
                mock.patch.object(film_service, "SOURCE_DIR", root),
                mock.patch.object(film_service.shutil, "which", lambda name: None),
                mock.patch.object(film_service, "_pnpm_command", return_value=["pnpm"]),
                mock.patch.object(film_service, "_run_step", side_effect=fake_step),
            ):
                problems = film_service.ensure_runtime(lambda message: None)

            assert any("Git" in problem for problem in problems), problems
            assert not any(
                "build_stremio_fork.py" in " ".join(command) for command in commands
            ), commands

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
