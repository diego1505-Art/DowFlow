"""Tests for the unified download core.

The core owns the queue, so these tests never touch the network or yt-dlp: a
fake runner stands in for ``download_media`` and returns a file path.
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import database
import download_core
import utils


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

    def test_local_files_are_stored_in_the_finished_playlist(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"parallel": 1},
            runner=self.runner(),
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done"
            )
        )

        result = download_core.add_local_items(
            job["id"],
            [
                {
                    "relative_path": "saved.mp4",
                    "title": "saved.mp4",
                    "file_path": str(Path(self._temporary.name) / "saved.mp4"),
                }
            ],
        )

        self.assertEqual(result["added"], 1)
        detail = result["job"]
        self.assertEqual(detail["state"], "done")
        self.assertEqual(detail["counts"]["total"], 2)
        self.assertEqual(detail["counts"]["done"], 2)
        self.assertEqual(detail["progress"], 100.0)
        # The local row stays last and is marked, so the page can play it.
        local = detail["items"][-1]
        self.assertTrue(local["local"])
        self.assertEqual(local["state"], "done")
        self.assertEqual(local["relative_path"], "saved.mp4")
        self.assertEqual(local["media_url"], "/media/saved.mp4")
        # The automatic title tells URLs and local files apart.
        self.assertEqual(detail["label"], "1 URL(s) + 1 local")
        # No new download was started; the runner ran only for the URL.
        self.assertEqual(self.calls, ["https://example.test/a"])

    def test_local_file_survives_a_server_restart(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
        )
        download_core.add_local_items(
            job["id"], [{"relative_path": "saved.mp4", "title": "saved.mp4"}]
        )

        # A closed app leaves nothing in memory: the playlist is reread from
        # the database file when the server starts again.
        download_core.shutdown()
        download_core._READY = False
        detail = download_core.job_detail(job["id"])

        self.assertIsNotNone(detail)
        self.assertTrue(any(item["local"] for item in detail["items"]))
        self.assertEqual(detail["items"][-1]["relative_path"], "saved.mp4")

    def test_local_media_url_is_quoted(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
        )

        detail = download_core.add_local_items(
            job["id"], [{"relative_path": "clip #1.mp4"}]
        )["job"]

        self.assertEqual(detail["items"][-1]["media_url"], "/media/clip%20%231.mp4")
        self.assertEqual(
            detail["items"][-1]["thumbnail"],
            "/api/local-thumbnail/clip%20%231.mp4",
        )

    def test_retry_clears_a_dismissed_marker(self):
        job = download_core.enqueue(
            ["https://example.test/retry"],
            options={"retries": 0, "parallel": 1},
            runner=self.runner(fail_first=1),
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "failed"
            )
        )
        self.assertTrue(download_core.dismiss_job(job["id"]))

        with download_core._LOCK:
            download_core._RUNNERS[job["id"]] = self.runner()
        self.assertEqual(download_core.retry_failed(job["id"]), 1)

        # A retried playlist must be visible again, not stay dismissed.
        self.assertFalse(download_core.job_summary(job["id"])["dismissed"])
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done"
            )
        )

    def test_local_file_keeps_a_paused_playlist_paused(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True, "parallel": 1},
        )

        result = download_core.add_local_items(
            job["id"], [{"relative_path": "saved.mp4"}]
        )

        self.assertEqual(result["job"]["state"], "paused")
        self.assertEqual(result["job"]["counts"]["total"], 2)
        self.assertEqual(self.calls, [])

    def test_local_file_is_not_added_twice(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
        )
        download_core.add_local_items(job["id"], [{"relative_path": "saved.mp4"}])

        with self.assertRaises(ValueError):
            download_core.add_local_items(job["id"], [{"relative_path": "saved.mp4"}])

    def test_local_file_rejects_a_path_outside_the_download_folder(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
        )

        with self.assertRaises(ValueError):
            download_core.add_local_items(
                job["id"], [{"relative_path": "../secret.mp4"}]
            )

    def test_a_music_playlist_refuses_local_video_files(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            kind="music",
            options={"start_paused": True},
        )

        with self.assertRaises(ValueError):
            download_core.add_local_items(
                job["id"], [{"relative_path": "saved.mp4"}]
            )

    def test_a_dismissed_playlist_stays_the_latest_job(self):
        life = download_core.enqueue(
            ["https://example.test/a"],
            options={"parallel": 1},
            runner=self.runner(),
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(life["id"])["state"] == "done"
            )
        )

        self.assertTrue(download_core.dismiss_job(life["id"]))

        # The marker is served with the job.  If the dismissed job vanished
        # from the list, an older playlist would come back instead.
        latest = download_core.list_jobs(limit=1)
        self.assertEqual([job["id"] for job in latest], [life["id"]])
        self.assertTrue(latest[0]["dismissed"])
        self.assertTrue(download_core.job_summary(life["id"])["dismissed"])
        self.assertIsNotNone(download_core.job_detail(life["id"]))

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

    def test_resume_continues_without_redoing_the_finished_items(self):
        """Pause mid-list then Resume: the list continues where it stopped.

        The paused item comes back once (its partial file resumes), and the
        items already downloaded never run again.
        """

        aborted = {"count": 0}

        def runner(url, options, progress):
            self.calls.append(url)
            name = url.rsplit("/", 1)[-1]
            if name == "b":
                try:
                    for step in range(400):
                        progress(
                            {
                                "status": "downloading",
                                "downloaded_bytes": step,
                                "total_bytes": 400,
                            }
                        )
                        time.sleep(0.01)
                except BaseException:
                    aborted["count"] += 1
                    raise
            return {
                "filepath": str(Path(self._temporary.name) / f"{name}.mp4"),
                "relative_path": f"{name}.mp4",
            }

        job = download_core.enqueue(
            [
                "https://example.test/a",
                "https://example.test/b",
                "https://example.test/c",
            ],
            options={"parallel": 1},
            runner=runner,
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_detail(job["id"])["counts"]["running"] == 1
            )
        )
        # Pause while B is really transferring, not between two items.
        self.assertTrue(
            self.wait_for(
                lambda: "https://example.test/b" in self.calls, timeout=6.0
            )
        )
        time.sleep(0.1)

        self.assertTrue(download_core.pause_job(job["id"]))
        # Wait for the transfer itself to abort, not only for the row to go
        # back to "queued": Resume clears the stop request, and a transfer that
        # is still running would then finish instead of restarting.
        self.assertTrue(
            self.wait_for(lambda: aborted["count"] == 1, timeout=4.0)
        )
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_detail(job["id"])["counts"]["running"] == 0,
                timeout=4.0,
            )
        )
        self.assertTrue(download_core.resume_job(job["id"]))
        self.assertTrue(
            self.wait_for(
                lambda: download_core.job_summary(job["id"])["state"] == "done",
                timeout=15.0,
            )
        )

        self.assertEqual(self.calls.count("https://example.test/a"), 1)
        self.assertEqual(self.calls.count("https://example.test/b"), 2)
        self.assertEqual(self.calls.count("https://example.test/c"), 1)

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

    def test_restart_closes_the_lists_left_by_the_previous_run(self):
        # Reopening the app showed the old playlist again and started it.
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
            runner=self.runner(),
        )
        # Simulate the process dying: no dispatcher, one running item, and a
        # job that is older than this process.
        download_core.shutdown()
        with database._conn() as connection:
            connection.execute("UPDATE download_items SET state='running'")
            connection.execute(
                "UPDATE download_jobs SET state='running', created_at=? WHERE id=?",
                (download_core._BOOT_TIME - 60, job["id"]),
            )

        download_core._RECOVERED = False
        download_core._recover_interrupted()

        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["items"][0]["state"], "canceled")
        self.assertEqual(detail["state"], "canceled")
        self.assertTrue(detail["interrupted"])
        self.assertTrue(detail["dismissed"])

    def test_restart_keeps_the_finished_list_of_the_previous_run(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
            runner=self.runner(),
        )
        with database._conn() as connection:
            connection.execute("UPDATE download_items SET state='done'")
            connection.execute(
                "UPDATE download_jobs SET state='done', created_at=? WHERE id=?",
                (download_core._BOOT_TIME - 60, job["id"]),
            )

        download_core._RECOVERED = False
        download_core._recover_interrupted()

        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["state"], "done")
        # Only an interrupted list disappears; a finished one is history.
        self.assertFalse(detail["dismissed"])

    def test_start_closes_the_old_list_before_the_dispatcher(self):
        # A slow disk used to let an old item start and even finish before the
        # recovery closed it.
        seen = {}
        real = download_core._recover_interrupted

        def spy():
            thread = download_core._DISPATCHER
            seen["dispatcher"] = thread
            seen["alive"] = bool(thread and thread.is_alive())
            return real()

        download_core.shutdown()
        download_core._DISPATCHER = None
        download_core._RECOVERED = False
        with patch.object(download_core, "_recover_interrupted", side_effect=spy):
            download_core.start()

        self.assertIsNone(seen["dispatcher"])
        self.assertFalse(seen["alive"])

    def test_local_server_run_closes_the_old_list_before_it_serves(self):
        # The two earlier fixes worked in the core but never ran in the real
        # launch path: the launcher starts dowflow_local_server, not
        # app.run_server.  This test fails if that call site is removed.
        import os

        import app as legacy_app
        from dowflow_local_server import __main__ as local_main

        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
            runner=self.runner(),
        )
        download_core.shutdown()
        download_core._DISPATCHER = None
        with database._conn() as connection:
            connection.execute(
                "UPDATE download_jobs SET state='paused', created_at=? WHERE id=?",
                (download_core._BOOT_TIME - 60, job["id"]),
            )
        download_core._RECOVERED = False

        keys = ("DOWFLOW_CENTRAL_MODE", "DOWFLOW_STREMIO_PUBLIC_URL")
        saved = {key: os.environ.get(key) for key in keys}

        def restore_env():
            for key in keys:
                if saved[key] is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = saved[key]

        self.addCleanup(restore_env)
        seen = {}

        def stop_before_serving(*_args, **_kwargs):
            seen["detail"] = download_core.job_detail(job["id"])
            raise RuntimeError("stop before serving")

        with patch.object(local_main, "_ensure_wsgi_bridge"), patch.object(
            legacy_app, "_start_network_detection"
        ), patch(
            "dowflow_local_server.app.create_local_server",
            side_effect=stop_before_serving,
        ):
            with self.assertRaises(RuntimeError):
                local_main.run(port=1)

        self.assertEqual(seen["detail"]["state"], "canceled")
        self.assertTrue(seen["detail"]["interrupted"])
        self.assertTrue(seen["detail"]["dismissed"])

    def test_restart_keeps_the_lists_created_by_this_run(self):
        job = download_core.enqueue(
            ["https://example.test/a"],
            options={"start_paused": True},
            runner=self.runner(),
        )
        download_core._RECOVERED = False
        download_core._recover_interrupted()

        detail = download_core.job_detail(job["id"])
        self.assertEqual(detail["state"], "paused")
        self.assertEqual(detail["items"][0]["state"], "queued")
        self.assertFalse(detail["dismissed"])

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

    def test_connection_tier_doubles_on_a_four_mbps_link(self):
        # The startup log reported x2 on a measured 4.3 Mbps line; this band
        # now opens four sockets instead of two.
        self.assertEqual(utils.pick_connection_tier(18, 4.32), 4)
        self.assertEqual(utils.pick_connection_tier(18, 3.5), 4)

    def test_connection_tier_keeps_the_other_bands(self):
        self.assertEqual(utils.pick_connection_tier(18, 1.0), 2)
        self.assertEqual(utils.pick_connection_tier(18, 10.0), 4)
        self.assertEqual(utils.pick_connection_tier(18, 40.0), 8)
        self.assertEqual(utils.pick_connection_tier(18, 400.0), 16)
        self.assertEqual(utils.pick_connection_tier(4, 400.0), 4)
        self.assertEqual(utils.pick_connection_tier(2, 400.0), 2)
        # An unknown speed keeps the older, more generous default.
        self.assertEqual(utils.pick_connection_tier(18, 0.0), 8)

    def test_simultaneous_downloads_share_the_connection_tier(self):
        # Two transfers on a 4 Mbps line get two sockets each, not four each.
        tier = utils.pick_connection_tier(18, 4.32)
        self.assertEqual(tier, 4)
        self.assertEqual(utils.split_connection_tier(tier, 1), 4)
        self.assertEqual(utils.split_connection_tier(tier, 2), 2)
        self.assertEqual(utils.split_connection_tier(tier, 2) * 2, tier)
        self.assertEqual(utils.split_connection_tier(16, 3), 5)
        # One socket is the floor for each transfer.
        self.assertEqual(utils.split_connection_tier(2, 4), 1)
        self.assertEqual(utils.split_connection_tier(0, 2), 1)

    def test_connection_slots_follow_the_transfer_budget(self):
        with patch.object(download_core, "effective_parallel", return_value=2):
            self.assertEqual(download_core.connection_slots(), 2)
        with patch.object(download_core, "effective_parallel", return_value=0):
            self.assertEqual(download_core.connection_slots(), 1)

    def test_connection_slots_follow_the_simultaneous_downloads_setting(self):
        # Six files at once must run six files, even on a four-socket line:
        # the socket budget is shared, it does not block the fifth file.
        with patch.object(download_core, "effective_parallel", return_value=6):
            self.assertEqual(download_core.connection_slots(), 6)
        with patch.object(download_core, "effective_parallel", return_value=5):
            self.assertEqual(download_core.connection_slots(), 5)

    def test_simultaneous_downloads_setting_runs_that_many_files(self):
        """Five files at once must run five transfers, whatever the line tier."""
        release = threading.Event()
        running = {"now": 0, "max": 0}
        lock = threading.Lock()

        def blocking_runner(url, options, progress):
            with lock:
                running["now"] += 1
                running["max"] = max(running["max"], running["now"])
            release.wait(5.0)
            with lock:
                running["now"] -= 1
            name = url.rsplit("/", 1)[-1]
            return {
                "filepath": str(Path(self._temporary.name) / f"{name}.mp4"),
                "relative_path": f"{name}.mp4",
            }

        job = download_core.enqueue(
            [f"https://example.test/{index}" for index in range(6)],
            options={"parallel": 5},
            runner=blocking_runner,
        )
        try:
            started = self.wait_for(lambda: running["max"] >= 5, timeout=6.0)
            self.assertTrue(started, f"only {running['max']} transfers started")
            time.sleep(0.4)
            self.assertEqual(running["max"], 5)
        finally:
            release.set()
        done = self.wait_for(
            lambda: download_core.job_summary(job["id"])["state"] == "done",
            timeout=15.0,
        )
        self.assertTrue(done)

    def test_two_lists_never_exceed_the_shared_budget(self):
        """A 3-file list running next to a 6-file list stays at eight at most.

        A new limit builds a new semaphore with all its permits, so the
        dispatcher must also count the transfers that are already running.
        """
        release = threading.Event()
        running = {"now": 0, "max": 0}
        lock = threading.Lock()

        def blocking_runner(url, options, progress):
            with lock:
                running["now"] += 1
                running["max"] = max(running["max"], running["now"])
            release.wait(10.0)
            with lock:
                running["now"] -= 1
            name = url.rsplit("/", 1)[-1]
            return {
                "filepath": str(Path(self._temporary.name) / f"{name}.mp4"),
                "relative_path": f"{name}.mp4",
            }

        first = download_core.enqueue(
            [f"https://example.test/a{index}" for index in range(3)],
            options={"parallel": 3},
            runner=blocking_runner,
        )
        self.assertTrue(self.wait_for(lambda: running["now"] >= 3, timeout=6.0))
        second = download_core.enqueue(
            [f"https://example.test/b{index}" for index in range(6)],
            options={"parallel": 6},
            runner=blocking_runner,
        )
        try:
            started = self.wait_for(lambda: running["max"] >= 8, timeout=10.0)
            self.assertTrue(started, f"only {running['max']} transfers started")
            time.sleep(0.4)
            self.assertLessEqual(running["max"], 8)
        finally:
            release.set()
        for job in (first, second):
            self.assertTrue(
                self.wait_for(
                    lambda job=job: download_core.job_summary(job["id"])["state"]
                    == "done",
                    timeout=20.0,
                )
            )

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
