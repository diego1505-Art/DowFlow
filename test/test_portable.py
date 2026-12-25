import io
import json
import os
import shutil
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import bootstrap
import build_export
import config


class PortableConfigurationTests(unittest.TestCase):
    def test_dependency_setup_transitions_from_loading_to_ready(self):
        class DeferredThread:
            def __init__(self, target, **kwargs):
                self.target = target

            def start(self):
                return None

            def is_alive(self):
                return False

        progress = {"status": "pending", "percent": 0, "stage": "Waiting", "error": None}
        with patch.object(bootstrap, "IS_FROZEN", True), patch.object(
            bootstrap, "_DEPENDENCY_THREAD", None
        ), patch.object(bootstrap, "_PROGRESS", progress), patch.object(
            bootstrap.threading, "Thread", DeferredThread
        ), patch.object(
            bootstrap,
            "ensure_external_dependencies",
            side_effect=lambda callback: callback(80, "Updating Chromium"),
        ), patch("utils.clear_ffmpeg_cache"):
            worker = bootstrap.start_dependency_setup()
            self.assertEqual(bootstrap.dependency_progress()["status"], "loading")
            worker.target()
            final_progress = bootstrap.dependency_progress()

        self.assertEqual(final_progress["status"], "ready")
        self.assertEqual(final_progress["percent"], 100)

    def test_frozen_bin_folder_is_inside_the_saved_media_root(self):
        media_root = Path("D:/media")
        with patch.object(config, "IS_FROZEN", True), patch.object(
            config, "BASE_DIR", media_root
        ):
            self.assertEqual(config.get_bin_folder(), media_root / "bin")

        with patch.object(config, "IS_FROZEN", False):
            self.assertEqual(config.get_bin_folder(), config.BIN_FOLDER)

    def test_installed_layout_shares_data_between_menu_and_submenus(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = Path(temporary) / "DowFlow"
            data = install / "data"
            data.mkdir(parents=True)
            menu_exe = install / "menu"
            video_exe = install / "submenus" / "video"
            menu_exe.mkdir()
            video_exe.mkdir(parents=True)

            self.assertEqual(config.find_installed_data_root(menu_exe), data.resolve())
            self.assertEqual(config.find_installed_data_root(video_exe), data.resolve())

    def test_music_backend_finds_the_shared_data_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = Path(temporary) / "DowFlow"
            backend = install / "submenus" / "music" / "resources" / "backend"
            (install / "data").mkdir(parents=True)
            backend.mkdir(parents=True)

            self.assertEqual(
                config.find_installed_data_root(backend), (install / "data").resolve()
            )

    def test_frozen_install_prefers_the_shared_tools_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_root = Path(temporary) / "DowFlow" / "data"
            (data_root / "tools").mkdir(parents=True)

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "BASE_DIR", data_root
            ):
                self.assertEqual(config.get_bin_folder(), data_root / "tools")
                self.assertEqual(
                    config.get_chromium_folder(), data_root / "tools" / "chromium"
                )

    def test_bundled_tools_skip_runtime_downloads(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / "tools"
            tools.mkdir()
            (tools / ".tools.ready").write_text("{}", encoding="utf-8")
            (tools / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (tools / "ffprobe.exe").write_bytes(b"ffprobe")
            (tools / "node.exe").write_bytes(b"node")
            chromium = tools / "chromium" / "chromium-1254" / "chrome.exe"
            chromium.parent.mkdir(parents=True)
            chromium.write_bytes(b"chrome")
            progress = []

            with patch.object(bootstrap, "IS_FROZEN", True), patch.object(
                bootstrap, "get_bin_folder", return_value=tools
            ), patch.object(
                bootstrap, "get_download_path", return_value=root
            ), patch.object(bootstrap, "configure_runtime_paths"), patch.object(
                bootstrap, "_stremio_service_ready", return_value=True
            ), patch.object(
                bootstrap, "_read_url"
            ) as read_url:
                bootstrap.ensure_external_dependencies(
                    lambda percent, stage, **kwargs: progress.append((percent, stage))
                )

            read_url.assert_not_called()
            self.assertEqual(progress[-1], (100, "Media tools ready"))

    def test_first_frozen_launch_creates_the_download_folder_without_prompting(self):
        import folder_picker
        import launcher

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "Downloads"
            with patch.object(launcher.sys, "frozen", True, create=True), patch.object(
                config, "get_download_path", return_value=folder
            ), patch.object(config, "configure_runtime_paths") as configure, patch.object(
                folder_picker, "select_download_folder"
            ) as picker:
                self.assertTrue(launcher._ensure_portable_download_folder())

            self.assertTrue(folder.is_dir())
            picker.assert_not_called()
            configure.assert_called_once_with(folder)

    def test_missing_download_folder_is_recreated_without_prompting(self):
        import folder_picker
        import launcher

        with tempfile.TemporaryDirectory() as temporary:
            missing_root = Path(temporary) / "gone"
            with patch.object(launcher.sys, "frozen", True, create=True), patch.object(
                config, "get_download_path", return_value=missing_root
            ), patch.object(config, "configure_runtime_paths"), patch.object(
                folder_picker, "select_download_folder"
            ) as picker:
                self.assertTrue(launcher._ensure_portable_download_folder())

            self.assertTrue(missing_root.is_dir())
            picker.assert_not_called()

    def test_frozen_mode_defaults_to_the_windows_downloads_folder(self):
        with patch.object(config, "IS_FROZEN", True), patch.object(
            config, "_saved_download_path", return_value=None
        ):
            expected = config.DOWNLOAD_FOLDER / config.DOWNLOAD_SUBFOLDER
            self.assertEqual(config.get_download_path(required=False), expected)
            self.assertEqual(config.get_download_path(), expected)

    def test_selected_folder_is_saved_without_copying_bundled_media(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app_dir = root / "app"
            selected = root / "media"
            app_dir.mkdir()
            selected.mkdir()
            bundled_music = app_dir / "music"
            bundled_music.mkdir()
            (bundled_music / "seed.mp3").write_bytes(b"audio")
            config_file = app_dir / "config.json"
            selected_config = selected / "config.json"

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "BASE_DIR", app_dir
            ), patch.object(config, "CONFIG_FILE", config_file):
                media = (selected / config.DOWNLOAD_SUBFOLDER).resolve()
                self.assertEqual(config.set_download_path(selected), media)
                self.assertEqual(config.get_download_path(), media)

            self.assertEqual(
                json.loads(config_file.read_text(encoding="utf-8"))["download_path"],
                str(selected.resolve()),
            )
            self.assertFalse(selected_config.exists())
            self.assertTrue((app_dir / "bin").is_dir())
            self.assertEqual(
                [path.name for path in selected.iterdir()],
                [config.DOWNLOAD_SUBFOLDER],
            )

    def test_source_folder_selection_keeps_data_in_the_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            selected = root / "media"
            project.mkdir()
            selected.mkdir()

            with patch.object(config, "IS_FROZEN", False), patch.object(
                config, "ELECTRON_SHELL", False
            ), patch.object(config, "BASE_DIR", project), patch.object(
                config, "CONFIG_FILE", project / "config.json"
            ), patch.object(config, "BIN_FOLDER", project / "bin"):
                media = (selected / config.DOWNLOAD_SUBFOLDER).resolve()
                config.set_download_path(selected)
                self.assertEqual(config.get_download_path(), media)

            self.assertTrue((project / "config.json").is_file())
            self.assertTrue((project / "bin").is_dir())
            self.assertEqual(
                [path.name for path in selected.iterdir()],
                [config.DOWNLOAD_SUBFOLDER],
            )

    def test_a_frozen_build_never_writes_its_data_into_the_download_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app_dir = root / "app"
            downloads = root / "Downloads"
            app_dir.mkdir()
            downloads.mkdir()

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "ELECTRON_SHELL", False
            ), patch.object(config, "BASE_DIR", app_dir), patch.object(
                config, "CONFIG_FILE", app_dir / "config.json"
            ), patch.object(config, "BIN_FOLDER", app_dir / "bin"):
                config.set_download_path(downloads)

            self.assertTrue((app_dir / "config.json").is_file())
            self.assertTrue((app_dir / "bin").is_dir())
            self.assertEqual(
                [path.name for path in downloads.iterdir()],
                [config.DOWNLOAD_SUBFOLDER],
            )

    def test_the_dowflow_download_folder_is_recreated_and_other_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            config_file = project / "config.json"

            with patch.object(config, "IS_FROZEN", False), patch.object(
                config, "ELECTRON_SHELL", False
            ), patch.object(config, "BASE_DIR", project), patch.object(
                config, "CONFIG_FILE", config_file
            ), patch.object(config, "BIN_FOLDER", project / "bin"):
                media = (root / config.DOWNLOAD_SUBFOLDER).resolve()
                self.assertEqual(config.set_download_path(root), media)
                (root / "other-file.txt").write_text("keep", encoding="utf-8")

                # The user deletes DowFlow's folder: the next access recreates
                # it and the unrelated files in the root stay as they are.
                shutil.rmtree(media)
                self.assertEqual(config.get_download_path(), media)

                # Picking DowFlow's own folder must not nest another one.
                self.assertEqual(config.set_download_path(media), media)
                self.assertEqual(config.get_download_path(), media)

            self.assertTrue(media.is_dir())
            self.assertEqual((root / "other-file.txt").read_text(encoding="utf-8"), "keep")
            self.assertEqual(
                sorted(path.name for path in root.iterdir() if path.is_file()),
                ["other-file.txt"],
            )

    def test_the_local_thumbnail_route_serves_a_sidecar_cover(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "song.mp3").write_bytes(b"audio")
            (folder / "song.jpg").write_bytes(b"cover")

            with patch.object(app_module, "_download_folder", return_value=folder):
                response = app_module.app.test_client().get(
                    "/api/local-thumbnail/song.mp3"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, b"cover")
                response.close()

    def test_the_local_thumbnail_route_finds_a_cover_in_the_root(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "dowflow-download"
            folder.mkdir()
            (root / "old-song.mp3").write_bytes(b"audio")
            (root / "old-song.jpg").write_bytes(b"root-cover")

            with patch.object(app_module, "_download_folder", return_value=folder):
                response = app_module.app.test_client().get(
                    "/api/local-thumbnail/old-song.mp3"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, b"root-cover")
                response.close()

    def test_the_local_thumbnail_route_refuses_a_path_outside_the_folder(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "media"
            folder.mkdir()
            outside = Path(temporary) / "secret.mp4"
            outside.write_bytes(b"secret")

            with patch.object(app_module, "_download_folder", return_value=folder):
                response = app_module.app.test_client().get(
                    "/api/local-thumbnail/../secret.mp4"
                )

            self.assertEqual(response.status_code, 404)

    def test_an_unpacked_build_keeps_data_in_the_local_app_data_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable_dir = root / "out" / "DowFlow-Music"
            executable_dir.mkdir(parents=True)
            local_app_data = root / "LocalAppData"

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "EXECUTABLE_DIR", executable_dir
            ), patch.dict(os.environ, {"LOCALAPPDATA": str(local_app_data)}):
                data_root = config._initial_data_root()

            self.assertEqual(data_root.resolve(), (local_app_data / "DowFlow" / "data").resolve())
            self.assertTrue(data_root.is_dir())

    def test_unpacked_edition_with_staged_tools_uses_its_own_data_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            edition = Path(temporary) / "build" / "out" / "DowFlow-Video"
            tools = edition / "data" / "tools"
            tools.mkdir(parents=True)
            (tools / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (tools / "ffprobe.exe").write_bytes(b"ffprobe")

            self.assertEqual(
                config.find_installed_data_root(edition), (edition / "data").resolve()
            )

    def test_legacy_tool_folders_are_still_discovered(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / "tools"
            legacy_ffmpeg = tools / "ffmpeg"
            legacy_node = tools / "node"
            legacy_ffmpeg.mkdir(parents=True)
            legacy_node.mkdir()
            (legacy_ffmpeg / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (legacy_ffmpeg / "ffprobe.exe").write_bytes(b"ffprobe")
            (legacy_node / "node.exe").write_bytes(b"node")

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "BASE_DIR", root
            ), patch.dict(os.environ, {"PATH": ""}):
                self.assertEqual(config.get_ffmpeg_binary_folder(), legacy_ffmpeg)
                self.assertEqual(config.get_node_binary(), legacy_node / "node.exe")
                config.configure_runtime_paths()
                self.assertIn(str(legacy_node), os.environ["PATH"])
                self.assertEqual(
                    os.environ["PLAYWRIGHT_NODEJS_PATH"], str(legacy_node / "node.exe")
                )

    def test_portable_data_extraction_never_overwrites_existing_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = root / "bundle" / "portable_data"
            app_dir = root / "app"
            bundle.mkdir(parents=True)
            (bundle / "browser_profile").mkdir()
            (bundle / "dowflow.db").write_bytes(b"bundled-db")
            (bundle / "config.json").write_text(
                json.dumps({"download_path": ""}), encoding="utf-8"
            )
            (bundle / "browser_profile" / "profile.dat").write_bytes(b"profile")
            app_dir.mkdir()
            (app_dir / "dowflow.db").write_bytes(b"user-db")
            media_root = root / "media"
            media_root.mkdir()
            (app_dir / "config.json").write_text(
                json.dumps({"download_path": str(media_root)}), encoding="utf-8"
            )

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "BUNDLE_DIR", bundle.parent
            ), patch.object(config, "BASE_DIR", app_dir), patch.object(
                config, "CONFIG_FILE", app_dir / "config.json"
            ), patch.dict(os.environ, {"PATH": ""}):
                config.initialize_portable_data()
                self.assertEqual(
                    os.environ["PLAYWRIGHT_BROWSERS_PATH"],
                    str(app_dir / "bin" / "ms-playwright"),
                )

            self.assertEqual((app_dir / "dowflow.db").read_bytes(), b"user-db")
            self.assertEqual(
                json.loads((app_dir / "config.json").read_text(encoding="utf-8")),
                {"download_path": str(media_root)},
            )
            self.assertEqual(
                (app_dir / "browser_profile" / "profile.dat").read_bytes(), b"profile"
            )
            self.assertFalse((app_dir / "bin").exists())

    def test_portable_config_is_extracted_only_when_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            portable_data = root / "bundle" / "portable_data"
            portable_data.mkdir(parents=True)
            (portable_data / "config.json").write_text(
                json.dumps({"download_path": ""}), encoding="utf-8"
            )
            app_dir = root / "app"
            app_dir.mkdir()
            config_file = app_dir / "config.json"

            with patch.object(config, "IS_FROZEN", True), patch.object(
                config, "BUNDLE_DIR", portable_data.parent
            ), patch.object(config, "BASE_DIR", app_dir), patch.object(
                config, "CONFIG_FILE", config_file
            ):
                config.initialize_portable_data()
                self.assertEqual(
                    json.loads(config_file.read_text(encoding="utf-8")),
                    {"download_path": ""},
                )
                config_file.write_text(
                    json.dumps({"download_path": "C:/user-media"}), encoding="utf-8"
                )
                config.initialize_portable_data()

            self.assertEqual(
                json.loads(config_file.read_text(encoding="utf-8")),
                {"download_path": "C:/user-media"},
            )

    def test_ffmpeg_bootstrap_keeps_runtime_dlls_in_bin(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_buffer = io.BytesIO()
            with zipfile.ZipFile(archive_buffer, "w") as archive:
                archive.writestr("ffmpeg-build/bin/ffmpeg.exe", b"ffmpeg")
                archive.writestr("ffmpeg-build/bin/ffprobe.exe", b"ffprobe")
                archive.writestr("ffmpeg-build/bin/avcodec-1.dll", b"runtime")
                archive.writestr("ffmpeg-build/LICENSE.txt", b"license")
            archive_bytes = archive_buffer.getvalue()
            bin_dir = Path(temporary) / "bin"
            bin_dir.mkdir()

            def fake_read_url(url, destination=None, progress_callback=None):
                if destination is None:
                    return b"f" * 64
                destination.write_bytes(archive_bytes)
                if progress_callback is not None:
                    progress_callback(100)
                return b""

            with patch.object(bootstrap, "get_bin_folder", return_value=bin_dir), patch.object(
                bootstrap, "_read_url", side_effect=fake_read_url
            ), patch.object(bootstrap, "_sha256", return_value="f" * 64):
                bootstrap._install_ffmpeg()

            self.assertEqual((bin_dir / "ffmpeg.exe").read_bytes(), b"ffmpeg")
            self.assertEqual((bin_dir / "ffprobe.exe").read_bytes(), b"ffprobe")
            self.assertEqual((bin_dir / "avcodec-1.dll").read_bytes(), b"runtime")
            self.assertFalse((bin_dir / "LICENSE.txt").exists())

    def test_external_dependency_check_uses_media_root_bin_and_reports_progress(self):
        with tempfile.TemporaryDirectory() as temporary:
            media_root = Path(temporary) / "media"
            bin_dir = media_root / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (bin_dir / "ffprobe.exe").write_bytes(b"ffprobe")
            (bin_dir / ".ffmpeg.sha256").write_text("a" * 64, encoding="ascii")
            progress = []

            with patch.object(bootstrap, "get_download_path", return_value=media_root), patch.object(
                bootstrap, "get_bin_folder", return_value=bin_dir
            ), patch.object(bootstrap, "configure_runtime_paths", return_value=bin_dir) as configure, patch.object(
                bootstrap, "_read_url", return_value=("a" * 64).encode("ascii")
            ), patch.object(
                bootstrap, "_install_playwright_node"
            ), patch.object(
                bootstrap, "_install_chromium"
            ) as install_chromium, patch.object(
                bootstrap, "_ensure_stremio_service"
            ) as ensure_stremio:
                bootstrap.ensure_external_dependencies(
                    lambda percent, stage, **kwargs: progress.append((percent, stage))
                )

            configure.assert_called_once_with(media_root)
            install_chromium.assert_called_once_with(bin_dir / "ms-playwright", unittest.mock.ANY)
            ensure_stremio.assert_called_once()
            self.assertEqual(progress[-1], (100, "Ready"))

    def test_music_edition_never_starts_media_tool_downloads(self):
        progress = {"status": "pending", "percent": 0, "stage": "Waiting", "error": None}
        with patch.object(bootstrap, "IS_FROZEN", True), patch.object(
            bootstrap, "get_app_scope", return_value="music"
        ), patch.object(bootstrap, "_PROGRESS", progress), patch.object(
            bootstrap, "ensure_external_dependencies"
        ) as ensure:
            self.assertIsNone(bootstrap.start_dependency_setup())

        ensure.assert_not_called()
        self.assertEqual(progress["status"], "ready")
        self.assertIn("not required", progress["stage"])

    def test_stremio_streaming_server_is_installed_without_asking(self):
        progress = []
        order = []

        def fake_install(report=None):
            order.append("install")
            if report is not None:
                report(50, 100)
            return None

        with patch.object(bootstrap, "get_app_scope", return_value="film"), patch.object(
            bootstrap, "_stremio_service_ready", return_value=False
        ), patch(
            "film_service.install_streaming_server", side_effect=fake_install
        ) as install:
            bootstrap._ensure_stremio_service(
                lambda percent, stage: progress.append((percent, stage))
            )

        install.assert_called_once()
        self.assertEqual(order, ["install"])
        self.assertIn((94, "Installing Stremio Streaming Server"), progress)

    def test_stremio_streaming_server_is_skipped_for_the_video_edition(self):
        with patch.object(
            bootstrap, "get_app_scope", return_value="video"
        ), patch("film_service.install_streaming_server") as install:
            bootstrap._ensure_stremio_service()

        install.assert_not_called()

    def test_film_edition_starts_media_tool_setup(self):
        progress = {"status": "pending", "percent": 0, "stage": "Waiting", "error": None}
        with patch.object(bootstrap, "IS_FROZEN", True), patch.object(
            bootstrap, "get_app_scope", return_value="film"
        ), patch.object(bootstrap, "_PROGRESS", progress), patch.object(
            bootstrap, "_DEPENDENCY_THREAD", None
        ), patch.object(
            bootstrap, "ensure_external_dependencies"
        ) as ensure:
            thread = bootstrap.start_dependency_setup()
            self.assertIsNotNone(thread)
            thread.join(timeout=2)

        ensure.assert_called_once()
        self.assertEqual(progress["status"], "ready")

    def test_legacy_node_runtime_is_reused_without_downloading_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary) / "tools"
            legacy_node = tools / "node" / "node.exe"
            legacy_node.parent.mkdir(parents=True)
            legacy_node.write_bytes(b"node")

            with patch.object(bootstrap, "_read_url") as read_url, patch.dict(
                os.environ, {"PLAYWRIGHT_NODEJS_PATH": ""}
            ):
                bootstrap._install_playwright_node(tools)
                self.assertEqual(
                    os.environ["PLAYWRIGHT_NODEJS_PATH"], str(legacy_node)
                )

            read_url.assert_not_called()

    def test_offline_upgrade_keeps_local_ffmpeg_and_repairs_missing_tools(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / "tools"
            tools.mkdir()
            (tools / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (tools / "ffprobe.exe").write_bytes(b"ffprobe")

            with patch.object(bootstrap, "get_download_path", return_value=root), patch.object(
                bootstrap, "get_bin_folder", return_value=tools
            ), patch.object(bootstrap, "configure_runtime_paths"), patch.object(
                bootstrap, "_read_url", side_effect=OSError("offline")
            ), patch.object(
                bootstrap, "_install_playwright_node"
            ) as install_node, patch.object(
                bootstrap, "_install_chromium"
            ) as install_chromium, patch.object(
                bootstrap, "_ensure_stremio_service"
            ):
                bootstrap.ensure_external_dependencies()

            install_node.assert_called_once()
            install_chromium.assert_called_once()
            self.assertTrue((tools / "ffmpeg.exe").is_file())


class LocalVideoApiTests(unittest.TestCase):
    def test_dependency_progress_endpoint_is_ready_in_source_mode(self):
        import app as app_module

        with patch.object(app_module, "IS_FROZEN", False):
            response = app_module.app.test_client().get("/api/dependencies/progress")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ready")

    def test_application_status_includes_source_build_id(self):
        import app as app_module

        response = app_module.app.test_client().get("/api/status")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["build_id"], app_module._APP_BUILD_ID)

    def test_dependency_progress_endpoint_reports_portable_bootstrap(self):
        import app as app_module

        expected = {
            "status": "loading",
            "percent": 72,
            "stage": "Updating Chromium",
            "error": None,
        }
        with patch.object(app_module, "IS_FROZEN", True), patch(
            "bootstrap.dependency_progress", return_value=expected
        ):
            response = app_module.app.test_client().get("/api/dependencies/progress")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), expected)

    def test_download_folder_status_never_forces_a_choice(self):
        import app as app_module

        missing_root = Path("Z:/disconnected-media")
        with patch.object(app_module, "get_download_path", return_value=missing_root), patch.object(
            app_module, "has_configured_download_path", return_value=True
        ):
            with patch.object(app_module, "IS_FROZEN", False):
                source_status = app_module.app.test_client().get("/api/download-folder").get_json()
            with patch.object(app_module, "IS_FROZEN", True):
                portable_status = app_module.app.test_client().get("/api/download-folder").get_json()

        self.assertFalse(source_status["required"])
        self.assertFalse(portable_status["required"])

    def test_menu_shows_dependency_loader_only_in_frozen_mode(self):
        import app as app_module

        client = app_module.app.test_client()
        source_response = client.get("/")
        with patch.object(app_module, "IS_FROZEN", True):
            portable_response = client.get("/")

        self.assertNotIn(b"dependencyLoading", source_response.data)
        self.assertIn(b"dependencyLoading", portable_response.data)
        self.assertIn(b"dependencies-loading.js", portable_response.data)

    def test_video_page_reports_dependency_setup_in_frozen_mode(self):
        import app as app_module

        client = app_module.app.test_client()
        source_response = client.get("/video")
        with patch.object(app_module, "IS_FROZEN", True), patch.object(
            app_module, "APP_SCOPE", "video"
        ):
            portable_response = client.get("/video")

        self.assertNotIn(b"dependencyLoading", source_response.data)
        self.assertIn(b"dependencyLoading", portable_response.data)
        self.assertIn(b"dependencies-loading.js", portable_response.data)
        self.assertIn(b"dependencies-loading.css", portable_response.data)

    def test_only_the_menu_edition_shows_a_back_to_menu_button(self):
        import app as app_module

        client = app_module.app.test_client()
        menu = client.get("/video")
        self.assertEqual(menu.status_code, 200)
        self.assertIn('href="/">← Menu</a>'.encode(), menu.data)
        with patch.object(app_module, "IS_FROZEN", True), patch.object(
            app_module, "APP_SCOPE", "video"
        ):
            scoped = client.get("/video")

        self.assertEqual(scoped.status_code, 200)
        self.assertNotIn("← Menu".encode(), scoped.data)

    def test_limited_install_root_data_is_recognised(self):
        from config import find_installed_data_root

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "DowFlow-Limitee"
            data = root / "data"
            (root / "menu").mkdir(parents=True)
            data.mkdir()
            (data / ".dowflow-data").write_text("1", encoding="utf-8")

            self.assertEqual(find_installed_data_root(root / "menu"), data.resolve())

    def test_the_folder_setting_lives_in_the_menu_settings_page(self):
        import app as app_module

        client = app_module.app.test_client()
        menu_response = client.get("/")
        video_response = client.get("/video")
        settings_response = client.get("/settings")

        self.assertEqual(menu_response.status_code, 200)
        self.assertIn(b'href="/stats"', menu_response.data)
        self.assertIn(b'href="/settings"', menu_response.data)
        self.assertNotIn(b"downloadFolderDialog", menu_response.data)

        self.assertEqual(video_response.status_code, 200)
        # The root folder control moved to the menu Settings page; Video no
        # longer shows its own folder menu or path.
        self.assertNotIn(b"chooseDownloadFolder", video_response.data)
        self.assertNotIn(b"folderMenuToggle", video_response.data)
        self.assertNotIn(b"downloadFolderPath", video_response.data)
        self.assertNotIn(b"chooseDownloadedVideo", video_response.data)

        self.assertEqual(settings_response.status_code, 200)
        settings = settings_response.data
        self.assertIn(b"changeDownloadFolder", settings)
        self.assertIn(b"/api/download-folder/select", settings)
        self.assertIn(b"downloadRootPath", settings)
        self.assertIn(b"downloadFolderPath", settings)
        self.assertIn(b"dowflow-download", settings)

        # Music is the Liner desktop app: DowFlow has no Music HTML page any
        # more, and the menu starts the app instead.
        self.assertIn(b"data-open-music", menu_response.data)
        self.assertEqual(client.get("/music").status_code, 404)
        self.assertTrue(app_module._scope_allows_path("music", "/api/music/download"))
        self.assertTrue(app_module._scope_allows_path("video", "/settings"))
        self.assertFalse(app_module._scope_allows_path("music", "/video"))

        category_response = client.get("/film")
        self.assertEqual(category_response.status_code, 200)

    def test_scoped_app_hides_pages_outside_its_build(self):
        import app as app_module

        with patch.object(app_module, "IS_FROZEN", True), patch.object(
            app_module, "APP_SCOPE", "video"
        ):
            client = app_module.app.test_client()
            self.assertEqual(client.get("/video").status_code, 200)
            self.assertEqual(client.get("/music").status_code, 404)

    def test_scoped_app_redirects_root_to_its_only_page(self):
        import app as app_module

        with patch.object(app_module, "IS_FROZEN", True), patch.object(
            app_module, "APP_SCOPE", "video"
        ):
            response = app_module.app.test_client().get("/", follow_redirects=False)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/video")

    def test_central_scoped_edition_still_opens_its_own_page(self):
        import app as app_module

        client = app_module.app.test_client()
        try:
            with patch.object(app_module, "IS_FROZEN", True), patch.object(
                app_module, "APP_SCOPE", "video"
            ):
                app_module.app.config["DOWFLOW_CENTRAL_MODE"] = True
                root = client.get("/", follow_redirects=False)
                page = client.get("/video")
                film = client.get("/film")
        finally:
            app_module.app.config.pop("DOWFLOW_CENTRAL_MODE", None)

        self.assertEqual(root.status_code, 302)
        self.assertEqual(root.headers["Location"], "/video")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("← Menu".encode(), page.data)
        self.assertEqual(film.status_code, 404)

    def test_central_film_edition_opens_the_film_page(self):
        import app as app_module

        client = app_module.app.test_client()
        try:
            with patch.object(app_module, "IS_FROZEN", True), patch.object(
                app_module, "APP_SCOPE", "film"
            ):
                app_module.app.config["DOWFLOW_CENTRAL_MODE"] = True
                root = client.get("/", follow_redirects=False)
                page = client.get("/film")
                video = client.get("/video")
        finally:
            app_module.app.config.pop("DOWFLOW_CENTRAL_MODE", None)

        self.assertEqual(root.status_code, 302)
        self.assertEqual(root.headers["Location"], "/film")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(video.status_code, 404)

    def test_central_music_edition_keeps_the_menu_for_liner(self):
        import app as app_module

        client = app_module.app.test_client()
        try:
            with patch.object(app_module, "IS_FROZEN", True), patch.object(
                app_module, "APP_SCOPE", "music"
            ):
                app_module.app.config["DOWFLOW_CENTRAL_MODE"] = True
                response = client.get("/")
        finally:
            app_module.app.config.pop("DOWFLOW_CENTRAL_MODE", None)

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"data-open-music", response.data)

    def test_export_name_is_safe_for_windows(self):
        self.assertEqual(build_export.sanitize_exe_name("My DowFlow.exe"), "My DowFlow")
        with self.assertRaises(ValueError):
            build_export.sanitize_exe_name("CON.exe")

    def test_build_helper_passes_scope_and_removes_temporary_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # The Music edition packages Liner instead of running PyInstaller,
            # so this test keeps a scoped backend edition (Films).
            expected = (
                root / "build" / "out" / "Films Edition" / "Films Edition.exe"
            )
            progress_events = []

            class FakeProcess:
                stdout = iter(
                    [
                        "INFO: Checking Analysis\n",
                        "INFO: Building Analysis\n",
                        "INFO: Processing standard module hook\n",
                        "INFO: Building PYZ\n",
                        "INFO: Building PKG\n",
                        "INFO: Building EXE\n",
                        "INFO: Build completed successfully.\n",
                    ]
                )

                def __init__(self, command, **kwargs):
                    self.command = command
                    self.kwargs = kwargs

                def wait(self):
                    self.assert_build_arguments()
                    expected.parent.mkdir(parents=True, exist_ok=True)
                    expected.write_bytes(b"exe")
                    return 0

                def assert_build_arguments(self):
                    self_unit.assertEqual(self.kwargs["env"]["DOWFLOW_BUILD_SCOPE"], "film")
                    self_unit.assertEqual(self.kwargs["env"]["DOWFLOW_BUILD_NAME"], "Films Edition")
                    self_unit.assertIn(
                        str((root / "build" / "dowflow.spec").resolve()), self.command
                    )
                    self_unit.assertIn("--distpath", self.command)
                    self_unit.assertNotIn("--clean", self.command)
                    profile = root / "build" / "app_scope.json"
                    self_unit.assertEqual(json.loads(profile.read_text(encoding="utf-8"))["scope"], "film")

            self_unit = self

            with (
                patch.object(build_export.subprocess, "Popen", FakeProcess),
                patch.object(build_export, "prepare_tools", return_value=None),
            ):
                result = build_export.build_executable(
                    "film",
                    "Films Edition.exe",
                    root,
                    progress_callback=progress_events.append,
                )

            self.assertEqual(result, expected.resolve())
            self.assertFalse((root / "build" / "app_scope.json").exists())
            self.assertEqual(progress_events[0]["percent"], 1)
            self.assertEqual(progress_events[-1]["percent"], 100)
            self.assertTrue(any(event["stage"] == "Compressing Python modules" for event in progress_events))

    def test_installer_compresses_each_edition_into_its_own_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            edition = build_export.EDITIONS["video"]
            source = root / "build" / "out" / edition["name"]
            source.mkdir(parents=True)
            (source / f"{edition['name']}.exe").write_bytes(b"exe")
            tools = root / "build" / "tools"
            tools.mkdir(parents=True)
            (tools / ".tools.ready").write_text("{}", encoding="utf-8")
            (root / "static").mkdir()
            (root / "static" / "dowflow.ico").write_bytes(b"icon")
            setup = root / "build-output" / f"{edition['setup']}.exe"
            captured = {}

            class FakeCompleted:
                returncode = 0
                stdout = "ok"
                stderr = ""

            def fake_run(command, **kwargs):
                captured["command"] = command
                output_dir = next(
                    item.split("=", 1)[1]
                    for item in command
                    if item.startswith("/DOutputDir=")
                )
                staged = Path(output_dir) / f"{edition['setup']}.exe"
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_bytes(b"setup")
                return FakeCompleted()

            with patch.object(build_export, "_find_iscc", return_value="iscc"), patch.object(
                build_export.subprocess, "run", side_effect=fake_run
            ):
                result = build_export.build_installer("video", root, output_dir=root / "build-output")

            self.assertEqual(result, setup.resolve())
            command = captured["command"]
            self.assertIn("/DDestDir=submenus\\video", command)
            self.assertIn("/DOutputBase=DowFlow-Video-Setup", command)
            self.assertIn("/DMediaTools=1", command)
            self.assertIn(str((root / "build" / "installer.iss").resolve()), command)
            self.assertTrue(
                any(item.startswith("/DSourceDir=") and edition["name"] in item for item in command)
            )

    def test_installer_reports_live_compression_progress(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            edition = build_export.EDITIONS["music"]
            # The Music edition installs the packaged Liner app, so the setup is
            # built from its win-unpacked folder and ships no media tools.
            source = build_export.liner_app_dir(root)
            source.mkdir(parents=True)
            (source / edition["app_exe"]).write_bytes(b"x" * (6 * 1024 * 1024))
            captured = {}
            # Music ships no media tools; the setup must compile without them.
            (root / "static").mkdir()
            (root / "static" / "dowflow.ico").write_bytes(b"icon")
            events = []

            class FakeCompleted:
                returncode = 0
                stdout = "ok"
                stderr = ""

            def fake_run(command, **kwargs):
                captured["command"] = command
                output_dir = next(
                    item.split("=", 1)[1]
                    for item in command
                    if item.startswith("/DOutputDir=")
                )
                staged = Path(output_dir) / f"{edition['setup']}.exe"
                staged.parent.mkdir(parents=True, exist_ok=True)
                for _ in range(5):
                    with staged.open("ab") as handle:
                        handle.write(b"setup" * (64 * 1024))
                    time.sleep(0.3)
                return FakeCompleted()

            with patch.object(build_export, "_find_iscc", return_value="iscc"), patch.object(
                build_export.subprocess, "run", side_effect=fake_run
            ):
                build_export.build_installer(
                    "music",
                    root,
                    output_dir=root / "build-output",
                    progress_callback=lambda percent, stage, eta: events.append(
                        (percent, stage, eta)
                    ),
                )

            self.assertTrue(events)
            self.assertIn("/DAppExe=dowflow-music.exe", captured["command"])
            self.assertTrue(
                any(
                    item.startswith("/DSourceDir=") and "win-unpacked" in item
                    for item in captured["command"]
                )
            )
            self.assertTrue(all(percent >= 90 for percent, _stage, _eta in events))
            self.assertTrue(any("MB/s" in stage for _percent, stage, _eta in events))
            self.assertTrue(any("MB" in stage and "/" in stage for _percent, stage, _eta in events))
            self.assertTrue(any(eta is not None for _percent, _stage, eta in events))
            stored = json.loads(
                (root / "build" / ".export_history.json").read_text(encoding="utf-8")
            )
            self.assertIn("music", stored["installer"])

    def test_folder_picker_route_saves_the_selected_path(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as temporary:
            selected = Path(temporary) / "media"
            with patch.object(app_module, "get_download_path", return_value=None), patch.object(
                app_module, "select_download_folder", return_value=str(selected)
            ) as picker, patch.object(
                app_module, "set_download_path", return_value=selected
            ) as save_path:
                response = app_module.app.test_client().post("/api/download-folder/select")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"success": True, "path": str(selected)})
            save_path.assert_called_once_with(str(selected))
            picker.assert_called_once_with(str(Path.home()))

    def test_local_video_endpoint_lists_media_relative_to_selected_folder(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            video = folder / "clip.mp4"
            video.write_bytes(b"video")
            nested_video = folder / "vacances" / "private.mp4"
            nested_video.parent.mkdir()
            nested_video.write_bytes(b"ignore")
            (folder / "notes.txt").write_text("ignore", encoding="utf-8")

            with patch.object(app_module, "_download_folder", return_value=folder):
                response = app_module.app.test_client().get("/api/local-videos")

            payload = response.get_json()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(payload["items"]), 1)
            self.assertEqual(payload["items"][0]["relative_path"], "clip.mp4")
            self.assertEqual(payload["items"][0]["file_url"], "/media/clip.mp4")

    def test_local_video_endpoint_does_not_create_a_missing_root(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as temporary:
            missing_root = Path(temporary) / "not-created"
            with patch.object(app_module, "get_download_path", return_value=missing_root):
                response = app_module.app.test_client().get("/api/local-videos")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["items"], [])
            self.assertFalse(missing_root.exists())


if __name__ == "__main__":
    unittest.main()
