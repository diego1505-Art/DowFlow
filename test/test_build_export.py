"""Tests for build_export: setup location, user-data stripping, Music bundling.

PyInstaller and Inno Setup are stubbed: these tests only assert how a build
prepares its folders, its command line and its output directory.
"""
from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import build_export


class TemplatePackagingTests(unittest.TestCase):
    """Every page an edition may open must ship its template."""

    RENDERED_PAGES = {
        "/video": "download.html",
        "/film": "film.html",
        "/anime": "coming_soon.html",
        "/stats": "stats.html",
        "/settings": "settings.html",
    }
    INCLUDES = {
        "menu.html": {"_dependency_loading.html"},
        "download.html": {"_dependency_loading.html"},
    }

    def _template_sets(self) -> dict[str, list[str]]:
        root = Path(__file__).resolve().parents[1]
        spec = ast.parse(
            (root / "build" / "dowflow.spec").read_text(encoding="utf-8")
        )
        for node in spec.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "template_sets"
                for target in node.targets
            ):
                return ast.literal_eval(node.value)
        self.fail("template_sets not found in build/dowflow.spec")

    def test_every_page_an_edition_exposes_ships_its_template(self) -> None:
        import app as app_module

        root = Path(__file__).resolve().parents[1]
        sets = self._template_sets()
        self.assertEqual(set(sets), build_export.EXPORT_SCOPES)
        all_templates = {path.name for path in (root / "templates").glob("*.html")}
        for scope, names in sets.items():
            for name in names:
                self.assertTrue((root / "templates" / name).is_file(), (scope, name))
            required: set[str] = set()
            if scope in {"all", "music"}:
                required.add("menu.html")
            for path, template in self.RENDERED_PAGES.items():
                if app_module._scope_allows_path(scope, path):
                    required.add(template)
            for template in list(required):
                required.update(self.INCLUDES.get(template, set()))
            self.assertTrue(
                required <= set(names),
                f"{scope} is missing {sorted(required - set(names))}",
            )
            if scope == "all":
                self.assertEqual(set(names), all_templates)


class SetupLocationTests(unittest.TestCase):
    def test_every_setup_lands_in_downloads(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder)
            downloads = profile / "Downloads"
            downloads.mkdir()
            with mock.patch.dict(
                build_export.os.environ, {"USERPROFILE": str(profile)}
            ):
                self.assertEqual(build_export.default_output_dir(), downloads)


