"""Tests for the Movies / Series stack: FFmpeg, Comet guard and cache pruning."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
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

    def test_a_tracked_comet_is_waited_for_when_the_process_scan_misses_it(self) -> None:
        """A failed process scan must not start a second Comet on the same port."""
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)
            tracked = mock.Mock(pid=4242)
            tracked.poll.return_value = None
            answered = iter([False, False])
            with (
                mock.patch.object(film_service, "_PROCESSES", {"comet": tracked}),
                mock.patch.object(
                    film_service,
                    "responds",
                    side_effect=lambda _url: next(answered, False),
                ),
                mock.patch.object(film_service, "comet_dir", return_value=directory),
                mock.patch.object(film_service, "_comet_processes", return_value=[]),
                mock.patch.object(film_service, "_process_age", return_value=60.0),
                mock.patch.object(film_service, "_spawn") as spawn,
                mock.patch.object(film_service, "COMET_RESTART_GRACE", 0.0),
            ):
                error = film_service._start_comet()

        self.assertIsNone(error)
        spawn.assert_not_called()

    def test_a_comet_that_stops_at_startup_reports_its_log(self) -> None:
        """Port taken or broken database: show Comet's own error, not silence."""
        with tempfile.TemporaryDirectory() as folder:
            directory = self._comet_dir(folder)
            directory.joinpath(".env").write_text("", encoding="utf-8")
            log_path = Path(folder) / "logs" / "film-comet.log"
            log_path.parent.mkdir()
            log_path.write_text("", encoding="utf-8")
            process = mock.Mock(spec=subprocess.Popen)
            process.wait.return_value = 1

            def fake_spawn(*_args, **_kwargs):
                with log_path.open("a", encoding="utf-8") as handle:
                    handle.write("=== launch\nerror: address already in use\n")
                return process

            with (
                mock.patch.object(film_service, "BASE_DIR", Path(folder)),
                mock.patch.object(film_service, "_PROCESSES", {}),
                mock.patch.object(film_service, "comet_dir", return_value=directory),
                mock.patch.object(film_service, "_comet_processes", return_value=[]),
                mock.patch.object(film_service, "responds", return_value=False),
                mock.patch.object(film_service, "_spawn", side_effect=fake_spawn),
            ):
                error = film_service._start_comet()

        self.assertIn("Comet stopped at startup", error or "")
        self.assertIn("address already in use", error or "")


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
                "DATABASE_READ_REPLICA_URLS=[]\n"
                "SCRAPE_TORRENTIO=live\n"
                "SCRAPE_ZILEAN=live\n"
                "SCRAPE_STREMTHRU=live",
            )
            spawn.assert_called_once()

    def test_comet_without_any_scraper_gets_dowflow_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder) / ".env"
            env.write_text(
                "DATABASE_URL=sqlite:///comet.db\n"
                "SCRAPE_LOCK_TTL=300\n"
                "LIVE_SCRAPE_TIMEOUT=30 # Max runtime\n"
                "SCRAPE_TORRENTIO=False # Torrentio\n"
                "SCRAPE_ZILEAN=False\n"
                "SCRAPE_NYAA=False\n",
                encoding="utf-8",
            )

            self.assertTrue(film_service._enable_default_comet_scrapers(env))
            updated = env.read_text(encoding="utf-8")

            self.assertIn("SCRAPE_TORRENTIO=live # Torrentio", updated)
            self.assertIn("SCRAPE_ZILEAN=live\n", updated)
            self.assertIn("SCRAPE_STREMTHRU=live\n", updated)
            self.assertIn("LIVE_SCRAPE_TIMEOUT=15 # Max runtime", updated)
            self.assertIn("SCRAPE_NYAA=False\n", updated)
            self.assertIn("DATABASE_URL=sqlite:///comet.db\n", updated)
            self.assertFalse(film_service._enable_default_comet_scrapers(env))

    def test_comet_scrapers_enabled_by_the_user_are_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder) / ".env"
            original = (
                "LIVE_SCRAPE_TIMEOUT=30\n"
                "SCRAPE_TORRENTIO=False\n"
                "SCRAPE_NYAA=live # user choice\n"
                "SCRAPE_STREMTHRU=background\n"
            )
            env.write_text(original, encoding="utf-8")

            self.assertFalse(film_service._enable_default_comet_scrapers(env))
            self.assertEqual(env.read_text(encoding="utf-8"), original)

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
            mock.patch.object(
                film_service, "install_streaming_server", return_value=None
            ),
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
                mock.patch.object(
                    film_service, "install_streaming_server", return_value=None
                ),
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


