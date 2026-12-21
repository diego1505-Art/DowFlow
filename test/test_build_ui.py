"""Tests for the build menu banner and the progress line placed under it."""

import io
import time
import unittest
from unittest import mock

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import build_progress
import build_ui


class FakeConsole:
    """Minimal console: only what Flow needs."""

    def __init__(self) -> None:
        self.out = io.StringIO()
        self.subtitles: list[str] = []

    def write(self, text: str = "") -> None:
        self.out.write(text)

    def banner(self, tick: int, subtitle: str) -> list[str]:
        self.subtitles.append(subtitle)
        return ["wave", f"title {subtitle}", "wave"]

    def drawn(self) -> int:
        return self.out.getvalue().count("title")


class FakeTty:
    """A tty-looking stream for BuildDisplay."""

    def __init__(self) -> None:
        self.out = io.StringIO()

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> None:
        self.out.write(text)

    def flush(self) -> None:
        pass


class FlowTests(unittest.TestCase):
    def test_banner_shows_the_subtitle(self) -> None:
        console = FakeConsole()
        flow = build_ui.Flow(console, build_ui.BASE_SUBTITLE)
        flow.start()
        flow.subtitle = f"{build_ui.BASE_SUBTITLE} · DowFlow-Video"
        flow.draw()
        flow.stop()
        self.assertIn("· DowFlow-Video", console.out.getvalue())

    def test_pause_freezes_the_banner(self) -> None:
        console = FakeConsole()
        flow = build_ui.Flow(console, "PyInstaller")
        flow.start()
        time.sleep(build_ui.FLOW_INTERVAL * 3)
        flow.pause()
        frozen = console.drawn()
        time.sleep(build_ui.FLOW_INTERVAL * 4)
        self.assertEqual(console.drawn(), frozen, "a paused banner must stop drawing")
        flow.stop()


class BuildRequirementsTests(unittest.TestCase):
    def test_probe_checks_pyinstaller_and_a2wsgi(self) -> None:
        console = mock.Mock()
        with mock.patch.object(build_ui.subprocess, "run") as probe:
            probe.return_value.returncode = 0
            self.assertTrue(build_ui.ensure_build_requirements(console))
        command = probe.call_args.args[0]
        self.assertEqual(command[:2], [build_ui.sys.executable, "-c"])
        self.assertIn("a2wsgi", command[2])

    def test_music_build_probe_does_not_require_ejs(self) -> None:
        self.assertNotIn("music", build_ui.MEDIA_TOOL_SCOPES)
        with mock.patch.object(build_ui.subprocess, "run") as probe:
            probe.return_value.returncode = 0
            self.assertTrue(
                build_ui.ensure_build_requirements(
                    mock.Mock(), requires_media_tools=False
                )
            )

        self.assertNotIn("yt_dlp_ejs", probe.call_args.args[0][2])

    def test_film_build_probe_requires_ejs(self) -> None:
        self.assertIn("film", build_ui.MEDIA_TOOL_SCOPES)
        with mock.patch.object(build_ui.subprocess, "run") as probe:
            probe.return_value.returncode = 0
            self.assertTrue(
                build_ui.ensure_build_requirements(
                    mock.Mock(), requires_media_tools="film" in build_ui.MEDIA_TOOL_SCOPES
                )
            )

        self.assertIn("yt_dlp_ejs", probe.call_args.args[0][2])

    def test_missing_requirement_installs_build_requirements(self) -> None:
        with (
            mock.patch.object(
                build_ui.subprocess,
                "run",
                side_effect=[mock.Mock(returncode=1), mock.Mock(returncode=0)],
            ) as probe,
            mock.patch.object(build_ui.subprocess, "call", return_value=0) as install,
        ):
            self.assertTrue(build_ui.ensure_build_requirements(mock.Mock()))
        install.assert_called_once()
        self.assertEqual(probe.call_count, 2)
        self.assertIn(
            str(build_ui.ROOT / "requirements-build.txt"),
            install.call_args.args[0],
        )

    def test_install_is_rejected_when_reprobe_still_fails(self) -> None:
        with (
            mock.patch.object(
                build_ui.subprocess,
                "run",
                side_effect=[mock.Mock(returncode=1), mock.Mock(returncode=1)],
            ),
            mock.patch.object(build_ui.subprocess, "call", return_value=0),
        ):
            self.assertFalse(build_ui.ensure_build_requirements(mock.Mock()))


class BuildDisplayRowTests(unittest.TestCase):
    def test_progress_is_pinned_below_the_banner(self) -> None:
        stream = FakeTty()
        display = build_progress.BuildDisplay(
            "video", "DowFlow-Video", stream=stream, top_row=8
        )
        display.start()
        self.assertNotIn(
            "DOWFLOW BUILD", stream.out.getvalue(), "the menu owns the banner"
        )
        self.assertIn("\x1b7", stream.out.getvalue(), "the cursor must be saved")
        display.render()
        self.assertIn("\x1b[8;1H", stream.out.getvalue())
        display.stop(True)


if __name__ == "__main__":
    unittest.main()
