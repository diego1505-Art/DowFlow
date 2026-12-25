"""API tests for the unified download queue routes."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import app as app_module
import database
import download_core


class DownloadQueueApiTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def test_enqueue_forwards_the_engine_options_and_the_output_folder(self):
        job = {"id": "abc123", "state": "queued", "counts": {"total": 2}}
        with patch.object(
            app_module, "_download_folder", return_value=Path("/downloads")
        ), patch.object(
            app_module.download_core, "enqueue", return_value=job
        ) as enqueue_mock:
            response = self.client.post(
                "/api/download-queue",
                json={
                    "urls": ["https://example.test/a", "https://example.test/b"],
                    "type": "video",
                    "quality": "1080p",
                    "parallel": 3,
                    "retries": 1,
                    "ratelimit": 500,
                    "start_paused": True,
                    "label": "2 URL(s)",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        options = enqueue_mock.call_args.kwargs["options"]
        self.assertEqual(options["quality"], "1080p")
        self.assertEqual(options["parallel"], 3)
        self.assertEqual(options["retries"], 1)
        self.assertEqual(options["ratelimit"], 500)
        self.assertEqual(options["output_path"], str(Path("/downloads")))
        # start_paused is a job attribute, not a yt-dlp option.
        self.assertNotIn("start_paused", options)
        self.assertTrue(enqueue_mock.call_args.kwargs["start_paused"])

    def test_enqueue_accepts_a_single_url(self):
        with patch.object(
            app_module, "_download_folder", return_value=Path("/downloads")
        ), patch.object(
            app_module.download_core,
            "enqueue",
            return_value={"id": "one", "counts": {"total": 1}},
        ) as enqueue_mock:
            response = self.client.post(
                "/api/download-queue", json={"url": "https://example.test/solo"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            enqueue_mock.call_args.args[0], ["https://example.test/solo"]
        )

    def test_enqueue_rejects_an_empty_list(self):
        response = self.client.post("/api/download-queue", json={"urls": []})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["success"])

    def test_queue_status_returns_404_for_an_unknown_job(self):
        with patch.object(app_module.download_core, "job_detail", return_value=None):
            response = self.client.get("/api/download-queue/missing")

        self.assertEqual(response.status_code, 404)

    def test_append_adds_urls_to_an_existing_playlist(self):
        job = {"id": "abc123", "state": "queued", "items": []}
        with patch.object(
            app_module.download_core,
            "append_items",
            return_value={"added": 1, "job": job},
        ) as append_mock:
            response = self.client.post(
                "/api/download-queue/abc123/append",
                json={"url": "https://example.test/next"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        self.assertEqual(response.get_json()["added"], 1)
        append_mock.assert_called_once_with(
            "abc123", ["https://example.test/next"]
        )

    def test_append_reports_an_unknown_playlist(self):
        with patch.object(
            app_module.download_core, "append_items", side_effect=KeyError("missing")
        ):
            response = self.client.post(
                "/api/download-queue/missing/append",
                json={"url": "https://example.test/next"},
            )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.get_json()["success"])

    def test_append_rejects_an_empty_list(self):
        with patch.object(
            app_module.download_core,
            "append_items",
            side_effect=ValueError("No valid http(s) URL to add."),
        ):
            response = self.client.post(
                "/api/download-queue/abc123/append", json={"urls": []}
            )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["success"])

    def test_local_add_stores_only_files_that_exist_in_the_download_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "clip.mp4").write_bytes(b"video")
            (folder / "notes.txt").write_text("no", encoding="utf-8")
            job = {
                "id": "abc123",
                "state": "done",
                "counts": {"total": 2, "done": 2},
                "items": [],
            }
            with patch.object(
                app_module, "_download_folder", return_value=folder
            ), patch.object(
                app_module.download_core,
                "add_local_items",
                return_value={"added": 1, "job": job},
            ) as add_mock:
                response = self.client.post(
                    "/api/download-queue/abc123/local",
                    json={
                        "paths": [
                            "clip.mp4",
                            "../secret.mp4",
                            "notes.txt",
                            "missing.mp4",
                        ]
                    },
                )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["added"], 1)
        files = add_mock.call_args.args[1]
        self.assertEqual([entry["relative_path"] for entry in files], ["clip.mp4"])
        self.assertEqual(
            payload["skipped"], ["../secret.mp4", "notes.txt", "missing.mp4"]
        )

    def test_local_add_reports_an_unknown_playlist(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "clip.mp4").write_bytes(b"video")
            with patch.object(
                app_module, "_download_folder", return_value=folder
            ), patch.object(
                app_module.download_core,
                "add_local_items",
                side_effect=KeyError("missing"),
            ):
                response = self.client.post(
                    "/api/download-queue/missing/local",
                    json={"paths": ["clip.mp4"]},
                )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.get_json()["success"])

    def test_local_add_rejects_an_empty_choice(self):
        response = self.client.post("/api/download-queue/abc123/local", json={})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["success"])

    def test_dismiss_hides_the_playlist_on_the_server(self):
        job = {"id": "abc123", "state": "done"}
        with patch.object(
            app_module.download_core, "job_summary", return_value=job
        ), patch.object(
            app_module.download_core, "dismiss_job", return_value=True
        ) as dismiss_mock:
            response = self.client.post("/api/download-queue/abc123/dismiss")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["changed"])
        dismiss_mock.assert_called_once_with("abc123")

    def test_dismiss_reports_an_unknown_playlist(self):
        with patch.object(app_module.download_core, "job_summary", return_value=None):
            response = self.client.post("/api/download-queue/missing/dismiss")

        self.assertEqual(response.status_code, 404)

    def test_queue_actions_call_the_matching_control(self):
        job = {"id": "abc123", "state": "paused"}
        cases = {
            "pause": "pause_job",
            "resume": "resume_job",
            "cancel": "cancel_job",
        }
        for action, function_name in cases.items():
            with patch.object(
                app_module.download_core, function_name, return_value=True
            ) as control, patch.object(
                app_module.download_core, "job_detail", return_value=job
            ):
                response = self.client.post(f"/api/download-queue/abc123/{action}")

            self.assertEqual(response.status_code, 200, action)
            self.assertTrue(response.get_json()["changed"], action)
            control.assert_called_once_with("abc123")

    def test_unknown_action_is_rejected(self):
        response = self.client.post("/api/download-queue/abc123/explode")

        self.assertEqual(response.status_code, 400)

    def test_queue_list_exposes_the_shared_parallel_budget(self):
        with patch.object(
            app_module.download_core, "list_jobs", return_value=[]
        ), patch.object(app_module.download_core, "parallel_limit", return_value=2):
            response = self.client.get("/api/download-queue?active=1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["parallel"], 2)

    def test_queue_list_filters_by_kind(self):
        with patch.object(
            app_module.download_core, "list_jobs", return_value=[]
        ) as list_mock, patch.object(
            app_module.download_core, "parallel_limit", return_value=2
        ):
            response = self.client.get("/api/download-queue?limit=1&kind=video")

        self.assertEqual(response.status_code, 200)
        list_mock.assert_called_once_with(limit=1, kind="video", active_only=False)


class LocalPlaylistIntegrationTests(unittest.TestCase):
    """Exercise /local through the real route, core and SQLite."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.db_path = self.folder / "api-core.db"
        patcher = patch.object(database, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        download_core.shutdown()
        download_core._DISPATCHER = None
        download_core._READY = False
        download_core._RECOVERED = False
        download_core._RUNNERS.clear()
        self.addCleanup(download_core.shutdown)
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def test_added_file_is_served_from_the_job_after_a_fresh_read(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
        )
        (self.folder / "clip #1.mp4").write_bytes(b"video")

        with patch.object(app_module, "_download_folder", return_value=self.folder):
            response = self.client.post(
                f"/api/download-queue/{job['id']}/local",
                json={"paths": ["clip #1.mp4", "../outside.mp4"]},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["added"], 1)
        self.assertEqual(payload["skipped"], ["../outside.mp4"])
        local = payload["job"]["items"][-1]
        self.assertTrue(local["local"])
        self.assertEqual(local["media_url"], "/media/clip%20%231.mp4")

        # A new browser or port only has the server job to read from.  Drop
        # the in-memory schema flag to simulate a restarted server as well.
        download_core._READY = False
        fresh = self.client.get(f"/api/download-queue/{job['id']}").get_json()["job"]
        self.assertTrue(any(item["local"] for item in fresh["items"]))

    def test_video_queue_list_leaves_music_jobs_out(self):
        video = download_core.enqueue(
            ["https://example.test/video"], options={"start_paused": True}
        )
        music = download_core.enqueue(
            ["https://example.test/music"],
            kind="music",
            origin="music",
            options={"start_paused": True},
        )

        jobs = self.client.get("/api/download-queue?kind=video").get_json()["jobs"]

        self.assertEqual([job["id"] for job in jobs], [video["id"]])
        self.assertNotIn(music["id"], [job["id"] for job in jobs])


if __name__ == "__main__":
    unittest.main()
