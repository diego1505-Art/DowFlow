"""Tests for the unified download core.

The core owns the queue, so these tests never touch the network or yt-dlp: a
fake runner stands in for ``download_media`` and returns a file path.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import database
import download_core


class DownloadCoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.db_path = Path(self._temporary.name) / "core.db"
        patcher = patch.object(database, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        download_core.shutdown()
        download_core._DISPATCHER = None
        download_core._READY = False
        download_core._RECOVERED = False
        download_core._RUNNERS.clear()
        self.addCleanup(download_core.shutdown)
        self.calls: list[str] = []

    # ── helpers ───────────────────────────────────────────────────────────────

    def runner(self, *, fail_first: int = 0, result: dict | None = None):
        remaining = {"fails": fail_first}

        def run(url, options, progress):
            self.calls.append(url)
            if progress is not None:
                progress({"status": "downloading", "downloaded_bytes": 5, "total_bytes": 10})
            if remaining["fails"]:
                remaining["fails"] -= 1
                raise RuntimeError("temporary failure")
            name = url.rstrip("/").split("/")[-1] or "file"
            return result if result is not None else {
                "filepath": str(Path(self._temporary.name) / f"{name}.mp4"),
                "relative_path": f"{name}.mp4",
                "quality_used": "720p",
            }

        return run

    def wait_for(self, predicate, timeout: float = 6.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def run_job(self, urls, **options):
        job = download_core.enqueue(urls, options=options, runner=self.runner())
        done = self.wait_for(
            lambda: download_core.job_summary(job["id"])["state"]
            not in {"queued", "running"}
        )
        self.assertTrue(done, "the job did not settle in time")
        return download_core.job_detail(job["id"])

    # ── enqueue ───────────────────────────────────────────────────────────────

    def test_enqueue_drops_invalid_and_duplicate_urls(self):
        job = download_core.enqueue(
            [
                "https://example.test/a",
                "https://example.test/a",
                "javascript:alert(1)",
                "",
                "https://example.test/b",
            ],
            options={"parallel": 1, "start_paused": True},
        )
        detail = download_core.job_detail(job["id"])
        self.assertEqual([item["url"] for item in detail["items"]], [
            "https://example.test/a",
            "https://example.test/b",
        ])
        self.assertEqual([item["position"] for item in detail["items"]], [1, 2])

    def test_enqueue_refuses_a_list_without_valid_urls(self):
        with self.assertRaises(ValueError):
            download_core.enqueue(["not a url"])

    def test_append_items_continues_a_paused_playlist(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True, "parallel": 1},
            runner=self.runner(),
        )

        result = download_core.append_items(
            job["id"],
            [
                "https://example.test/a",
                "https://example.test/b",
                "https://example.test/b",
            ],
        )

        self.assertEqual(result["added"], 1)
        detail = result["job"]
        self.assertEqual(detail["state"], "paused")
        self.assertEqual(detail["counts"]["total"], 2)
        self.assertEqual(
            [item["url"] for item in detail["items"]],
            ["https://example.test/a", "https://example.test/b"],
        )
        self.assertEqual([item["position"] for item in detail["items"]], [1, 2])
        self.assertEqual(detail["label"], "2 URL(s)")
        self.assertEqual(self.calls, [])

    def test_append_items_reopens_a_finished_playlist(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"parallel": 1},
            runner=self.runner(),
        )
        with database._conn() as connection:
            connection.execute(
                "UPDATE download_items SET state='done', progress=100 WHERE job_id=?",
                (job["id"],),
            )
            connection.execute(
                "UPDATE download_jobs SET state='done', finished_at=? WHERE id=?",
                (time.time(), job["id"]),
            )

        result = download_core.append_items(job["id"], "https://example.test/b")

        self.assertEqual(result["added"], 1)
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done"
            )
        )
        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["counts"]["total"], 2)
        self.assertEqual(detail["counts"]["done"], 2)
        self.assertEqual(
            [item["url"] for item in detail["items"]],
            ["https://example.test/a", "https://example.test/b"],
        )

    def test_append_items_clears_a_stale_cancel_request(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"parallel": 1},
            runner=self.runner(),
            start_paused=True,
        )
        self.assertTrue(download_core.cancel_job(job["id"]))

        result = download_core.append_items(job["id"], "https://example.test/b")

        self.assertEqual(result["added"], 1)
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done"
            )
        )
        detail = download_core.job_detail(job["id"])
        states = {item["url"]: item["state"] for item in detail["items"]}
        self.assertEqual(states["https://example.test/b"], "done")
        self.assertEqual(states["https://example.test/a"], "canceled")
        self.assertEqual(self.calls, ["https://example.test/b"])

    # ── ordering ──────────────────────────────────────────────────────────────

    def test_finished_items_are_listed_before_pending_ones(self):
        job = download_core.enqueue(
            [f"https://example.test/{index}" for index in range(1, 4)],
            options={"start_paused": True},
        )
        with database._conn() as connection:
            connection.execute(
                "UPDATE download_items SET state='done', progress=100 WHERE position=3"
            )
            connection.execute(
                "UPDATE download_items SET state='running', progress=40 WHERE position=2"
            )
        detail = download_core.job_detail(job["id"])

        self.assertEqual([item["position"] for item in detail["items"]], [3, 1, 2])
        self.assertEqual(detail["items"][0]["state"], "done")
        self.assertTrue(detail["done_first"])

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def test_job_completes_and_records_the_files(self):
        detail = self.run_job(["https://example.test/one", "https://example.test/two"])

        self.assertEqual(detail["state"], "done")
        self.assertEqual(detail["counts"]["done"], 2)
        self.assertEqual(detail["progress"], 100.0)
        self.assertEqual(detail["items"][0]["relative_path"], "one.mp4")
        self.assertEqual(detail["items"][0]["media_url"], "/media/one.mp4")
        self.assertEqual(detail["items"][0]["quality_used"], "720p")

    def test_pause_blocks_new_items_and_resume_finishes_the_job(self):
        job = download_core.enqueue(
            ["https://example.test/a", "https://example.test/b"],
            options={"parallel": 1},
            runner=self.runner(),
            start_paused=True,
        )
        time.sleep(0.2)
        self.assertEqual(self.calls, [])
        self.assertEqual(download_core.job_summary(job["id"])["state"], "paused")

        self.assertTrue(download_core.resume_job(job["id"]))
        done = self.wait_for(
            lambda: download_core.job_summary(job["id"])["state"] == "done"
        )
        self.assertTrue(done)
        self.assertEqual(sorted(self.calls), [
            "https://example.test/a",
            "https://example.test/b",
        ])

    def test_pause_aborts_the_running_transfer_and_keeps_its_position(self):
        """Pause must stop the bytes that are moving, not only the next item.

        A 50-item list looked paused while the transfers in flight kept writing
        for minutes; the item now returns to the queue with its position.
        """

        def slow_runner(url, options, progress):
            for step in range(1, 401):
                progress(
                    {
                        "status": "downloading",
                        "downloaded_bytes": step,
                        "total_bytes": 400,
                    }
                )
                time.sleep(0.01)
            return {
                "filepath": str(Path(self._temporary.name) / "slow.mp4"),
                "relative_path": "slow.mp4",
            }

        job = download_core.enqueue(
            ["https://example.test/slow"], options={"parallel": 1}, runner=slow_runner
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_detail(job["id"])["counts"]["running"] == 1
            )
        )

        self.assertTrue(download_core.pause_job(job["id"]))
        stopped = self.wait_for(
            lambda: download_core.job_detail(job["id"])["counts"]["running"] == 0,
            timeout=3.0,
        )
        self.assertTrue(stopped, "the running transfer kept going after Pause")

        detail = download_core.job_detail(job["id"])
        item = detail["items"][0]
        self.assertEqual(detail["state"], "paused")
        self.assertEqual(item["state"], "queued")
        self.assertGreater(item["progress"], 0.0)
        self.assertLess(item["progress"], 100.0)
        self.assertEqual(item["attempts"], 0)

    def test_cancel_keeps_the_files_already_downloaded(self):
        job = download_core.enqueue(
            ["https://example.test/a", "https://example.test/b"],
            options={"parallel": 1},
            runner=self.runner(),
            start_paused=True,
        )
        with database._conn() as connection:
            connection.execute(
                "UPDATE download_items SET state='done', progress=100 WHERE position=1"
            )
        self.assertTrue(download_core.cancel_job(job["id"]))
        detail = download_core.job_detail(job["id"])

        self.assertEqual(detail["state"], "canceled")
        self.assertEqual(detail["items"][-1]["state"], "canceled")
        self.assertIn("done", [item["state"] for item in detail["items"]])

    def test_failed_item_is_retried_then_marked_failed(self):
        job = download_core.enqueue(
            ["https://example.test/retry"],
            options={"retries": 1, "parallel": 1},
            runner=self.runner(fail_first=2),
        )
        done = self.wait_for(
            lambda: download_core.job_summary(job["id"])["state"] == "failed",
            timeout=10.0,
        )
        self.assertTrue(done, "a job with exhausted retries must fail")
        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["items"][0]["attempts"], 1)
        self.assertIn("temporary failure", detail["items"][0]["error"])

    def test_retry_failed_requeues_only_failed_items(self):
        job = download_core.enqueue(
            ["https://example.test/retry"],
            options={"retries": 0, "parallel": 1},
            runner=self.runner(fail_first=1),
        )
        self.assertTrue(
            self.wait_for(lambda: download_core.job_summary(job["id"])["state"] == "failed")
        )

        with download_core._LOCK:
            download_core._RUNNERS[job["id"]] = self.runner()
        self.assertEqual(download_core.retry_failed(job["id"]), 1)
        self.assertTrue(
            self.wait_for(lambda: download_core.job_summary(job["id"])["state"] == "done")
        )

    # ── settlement invariants ─────────────────────────────────────────────────

    def test_resume_after_every_item_finished_settles_the_job(self):
        job = download_core.enqueue(
            ["https://example.test/a"], options={"start_paused": True}
        )
        with database._conn() as connection:
            connection.execute("UPDATE download_items SET state='done', progress=100")
            connection.execute(
                "UPDATE download_jobs SET state='paused' WHERE id=?", (job["id"],)
            )

        self.assertTrue(download_core.resume_job(job["id"]))

        self.assertEqual(download_core.job_summary(job["id"])["state"], "done")

    def test_paused_job_with_all_items_done_is_settled(self):
        job = download_core.enqueue(
            ["https://example.test/a"], options={"start_paused": True}
        )
        with database._conn() as connection:
            connection.execute("UPDATE download_items SET state='done', progress=100")

        download_core._settle_job(job["id"])

        self.assertEqual(download_core.job_summary(job["id"])["state"], "done")

    def test_finishing_a_canceled_item_does_not_overwrite_it(self):
        job = download_core.enqueue(
            ["https://example.test/a"], options={"start_paused": True}
        )
        item_id = download_core.job_detail(job["id"])["items"][0]["id"]
        with database._conn() as connection:
            connection.execute(
                "UPDATE download_items SET state='canceled' WHERE id=?", (item_id,)
            )

        download_core._finish_item(item_id, state="done", relative="a.mp4")

        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["items"][0]["state"], "canceled")

    # ── metadata ──────────────────────────────────────────────────────────────

    def test_the_real_title_replaces_the_url_hint(self):
        def runner(url, options, progress):
            return {
                "title": "Gotye - Somebody That I Used To Know",
                "filepath": str(Path(self._temporary.name) / "gotye.mp4"),
                "relative_path": "gotye.mp4",
            }

        job = download_core.enqueue(
            ["https://www.youtube.com/watch?v=8UVNT4wvIGY"],
            options={"parallel": 1},
            runner=runner,
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done"
            )
        )
        item = download_core.job_detail(job["id"])["items"][0]

        self.assertEqual(item["title"], "Gotye - Somebody That I Used To Know")
        self.assertEqual(
            item["thumbnail"], "https://i.ytimg.com/vi/8UVNT4wvIGY/mqdefault.jpg"
        )

    def test_bridge_job_receives_the_final_status(self):
        import jobs

        bridge = jobs.create_job("https://example.test/bridged")
        job = download_core.enqueue(
            ["https://example.test/bridged"],
            kind="music",
            options={"parallel": 1},
            bridge_job_id=bridge,
            runner=self.runner(),
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done"
            )
        )

        mirrored = jobs.get_job(bridge)
        self.assertEqual(mirrored["status"], "success")
        self.assertEqual(mirrored["result"]["relative_path"], "bridged.mp4")

    def test_music_items_keep_the_music_runner_after_a_restart(self):
        # `_RUNNERS` is process-local: a resumed job must pick its runner from
        # the item kind, or Music loses its artwork and metadata on resume.
        self.assertIs(
            download_core._runner_for({"job_id": "gone", "kind": "music"}),
            download_core.music_runner,
        )
        self.assertIs(
            download_core._runner_for({"job_id": "gone", "kind": "video"}),
            download_core._default_runner,
        )

    # ── restart ───────────────────────────────────────────────────────────────

    def test_restart_requeues_interrupted_items(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
            runner=self.runner(),
        )
        # Simulate the process dying: no dispatcher, one running item.
        download_core.shutdown()
        with database._conn() as connection:
            connection.execute("UPDATE download_items SET state='running'")
            connection.execute(
                "UPDATE download_jobs SET state='running' WHERE id=?", (job["id"],)
            )

        download_core._RECOVERED = False
        download_core._recover_interrupted()

        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["items"][0]["state"], "queued")
        self.assertTrue(detail["interrupted"])
        self.assertEqual(detail["state"], "queued")

    # ── budget ────────────────────────────────────────────────────────────────

    def test_parallel_limit_follows_the_measured_speed(self):
        cores = download_core.os.cpu_count() or 2
        cases = {
            # A 3 Mbps line cannot feed more than two downloads.
            3.1: 2 if cores > 2 else 1,
            8.0: 2 if cores >= 2 else 1,
            40.0: 3 if cores >= 3 else cores,
            150.0: 4 if cores >= 4 else cores,
            400.0: 4 if cores >= 4 else cores,
        }
        with patch.dict("os.environ", {"DOWFLOW_DOWNLOAD_PARALLEL": ""}):
            for speed, expected in cases.items():
                with patch.object(download_core, "_measured_speed_mbps", return_value=speed):
                    limit = download_core.parallel_limit()
                self.assertEqual(limit, expected, f"speed {speed} Mbps")
                self.assertGreaterEqual(limit, 1)
                self.assertLessEqual(limit, 4)

    def test_parallel_limit_can_be_forced(self):
        with patch.dict("os.environ", {"DOWFLOW_DOWNLOAD_PARALLEL": "1"}):
            self.assertEqual(download_core.parallel_limit(), 1)
        with patch.dict("os.environ", {"DOWFLOW_DOWNLOAD_PARALLEL": "99"}):
            self.assertEqual(download_core.parallel_limit(), 8)

    def test_title_and_thumbnail_hints_come_from_the_url(self):
        self.assertEqual(
            download_core.item_title_hint("https://www.youtube.com/watch?v=abc123"),
            "YouTube · abc123",
        )
        self.assertEqual(
            download_core.item_thumbnail("https://www.youtube.com/watch?v=abc123"),
            "https://i.ytimg.com/vi/abc123/mqdefault.jpg",
        )
        self.assertIsNone(download_core.item_thumbnail("https://example.test/clip.mp4"))
        self.assertIn("example.test", download_core.item_title_hint("https://example.test/clip.mp4"))


if __name__ == "__main__":
    unittest.main()
