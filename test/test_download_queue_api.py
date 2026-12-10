"""API tests for the unified download queue routes."""

import unittest
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import app as app_module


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


if __name__ == "__main__":
    unittest.main()
