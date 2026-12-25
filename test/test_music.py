import gc
import shutil
import sqlite3
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import database
import download_manager
import music
import playlist


class FakeResponse:
    def __init__(self, payload=None, content=b""):
        self._payload = payload if payload is not None else {}
        self.content = content

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class MusicHelperTests(unittest.TestCase):
    def test_video_id_from_url(self):
        self.assertEqual(music._video_id_from_url("https://www.youtube.com/watch?v=abc123"), "abc123")
        self.assertEqual(music._video_id_from_url("https://youtu.be/xyz789"), "xyz789")
        self.assertEqual(music._video_id_from_url("https://www.youtube.com/shorts/short42"), "short42")
        self.assertIsNone(music._video_id_from_url("https://vimeo.com/12345"))

class MusicCoverTests(unittest.TestCase):
    def test_fetch_cover_uses_deezer(self):
        payload = {"data": [{"album": {"cover_xl": "https://cdn/cover.jpg"}}]}
        with patch.object(music.requests, "get", return_value=FakeResponse(payload)):
            self.assertEqual(music.fetch_cover_url("Artist", "Track"), "https://cdn/cover.jpg")

    def test_fetch_cover_returns_none_without_title(self):
        self.assertIsNone(music.fetch_cover_url("Artist", ""))


def _cleanup_temporary_directory(temporary: tempfile.TemporaryDirectory, attempts: int = 20) -> None:
    """Remove a test folder, retrying the short locks Windows puts on SQLite files."""
    for attempt in range(attempts):
        try:
            shutil.rmtree(temporary.name)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if attempt + 1 == attempts:
                # A scanner can keep a just-closed database busy longer than
                # the retry window; cleanup must not fail the test itself, but
                # report a folder that still could not be removed.
                temporary.cleanup()
                if Path(temporary.name).exists():
                    warnings.warn(
                        f"Temporary directory could not be removed: {temporary.name}",
                        ResourceWarning,
                        stacklevel=2,
                    )
                return
            gc.collect()
            time.sleep(0.05)


class MusicCoverBackfillTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.temporary.name)
        self.folder = self.base / "music"
        self.folder.mkdir()
        self.db_path = self.base / "dowflow.db"
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "CREATE TABLE downloads ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT, url TEXT, "
            "status TEXT, started_at REAL)"
        )
        connection.commit()
        connection.close()
        self.music_folder = patch.object(music, "MUSIC_FOLDER", self.folder)
        self.music_folder.start()

    def tearDown(self):
        self.music_folder.stop()
        _cleanup_temporary_directory(self.temporary)

    @staticmethod
    def _image_get(requested):
        def fake_get(url, **kwargs):
            requested.append(url)
            return FakeResponse(content=b"\xff\xd8\xffimage-bytes")

        return fake_get

    def test_backfill_writes_artwork_for_video_downloads_from_history(self):
        media = self.folder / "Video---Clip.mp4"
        media.write_bytes(b"video")
        connection = sqlite3.connect(self.db_path)
        connection.executemany(
            "INSERT INTO downloads (file_path, url, status, started_at) "
            "VALUES (?, ?, ?, ?)",
            [
                (str(media), "https://www.youtube.com/watch?v=vidOld123456", "success", 1),
                (str(media), "https://www.youtube.com/watch?v=vidFailed123", "failed", 2),
                (str(media), "https://www.youtube.com/watch?v=vid12345678", "success", 3),
            ],
        )
        connection.commit()
        connection.close()
        requested = []
        with patch.object(download_manager, "present_entries", return_value=[]), patch.object(
            database, "DB_PATH", self.db_path
        ), patch.object(music, "search_tracks") as search, patch.object(
            music.requests, "get", side_effect=self._image_get(requested)
        ):
            created = music.ensure_covers()

        self.assertEqual(created, 1)
        self.assertTrue((self.folder / "Video---Clip.jpg").is_file())
        self.assertTrue(any("i.ytimg.com/vi/vid12345678/" in url for url in requested))
        search.assert_not_called()

    def test_backfill_searches_youtube_when_there_is_no_download_history(self):
        media = self.folder / "adore---did-i-tell-u.mp4"
        media.write_bytes(b"video")
        requested = []
        with patch.object(download_manager, "present_entries", return_value=[]), patch.object(
            database, "DB_PATH", self.db_path
        ), patch.object(
            music,
            "search_tracks",
            return_value=[{"id": "ekW-i0KlU1U", "thumbnail": "https://i.ytimg.com/vi/ekW-i0KlU1U/hq720.jpg"}],
        ) as search, patch.object(
            music.requests, "get", side_effect=self._image_get(requested)
        ):
            created = music.ensure_covers()

        self.assertEqual(created, 1)
        self.assertTrue((self.folder / "adore---did-i-tell-u.jpg").is_file())
        search.assert_called_once_with("adore did i tell u", limit=1)
        self.assertTrue(any("i.ytimg.com/vi/ekW-i0KlU1U/" in url for url in requested))

    def test_backfill_skips_tracks_that_already_have_artwork(self):
        media = self.folder / "Song---Done.mp4"
        media.write_bytes(b"video")
        (self.folder / "Song---Done.jpg").write_bytes(b"cover")
        with patch.object(download_manager, "present_entries", return_value=[]), patch.object(
            database, "DB_PATH", self.db_path
        ), patch.object(music.requests, "get") as get:
            created = music.ensure_covers()

        self.assertEqual(created, 0)
        get.assert_not_called()