class StreamingFfmpegRepairTests(unittest.TestCase):
    """The WinGet Stremio Service zip ships FFmpeg without the DLLs it imports."""

    LIBRARIES = {"avcodec-58.dll": 4, "avutil-56.dll": 3}

    def _server_dir(self, folder: str) -> Path:
        directory = Path(folder) / "stremio-service"
        directory.mkdir(parents=True)
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            (directory / name).write_bytes(b"exe")
        return directory

    def test_a_server_with_its_dlls_needs_no_repair(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._server_dir(folder)
            for name in self.LIBRARIES:
                (directory / name).write_bytes(b"dll")
            with (
                mock.patch.object(film_service, "_STREAMING_FFMPEG_LIBRARIES", self.LIBRARIES),
                mock.patch.object(film_service, "stremio_desktop_dir", return_value=None),
                mock.patch.object(
                    film_service,
                    "_streaming_ffmpeg_folder",
                    return_value=Path(folder) / "dowflow-ffmpeg",
                ),
            ):
                self.assertFalse(film_service._streaming_ffmpeg_repair_needed(directory))

    def test_the_winget_install_needs_its_missing_dlls(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._server_dir(folder)
            with (
                mock.patch.object(film_service, "_STREAMING_FFMPEG_LIBRARIES", self.LIBRARIES),
                mock.patch.object(film_service, "stremio_desktop_dir", return_value=None),
                mock.patch.object(
                    film_service,
                    "_streaming_ffmpeg_folder",
                    return_value=Path(folder) / "dowflow-ffmpeg",
                ),
            ):
                self.assertTrue(film_service._streaming_ffmpeg_repair_needed(directory))

    def test_the_missing_libraries_are_downloaded_next_to_the_binaries(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._server_dir(folder)
            target = Path(folder) / "dowflow-ffmpeg"
            payloads = {"avcodec-58.dll": b"abcd", "avutil-56.dll": b"xyz"}

            class FakeResponse:
                def __init__(self, body: bytes) -> None:
                    self.body = body
                    self.offset = 0

                def read(self, size: int = -1) -> bytes:
                    chunk = self.body[self.offset:self.offset + size]
                    self.offset += len(chunk)
                    return chunk

                def __enter__(self) -> "FakeResponse":
                    return self

                def __exit__(self, *args) -> None:
                    return None

            def fake_urlopen(request, timeout=0):
                name = str(request.full_url).rsplit("/", 1)[-1]
                return FakeResponse(payloads[name])

            with (
                mock.patch.object(film_service, "_STREAMING_FFMPEG_LIBRARIES", self.LIBRARIES),
                mock.patch.object(
                    film_service.urllib.request, "urlopen", side_effect=fake_urlopen
                ) as urlopen,
            ):
                ok = film_service._download_streaming_ffmpeg(target, directory)

            self.assertTrue(ok)
            self.assertEqual((target / "ffmpeg.exe").read_bytes(), b"exe")
            self.assertEqual((target / "avcodec-58.dll").read_bytes(), b"abcd")
            self.assertEqual((target / "avutil-56.dll").read_bytes(), b"xyz")
            self.assertEqual(urlopen.call_count, 2)

    def test_an_incomplete_download_is_not_kept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "dowflow-ffmpeg"
            target.mkdir()
            destination = target / "avcodec-58.dll"

            class Truncated:
                def __init__(self) -> None:
                    self.body = b"ab"

                def read(self, size: int = -1) -> bytes:
                    chunk, self.body = self.body, b""
                    return chunk

                def __enter__(self) -> "Truncated":
                    return self

                def __exit__(self, *args) -> None:
                    return None

            with mock.patch.object(
                film_service.urllib.request, "urlopen", return_value=Truncated()
            ):
                self.assertFalse(
                    film_service._download_file(
                        "https://example.test/avcodec-58.dll", destination, 4
                    )
                )
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name("avcodec-58.dll.part").exists())

    def test_the_repaired_copy_is_handed_to_the_streaming_server(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "dowflow-ffmpeg"
            target.mkdir()
            (target / "ffmpeg.exe").write_bytes(b"exe")
            (target / "ffprobe.exe").write_bytes(b"exe")
            for name, size in self.LIBRARIES.items():
                (target / name).write_bytes(b"x" * size)
            with (
                mock.patch.object(film_service, "_STREAMING_FFMPEG_LIBRARIES", self.LIBRARIES),
                mock.patch.object(film_service, "stremio_desktop_dir", return_value=None),
                mock.patch.object(film_service, "_streaming_ffmpeg_folder", return_value=target),
            ):
                environment = film_service._streaming_environment()

            self.assertEqual(environment["FFMPEG_BIN"], str(target / "ffmpeg.exe"))
            self.assertEqual(environment["FFPROBE_BIN"], str(target / "ffprobe.exe"))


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


class StreamingServerInstallTests(unittest.TestCase):
    """The Streaming Server is a requirement: installed without asking."""

    def _archive(self, path: Path) -> str:
        with zipfile.ZipFile(path, "w") as bundle:
            for name in film_service._STREMIO_SERVICE_FILES:
                bundle.writestr(name, b"x")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_a_missing_server_is_downloaded_and_extracted(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "stremio-service-windows.zip"
            checksum = self._archive(source)
            payload = source.read_bytes()
            target = root / "films" / "stremio-service"

            class FakeResponse:
                headers = {"Content-Length": str(len(payload))}

                def __init__(self) -> None:
                    self.stream = io.BytesIO(payload)

                def read(self, size: int = -1) -> bytes:
                    return self.stream.read(size)

                def __enter__(self) -> "FakeResponse":
                    return self

                def __exit__(self, *args) -> None:
                    return None

            progress: list[tuple[int, int]] = []
            with (
                mock.patch.object(
                    film_service, "streaming_server_install_dir", return_value=target
                ),
                mock.patch.object(
                    film_service, "STREMIO_SERVICE_ARCHIVE_SHA256", checksum
                ),
                mock.patch.object(
                    film_service.urllib.request,
                    "urlopen",
                    return_value=FakeResponse(),
                ),
            ):
                error = film_service.install_streaming_server(
                    lambda done, total: progress.append((done, total))
                )

            self.assertIsNone(error)
            self.assertTrue((target / "stremio-service.exe").is_file())
            self.assertTrue((target / "stremio-runtime.exe").is_file())
            self.assertFalse(target.with_name("stremio-service.part").exists())
            self.assertEqual(progress[-1], (len(payload), len(payload)))
            self.assertFalse(
                film_service.streaming_server_install_status()["downloading"]
            )

    def test_a_corrupt_download_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "stremio-service-windows.zip"
            self._archive(source)
            payload = source.read_bytes()
            target = root / "films" / "stremio-service"

            class FakeResponse:
                headers = {"Content-Length": str(len(payload))}

                def __init__(self) -> None:
                    self.stream = io.BytesIO(payload)

                def read(self, size: int = -1) -> bytes:
                    return self.stream.read(size)

                def __enter__(self) -> "FakeResponse":
                    return self

                def __exit__(self, *args) -> None:
                    return None

            with (
                mock.patch.object(
                    film_service, "streaming_server_install_dir", return_value=target
                ),
                mock.patch.object(
                    film_service, "STREMIO_SERVICE_ARCHIVE_SHA256", "0" * 64
                ),
                mock.patch.object(
                    film_service.urllib.request,
                    "urlopen",
                    return_value=FakeResponse(),
                ),
            ):
                error = film_service.install_streaming_server()

            self.assertEqual(error, "checksum mismatch")
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name("stremio-service.part").exists())

    def test_a_missing_server_triggers_the_automatic_install(self) -> None:
        with (
            mock.patch.object(film_service, "streaming_server_dir", return_value=None),
            mock.patch.object(film_service, "responds", return_value=False),
            mock.patch.object(
                film_service, "_queue_streaming_server_install"
            ) as queue,
        ):
            error = film_service._start_streaming_server()

        queue.assert_called_once_with()
        self.assertIn("being installed", error)

    def test_a_finished_install_starts_the_streaming_server(self) -> None:
        with (
            mock.patch.object(
                film_service, "install_streaming_server", return_value=None
            ),
            mock.patch.object(film_service, "_start_streaming_server") as start,
            mock.patch.object(film_service.threading, "Thread") as thread,
        ):
            film_service._install_streaming_server_worker()

        start.assert_called_once_with(running=False)
        thread.assert_called_once()

    def test_a_failed_install_is_reported_in_the_status(self) -> None:
        state = {"active": False, "done": 0, "total": 0, "error": ""}
        with (
            mock.patch.object(
                film_service, "install_streaming_server", return_value="network down"
            ),
            mock.patch.object(film_service, "_STREAMING_INSTALL", state),
        ):
            film_service._install_streaming_server_worker()
            status = film_service.streaming_server_install_status()

        self.assertEqual(
            status, {"downloading": False, "percent": 0, "error": "network down"}
        )


class StreamingServerRestartTests(unittest.TestCase):
    """A busy Streaming Server must not be killed on one missed probe."""

    def _patch_server(self, directory: Path, tracked):
        return (
            mock.patch.object(
                film_service, "streaming_server_dir", return_value=directory
            ),
            mock.patch.object(film_service, "_prepare_streaming_ffmpeg"),
            mock.patch.object(film_service, "_patch_streaming_server_loopback"),
            mock.patch.object(film_service, "_queue_streaming_ffmpeg_repair"),
            mock.patch.object(film_service, "_prune_streaming_cache"),
            mock.patch.object(
                film_service, "_streaming_processes", return_value=[4242]
            ),
            mock.patch.object(
                film_service, "_PROCESSES", {"streaming-server": tracked}
            ),
            mock.patch.object(film_service.time, "sleep"),
        )

    def test_a_busy_server_that_answers_during_the_grace_is_not_replaced(self) -> None:
        tracked = mock.Mock(pid=4242)
        tracked.poll.return_value = None
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            for item in self._patch_server(Path(folder), tracked):
                stack.enter_context(item)
            terminate = stack.enter_context(
                mock.patch.object(film_service, "_terminate", return_value=True)
            )
            spawn = stack.enter_context(mock.patch.object(film_service, "_spawn"))
            wait = stack.enter_context(
                mock.patch.object(
                    film_service, "_wait_for_manifest", return_value=True
                )
            )
            # A 0.6 s status probe can miss a server that is busy opening a
            # torrent; the start path must still give it the grace period.
            error = film_service._start_streaming_server(running=False)

        self.assertIsNone(error)
        wait.assert_called_once_with(
            film_service.STREAMING_SERVER_SETTINGS,
            film_service.STREAMING_RESTART_GRACE,
        )
        terminate.assert_not_called()
        spawn.assert_not_called()

    def test_a_server_that_stays_silent_is_replaced_after_the_grace(self) -> None:
        tracked = mock.Mock(pid=4242)
        tracked.poll.return_value = None
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            for item in self._patch_server(Path(folder), tracked):
                stack.enter_context(item)
            terminate = stack.enter_context(
                mock.patch.object(film_service, "_terminate", return_value=True)
            )
            spawn = stack.enter_context(mock.patch.object(film_service, "_spawn"))
            stack.enter_context(
                mock.patch.object(
                    film_service, "_wait_for_manifest", return_value=False
                )
            )
            error = film_service._start_streaming_server(running=False)

        self.assertIsNone(error)
        terminate.assert_called_once_with(4242)
        spawn.assert_called_once()

    def test_a_missed_probe_still_waits_when_the_server_was_started_earlier(self) -> None:
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            for item in self._patch_server(Path(folder), None):
                stack.enter_context(item)
            stack.enter_context(
                mock.patch.object(film_service, "responds", return_value=False)
            )
            terminate = stack.enter_context(
                mock.patch.object(film_service, "_terminate", return_value=True)
            )
            spawn = stack.enter_context(mock.patch.object(film_service, "_spawn"))
            stack.enter_context(
                mock.patch.object(
                    film_service, "_wait_for_manifest", return_value=True
                )
            )
            error = film_service._start_streaming_server()

        self.assertIsNone(error)
        terminate.assert_not_called()
        spawn.assert_not_called()


class StreamingTuningTests(unittest.TestCase):
    """Stored server settings get the new caps and leave CPU for the server."""

    def test_the_thread_count_returns_to_default_and_the_caps_are_lowered(self) -> None:
        posted: list[dict] = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class Opener:
            def open(self, request, timeout=0):
                if isinstance(request, str):
                    values = {
                        "transcodeTrackConcurrency": 2,
                        "transcodeMaxBitRate": 10_000_000,
                        "btDownloadSpeedSoftLimit": 12_582_912,
                        "btDownloadSpeedHardLimit": 16_777_216,
                        "btMaxConnections": 80,
                        "transcodeHorsepower": 1.0,
                    }
                    return Response(json.dumps({"values": values}).encode())
                posted.append(json.loads(request.data))
                return Response(b"{}")

        with mock.patch.object(film_service, "_http_opener", return_value=Opener()):
            film_service._apply_streaming_tuning(timeout=0.1)

        self.assertEqual(
            posted,
            [
                {
                    "btDownloadSpeedSoftLimit": 8_388_608,
                    "btDownloadSpeedHardLimit": 12_582_912,
                    "btMaxConnections": 60,
                    "transcodeHorsepower": 0.75,
                }
            ],
        )


class StreamingServerFirewallTests(unittest.TestCase):
    """The Streaming Server must never listen on LAN interfaces."""

    def _server_js(self, folder: str) -> Path:
        directory = Path(folder) / "stremio-service"
        directory.mkdir(parents=True)
        source = "\n".join(
            old for old, _new in film_service._STREAMING_LOOPBACK_PATCHES
        )
        (directory / "server.js").write_text(source, encoding="utf-8")
        return directory

    def test_server_js_is_patched_to_listen_on_loopback_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = self._server_js(folder)

            self.assertTrue(film_service._patch_streaming_server_loopback(directory))

            patched = (directory / "server.js").read_text(encoding="utf-8")
            for old, new in film_service._STREAMING_LOOPBACK_PATCHES:
                self.assertNotIn(old, patched)
                self.assertIn(new, patched)
            self.assertIn('server.listen(port, "127.0.0.1")', patched)
            self.assertIn('.listen(12470, "127.0.0.1")', patched)
            # A second run leaves the file alone (idempotent).
            self.assertTrue(film_service._patch_streaming_server_loopback(directory))
            self.assertEqual(
                patched, (directory / "server.js").read_text(encoding="utf-8")
            )

    def test_an_unexpected_server_js_is_left_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "server.js").write_text(
                "console.log('other');", encoding="utf-8"
            )

            self.assertFalse(
                film_service._patch_streaming_server_loopback(directory)
            )
            self.assertEqual(
                (directory / "server.js").read_text(encoding="utf-8"),
                "console.log('other');",
            )

    def test_the_environment_disables_https_and_casting(self) -> None:
        with (
            mock.patch.object(film_service, "stremio_desktop_dir", return_value=None),
            mock.patch.object(
                film_service, "_streaming_ffmpeg_complete", return_value=False
            ),
        ):
            environment = film_service._streaming_environment()

        self.assertEqual(environment["NO_HTTPS_SERVER"], "1")
        self.assertEqual(environment["CASTING_DISABLED"], "1")


class CometWindowsPatchTests(unittest.TestCase):
    """mediaflow-proxy imports fcntl, which does not exist on Windows."""

    def _cache_file(self, folder: str) -> Path:
        path = (
            Path(folder)
            / "comet"
            / ".venv"
            / "Lib"
            / "site-packages"
            / "mediaflow_proxy"
            / "utils"
            / "cache_utils.py"
        )
        path.parent.mkdir(parents=True)
        path.write_text(
            "import asyncio\nimport fcntl\nimport hashlib\n", encoding="utf-8"
        )
        return path

    def test_windows_gets_a_fcntl_fallback_before_comet_imports_it(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "comet"
            cache = self._cache_file(folder)

            with mock.patch.object(film_service.os, "name", "nt"):
                self.assertTrue(film_service._patch_comet_mediaflow_fcntl(directory))
                patched = cache.read_text(encoding="utf-8")
                self.assertIn("except ImportError", patched)
                self.assertIn("class _NoLockFcntl", patched)
                self.assertIn("import hashlib", patched)
                self.assertFalse(film_service._patch_comet_mediaflow_fcntl(directory))

            self.assertEqual(cache.read_text(encoding="utf-8"), patched)

    def test_other_systems_leave_the_package_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "comet"
            cache = self._cache_file(folder)
            original = cache.read_text(encoding="utf-8")

            with mock.patch.object(film_service.os, "name", "posix"):
                self.assertFalse(film_service._patch_comet_mediaflow_fcntl(directory))

            self.assertEqual(cache.read_text(encoding="utf-8"), original)

    def test_starting_comet_patches_the_environment_on_windows(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "comet"
            (directory / ".venv" / "Scripts").mkdir(parents=True)
            (directory / ".venv" / "Scripts" / "python.exe").write_bytes(b"exe")
            (directory / ".env").write_text("", encoding="utf-8")
            cache = self._cache_file(folder)

            with (
                mock.patch.object(film_service.os, "name", "nt"),
                mock.patch.object(film_service, "comet_dir", return_value=directory),
                mock.patch.object(film_service, "_comet_processes", return_value=[]),
                mock.patch.object(film_service, "_spawn"),
            ):
                error = film_service._start_comet(running=False)

            self.assertIsNone(error)
            self.assertIn("except ImportError", cache.read_text(encoding="utf-8"))


class CometInstallTests(unittest.TestCase):
    """The installed edition installs Comet into its writable data folder."""

    def _archive(self, path: Path) -> None:
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("comet-main/comet/main.py", "print('comet')\n")
            bundle.writestr(
                "comet-main/pyproject.toml", "[project]\nname='comet'\n"
            )
            bundle.writestr(
                "comet-main/.env-sample",
                "DATABASE_READ_REPLICA_URLS=\nSCRAPE_TORRENTIO=False\n"
                "SCRAPE_ZILEAN=False\nSCRAPE_STREMTHRU=False\n",
            )

    def test_a_frozen_edition_installs_comet_when_missing(self) -> None:
        with (
            mock.patch.object(film_service, "IS_FROZEN", True),
            mock.patch.object(film_service, "responds", return_value=False),
            mock.patch.object(film_service, "comet_dir", return_value=None),
            mock.patch.object(film_service, "_queue_comet_install") as queue,
        ):
            error = film_service._start_comet()

        queue.assert_called_once_with()
        self.assertIn("being installed", error or "")

    def test_the_installer_downloads_comet_and_builds_its_environment(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive_source = root / "comet.zip"
            self._archive(archive_source)
            payload = archive_source.read_bytes()
            target = root / "data" / "films" / "comet"

            class FakeResponse:
                headers = {"Content-Length": str(len(payload))}

                def __init__(self) -> None:
                    self.stream = io.BytesIO(payload)

                def read(self, size: int = -1) -> bytes:
                    return self.stream.read(size)

                def __enter__(self) -> "FakeResponse":
                    return self

                def __exit__(self, *args) -> None:
                    return None

            def fake_sync(uv: Path, directory: Path) -> str | None:
                self.assertEqual(uv, root / "uv.exe")
                python = directory / ".venv" / "Scripts" / "python.exe"
                python.parent.mkdir(parents=True)
                python.write_bytes(b"exe")
                return None

            with (
                mock.patch.object(film_service, "comet_dir", return_value=None),
                mock.patch.object(
                    film_service, "comet_install_dir", return_value=target
                ),
                mock.patch.object(
                    film_service.urllib.request,
                    "urlopen",
                    return_value=FakeResponse(),
                ),
                mock.patch.object(
                    film_service,
                    "_ensure_uv_binary",
                    return_value=(root / "uv.exe", None),
                ),
                mock.patch.object(
                    film_service, "_sync_comet_environment", side_effect=fake_sync
                ) as sync,
                mock.patch.object(
                    film_service,
                    "_COMET_INSTALL",
                    {"active": False, "percent": 0, "stage": "", "error": ""},
                ),
            ):
                error = film_service.install_comet_runtime()
                status = film_service.comet_install_status()

            self.assertIsNone(error)
            self.assertTrue((target / "comet" / "main.py").is_file())
            self.assertTrue((target / ".env").is_file())
            env = (target / ".env").read_text(encoding="utf-8")
            self.assertIn("DATABASE_READ_REPLICA_URLS=[]", env)
            sync.assert_called_once()
            self.assertTrue((target / ".venv" / "Scripts" / "python.exe").is_file())
            self.assertEqual(status["percent"], 100)
            self.assertEqual(status["stage"], "Ready")
            self.assertFalse(status["installing"])

    def test_a_finished_install_starts_comet(self) -> None:
        state = {"active": True, "percent": 100, "stage": "Ready", "error": ""}
        with (
            mock.patch.object(film_service, "install_comet_runtime", return_value=None),
            mock.patch.object(film_service, "_start_comet") as start,
            mock.patch.object(film_service, "_COMET_INSTALL", state),
        ):
            film_service._install_comet_worker()

        start.assert_called_once_with(running=False)
        self.assertFalse(state["active"])
        self.assertEqual(state["error"], "")

    def test_a_failed_install_is_reported_in_the_status(self) -> None:
        state = {"active": True, "percent": 10, "stage": "", "error": ""}
        with (
            mock.patch.object(
                film_service, "install_comet_runtime", return_value="network down"
            ),
            mock.patch.object(film_service, "_start_comet") as start,
            mock.patch.object(film_service, "_COMET_INSTALL", state),
        ):
            film_service._install_comet_worker()
            status = film_service.comet_install_status()

        start.assert_not_called()
        self.assertFalse(status["installing"])
        self.assertEqual(status["error"], "network down")

    def test_status_shows_comet_install_progress_and_availability(self) -> None:
        state = {
            "active": True,
            "percent": 48,
            "stage": "Installing Comet dependencies",
            "error": "",
        }
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "package.json").write_text("{}", encoding="utf-8")
            (directory / "build").mkdir()
            (directory / "build" / "index.html").write_text("", encoding="utf-8")
            with (
                mock.patch.object(
                    film_service, "stremio_web_dir", return_value=directory
                ),
                mock.patch.object(film_service, "_central_mode", return_value=True),
                mock.patch.object(
                    film_service, "_probe_all", return_value=(True, False, True, True)
                ),
                mock.patch.object(film_service, "comet_dir", return_value=None),
                mock.patch.object(film_service, "IS_FROZEN", True),
                mock.patch.object(film_service, "_COMET_INSTALL", state),
            ):
                data = film_service.status()

        comet = data["services"]["comet"]
        self.assertFalse(comet["available"])
        self.assertTrue(comet["auto_install"])
        self.assertTrue(comet["install"]["installing"])
        self.assertEqual(comet["install"]["percent"], 48)
        self.assertEqual(
            comet["install"]["stage"], "Installing Comet dependencies"
        )

    def test_comet_dir_finds_the_copy_in_the_data_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "data"
            checkout = data / "films" / "comet"
            (checkout / "comet").mkdir(parents=True)
            (checkout / "comet" / "main.py").write_text("", encoding="utf-8")
            with (
                mock.patch.object(film_service, "_env_directory", return_value=None),
                mock.patch.object(film_service, "BASE_DIR", data),
                mock.patch.object(film_service, "SOURCE_DIR", root / "source"),
            ):
                self.assertEqual(film_service.comet_dir(), checkout)


if __name__ == "__main__":
    unittest.main()