class UserDataIsolationTests(unittest.TestCase):
    """No setup may carry the database, config or logs of this machine."""

    def test_strips_the_runtime_files_of_an_app_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            edition = Path(folder) / "DowFlow"
            edition.mkdir()
            (edition / "DowFlow.exe").write_text("exe", encoding="utf-8")
            (edition / "_internal").mkdir()
            (edition / "_internal" / "portable_data").mkdir()
            files = (
                "dowflow.db",
                "dowflow.db-wal",
                "dowflow.db-shm",
                "dowflow-reliability.db",
                "dowflow-sources.db",
                "config.json",
                "film-library.json",
                "film-ui.json",
                "dowflow_music_index.json",
                "youtube.com_cookies.txt",
            )
            folders = (
                "logs",
                "bin",
                "browser_profile",
                "portable_data",
                "music-profile",
                "backups",
            )
            for name in files:
                (edition / name).write_text("data", encoding="utf-8")
            for name in folders:
                (edition / name).mkdir()
                (edition / name / "inside.txt").write_text("data", encoding="utf-8")

            removed = build_export.strip_user_data(edition)

            self.assertEqual(sorted(removed), sorted((*files, *folders)))
            self.assertTrue((edition / "DowFlow.exe").is_file())
            self.assertTrue((edition / "_internal" / "portable_data").is_dir())
            for name in (*files, *folders):
                self.assertFalse((edition / name).exists(), name)

    def test_a_setup_built_from_a_used_folder_stays_clean(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "build" / "out" / "DowFlow-Video"
            output.mkdir(parents=True)
            (output / "dowflow.db").write_text("db", encoding="utf-8")
            (output / "logs").mkdir()

            class FakeProcess:
                stdout = iter(())

                def __init__(self, command, **kwargs) -> None:
                    (output / "DowFlow-Video.exe").write_text(
                        "exe", encoding="utf-8"
                    )

                def wait(self) -> int:
                    return 0

            with (
                mock.patch.object(build_export.subprocess, "Popen", FakeProcess),
                mock.patch.object(build_export, "prepare_tools", return_value=None),
                mock.patch.object(build_export, "build_installer") as installer,
            ):
                installer.return_value = root / "setup.exe"
                build_export.build_executable(
                    "video",
                    "DowFlow-Video",
                    project_root=root,
                    installer=True,
                )

            self.assertFalse((output / "dowflow.db").exists())
            self.assertFalse((output / "logs").exists())

    def test_staged_tools_survive_but_data_runtime_files_are_removed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "DowFlow-Video"
            data = output / "data"
            tools = data / "tools"
            tools.mkdir(parents=True)
            (tools / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (data / "config.json").write_text("{}", encoding="utf-8")
            (data / "dowflow.db").write_bytes(b"db")
            (data / "logs").mkdir()
            (data / "cookies").mkdir()

            removed = build_export.strip_user_data(output)

            self.assertTrue((tools / "ffmpeg.exe").is_file())
            self.assertFalse((data / "config.json").exists())
            self.assertFalse((data / "dowflow.db").exists())
            self.assertFalse((data / "logs").exists())
            self.assertFalse((data / "cookies").exists())
            self.assertIn("data/config.json", removed)
            self.assertIn("data/logs", removed)

    def test_a_music_backend_is_reused_when_one_exists(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            backend = root / "build" / "out" / "DowFlow-Music" / "DowFlow-Music.exe"

            self.assertFalse(build_export.music_backend_is_reusable(root))
            backend.parent.mkdir(parents=True)
            backend.write_text("exe", encoding="utf-8")
            self.assertTrue(build_export.music_backend_is_reusable(root))


class MediaToolStagingTests(unittest.TestCase):
    def test_unpacked_edition_gets_the_same_tools_layout_as_the_installer(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tools = root / "tools"
            (tools / "ffmpeg").mkdir(parents=True)
            (tools / "node").mkdir()
            (tools / "ffmpeg" / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (tools / "ffmpeg" / "ffprobe.exe").write_bytes(b"ffprobe")
            (tools / "ffmpeg" / "avcodec-1.dll").write_bytes(b"dll")
            (tools / "node" / "node.exe").write_bytes(b"node")
            (tools / "chromium" / "chromium-1254").mkdir(parents=True)
            (tools / "chromium" / "chromium-1254" / "chrome.exe").write_bytes(b"chrome")
            (tools / ".tools.ready").write_text("{}", encoding="utf-8")
            edition = root / "out" / "DowFlow-Video"
            edition.mkdir(parents=True)

            staged = build_export.stage_media_tools(edition, tools)

            self.assertEqual(staged, edition / "data" / "tools")
            self.assertTrue((staged / "ffmpeg.exe").is_file())
            self.assertTrue((staged / "ffprobe.exe").is_file())
            self.assertTrue((staged / "avcodec-1.dll").is_file())
            self.assertTrue((staged / "node.exe").is_file())
            self.assertTrue(
                (staged / "chromium" / "chromium-1254" / "chrome.exe").is_file()
            )
            self.assertTrue((staged / ".tools.ready").is_file())

    def test_direct_clean_build_fails_before_pyinstaller_without_ejs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            with (
                mock.patch.object(build_export.importlib.util, "find_spec", return_value=None),
                mock.patch.object(build_export.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(RuntimeError, "yt-dlp-ejs"):
                    build_export.build_executable("video", project_root=Path(folder))

        popen.assert_not_called()

    def test_installer_installs_native_tools_where_config_looks_for_them(self) -> None:
        text = (Path(__file__).parent.parent / "build" / "installer.iss").read_text(
            encoding="utf-8"
        )

        self.assertIn(
            'Source: "{#ToolsDir}\\ffmpeg\\*"; DestDir: "{app}\\data\\tools";', text
        )
        self.assertIn(
            'Source: "{#ToolsDir}\\node\\*"; DestDir: "{app}\\data\\tools";', text
        )
        self.assertIn(
            'DestDir: "{app}\\data\\tools\\chromium"', text
        )
        self.assertNotIn('DestDir: "{app}\\data\\tools\\ffmpeg"', text)
        self.assertNotIn('DestDir: "{app}\\data\\tools\\node"', text)
        self.assertIn('Source: "{#ToolsDir}\\ffmpeg\\.ffmpeg.sha256"', text)
        self.assertIn('Excludes: "\\data\\*"', text)

    def test_film_build_prepares_and_stages_media_tools(self) -> None:
        self.assertIn("film", build_export.MEDIA_TOOL_SCOPES)
        with tempfile.TemporaryDirectory() as folder:
            # build_executable() resolves the project root; Windows TEMP paths
            # use 8.3 short names (RUNNER~1), so compare resolved paths.
            root = Path(folder).resolve()

            class FakeProcess:
                stdout = iter(())

                def __init__(self, command, **kwargs) -> None:
                    built = kwargs["env"]["DOWFLOW_BUILD_NAME"]
                    output = root / "build" / "out" / built
                    output.mkdir(parents=True, exist_ok=True)
                    (output / f"{built}.exe").write_text("exe", encoding="utf-8")

                def wait(self) -> int:
                    return 0

            with (
                mock.patch.object(build_export.subprocess, "Popen", FakeProcess),
                mock.patch.object(
                    build_export.importlib.util, "find_spec", return_value=object()
                ),
                mock.patch.object(
                    build_export, "prepare_tools", return_value=root / "build" / "tools"
                ) as prepare,
                mock.patch.object(build_export, "stage_media_tools") as stage,
            ):
                build_export.build_executable(
                    "film", "DowFlow-Films", project_root=root
                )

            prepare.assert_called_once()
            stage.assert_called_once_with(
                root / "build" / "out" / "DowFlow-Films",
                root / "build" / "tools",
            )

    def test_film_installer_installs_media_tools(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            edition = build_export.EDITIONS["film"]
            source = root / "build" / "out" / edition["name"]
            source.mkdir(parents=True)
            (source / f"{edition['name']}.exe").write_bytes(b"exe")
            tools = root / "build" / "tools"
            tools.mkdir(parents=True)
            (tools / ".tools.ready").write_text("{}", encoding="utf-8")
            (root / "static").mkdir()
            (root / "static" / "dowflow.ico").write_bytes(b"icon")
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

            with mock.patch.object(build_export, "_find_iscc", return_value="iscc"), mock.patch.object(
                build_export.subprocess, "run", side_effect=fake_run
            ):
                result = build_export.build_installer(
                    "film", root, output_dir=root / "build-output"
                )

            self.assertEqual(result.name, f"{edition['setup']}.exe")
            self.assertIn("/DMediaTools=1", captured["command"])


class MusicBundlingTests(unittest.TestCase):
    """The whole-menu setup has to bring the Music app with it."""

    def _installer_kwargs(self, scope: str, name: str) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # The Music backend Liner embeds, so the build never recurses.
            backend = root / "build" / "out" / "DowFlow-Music" / "DowFlow-Music.exe"
            backend.parent.mkdir(parents=True)
            backend.write_text("exe", encoding="utf-8")

            class FakeProcess:
                stdout = iter(())

                def __init__(self, command, **kwargs) -> None:
                    # PyInstaller is faked for whichever edition runs, which can
                    # also be the Music backend a whole-menu build rebuilds.
                    built = kwargs["env"]["DOWFLOW_BUILD_NAME"]
                    output = root / "build" / "out" / built
                    output.mkdir(parents=True, exist_ok=True)
                    (output / f"{built}.exe").write_text("exe", encoding="utf-8")

                def wait(self) -> int:
                    return 0

            with (
                mock.patch.object(build_export.subprocess, "Popen", FakeProcess),
                mock.patch.object(build_export, "prepare_tools", return_value=None),
                mock.patch.object(build_export, "build_liner_app") as liner,
                mock.patch.object(
                    build_export, "liner_app_dir", return_value=root / "liner"
                ),
                mock.patch.object(build_export, "build_installer") as installer,
            ):
                installer.return_value = root / "setup.exe"
                build_export.build_executable(
                    scope, name, project_root=root, installer=True
                )
            self.assertEqual(liner.call_count, 1 if scope in {"all", "music"} else 0)
            return installer.call_args.kwargs

    def test_whole_menu_setup_installs_music(self) -> None:
        kwargs = self._installer_kwargs("all", "DowFlow")
        self.assertIsNotNone(kwargs.get("liner_dir"))

    def test_video_setup_stays_without_music(self) -> None:
        kwargs = self._installer_kwargs("video", "DowFlow-Video")
        self.assertIsNone(kwargs.get("liner_dir"))

    def test_installer_template_copies_music_only_when_asked(self) -> None:
        text = (Path(__file__).parent.parent / "build" / "installer.iss").read_text(
            encoding="utf-8"
        )
        self.assertIn("#ifdef LinerDir", text)
        music_block = text.split("#ifdef LinerDir", 1)[1].split("#endif", 1)[0]
        self.assertIn("submenus", music_block)
        self.assertIn("{#LinerDir}", music_block)


if __name__ == "__main__":
    unittest.main()