class MusicFolderTests(unittest.TestCase):
    def test_music_folder_is_musique_inside_the_download_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(music, "MUSIC_FOLDER", None), patch.object(
                music, "get_download_path", return_value=root
            ):
                folder = music._music_folder()

            self.assertEqual(folder, root / music.MUSIC_SUBFOLDER)
            self.assertEqual(music.MUSIC_SUBFOLDER, "Musique")
            self.assertTrue(folder.is_dir())

    def test_library_only_lists_tracks_in_the_music_subfolder(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            music_folder = root / music.MUSIC_SUBFOLDER
            music_folder.mkdir()
            (music_folder / "Song.mp3").write_bytes(b"audio")
            (root / "YouTube.mp4").write_bytes(b"video")
            with patch.object(music, "MUSIC_FOLDER", None), patch.object(
                music, "get_download_path", return_value=root
            ), patch.object(download_manager, "present_entries", return_value=[]):
                tracks = music.library_tracks()

            self.assertEqual(
                [track["filename"] for track in tracks], ["Song.mp3"]
            )
            self.assertEqual(
                tracks[0]["audio_url"], f"/media/{music.MUSIC_SUBFOLDER}/Song.mp3"
            )


class MusicDownloadTests(unittest.TestCase):
    def test_download_writes_into_music_subfolder_and_records_the_index(self):
        with tempfile.TemporaryDirectory() as output:
            music_folder = Path(output) / music.MUSIC_SUBFOLDER
            media_path = music_folder / "Track.mp3"

            def fake_download_media(url, **kwargs):
                self.assertNotIn("force_folder", kwargs)
                self.assertEqual(kwargs["download_type"], "audio")
                self.assertEqual(Path(kwargs["output_path"]), music_folder)
                Path(kwargs["output_path"]).mkdir(parents=True, exist_ok=True)
                media_path.write_bytes(b"audio")
                return {"filepath": str(media_path), "filename": "Track.mp3"}

            cover_payload = {"data": [{"album": {"cover_xl": "https://cdn/cover.jpg"}}]}

            def fake_get(url, **kwargs):
                if "deezer" in url:
                    return FakeResponse(cover_payload)
                return FakeResponse(content=b"image-bytes")

            with patch.object(playlist, "download_media", side_effect=fake_download_media):
                with patch.object(music.requests, "get", side_effect=fake_get):
                    with patch.object(
                        download_manager,
                        "get_data_root",
                        return_value=Path(output),
                    ):
                        result = music.download_music_track(
                            "https://www.youtube.com/watch?v=abc123",
                            output_path=output,
                            audio_format="mp3",
                            with_cover=True,
                            title="Track",
                            artist="Artist",
                        )

            self.assertTrue(Path(result["cover_path"]).is_file())
            self.assertEqual(
                result["cover_url"], f"/media/{music.MUSIC_SUBFOLDER}/Track.jpg"
            )
            index = download_manager.load_index(index_root=Path(output))
            self.assertEqual(len(index), 1)
            self.assertEqual(index[0]["url"], "https://www.youtube.com/watch?v=abc123")
            self.assertEqual(index[0]["title"], "Track")
            self.assertEqual(index[0]["path"], str(media_path))
            self.assertEqual(index[0]["status"], "present")

if __name__ == "__main__":
    unittest.main()
