"""The Music workspace is a DowFlow page, not a second Liner window.

These tests cover the route, the library payload built from the Music folder,
the search endpoint (with yt-dlp mocked) and the menu entry that opens the
workspace inside the current window.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import app as app_module
import download_manager
import music


class MusicWorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "Artist---Title.mp3").write_bytes(b"ID3 audio")
        (self.root / "Artist---Title.jpg").write_bytes(b"cover")
        (self.root / "Loose Track.flac").write_bytes(b"audio")
        (self.root / "notes.txt").write_text("ignored", encoding="utf-8")

        self.music_folder = patch.object(music, "MUSIC_FOLDER", self.root)
        self.data_root = patch.object(
            download_manager, "get_data_root", return_value=self.root
        )
        self.music_folder.start()
        self.data_root.start()
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def tearDown(self) -> None:
        self.data_root.stop()
        self.music_folder.stop()
        self.temporary.cleanup()

    def test_music_page_renders_the_workspace(self) -> None:
        response = self.client.get("/music")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('id="searchForm"', body)
        self.assertIn('id="libraryGrid"', body)
        self.assertIn('id="player"', body)
        self.assertIn("DowFlow Music", body)

    def test_menu_opens_music_in_the_same_window(self) -> None:
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('<a class="card available" href="/music" data-menu-id="music">', body)
        self.assertIn('id="musicOverlay"', body)
        self.assertIn('id="musicFrame"', body)
        self.assertNotIn("/api/music/open", body)
        self.assertNotIn("open_music", body)

    def test_library_lists_audio_files_and_covers(self) -> None:
        response = self.client.get("/api/music/library")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        by_name = {track["filename"]: track for track in payload["tracks"]}
        self.assertNotIn("notes.txt", by_name)

        indexed = by_name["Artist---Title.mp3"]
        self.assertEqual(indexed["title"], "Title")
        self.assertEqual(indexed["artist"], "Artist")
        self.assertEqual(indexed["audio_url"], "/media/Artist---Title.mp3")
        self.assertEqual(indexed["cover_url"], "/media/Artist---Title.jpg")

        loose = by_name["Loose Track.flac"]
        self.assertEqual(loose["title"], "Loose Track")
        self.assertEqual(loose["audio_url"], "/media/Loose%20Track.flac")

    def test_search_requires_a_query(self) -> None:
        response = self.client.get("/api/music/search")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["success"])

    def test_search_returns_the_results_from_the_music_service(self) -> None:
        result = {
            "id": "abc123",
            "title": "Track",
            "artist": "Artist",
            "thumbnail": "https://i.ytimg.com/vi/abc123/mqdefault.jpg",
            "duration": 201,
            "url": "https://www.youtube.com/watch?v=abc123",
        }
        with patch.object(music, "search_tracks", return_value=[result]) as search:
            response = self.client.get("/api/music/search?q=Artist+Track")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["results"], [result])
        search.assert_called_once_with("Artist Track", limit=12)

    def test_search_failure_is_reported_without_breaking_the_page(self) -> None:
        with patch.object(music, "search_tracks", side_effect=RuntimeError("offline")):
            response = self.client.get("/api/music/search?q=anything")

        self.assertEqual(response.status_code, 502)
        payload = response.get_json()
        self.assertFalse(payload["success"])
        self.assertIn("offline", payload["error"])


if __name__ == "__main__":
    unittest.main()
