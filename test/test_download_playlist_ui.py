"""Browser check for the download playlist.

The queue UI is plain DOM code inside the template, so a Python-only test
cannot catch a row that fails to build.  This test serves the rendered page,
stubs the queue API and asserts that a list really appears: three rows, the
finished one first, with its state badge.

Skipped when Playwright or its Chromium build is unavailable.
"""

from __future__ import annotations

import base64
import json
import shutil
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - optional dependency
    sync_playwright = None


JOB_ID = "ui-job-1"
SUMMARY = {
    "id": JOB_ID,
    "kind": "video",
    "label": "3 URL(s)",
    "state": "running",
    "parallel": 2,
    "counts": {
        "total": 3,
        "done": 1,
        "running": 1,
        "queued": 1,
        "failed": 0,
        "skipped": 0,
        "canceled": 0,
        "pending": 2,
    },
    "progress": 33.3,
    "done_first": True,
}
DETAIL = {
    **SUMMARY,
    "items": [
        {
            "id": "i1",
            "position": 2,
            "url": "https://example.test/finished",
            "title": "Finished video",
            "thumbnail": None,
            "state": "done",
            "progress": 100,
            "relative_path": "finished.mp4",
            "media_url": "/media/finished.mp4",
            "quality_used": "720p",
        },
        {
            "id": "i2",
            "position": 1,
            "url": "https://example.test/running",
            "title": "Running video",
            "thumbnail": None,
            "state": "running",
            "progress": 42,
            "speed": 800000,
            "eta": 90,
        },
        {
            "id": "i3",
            "position": 3,
            "url": "https://example.test/queued",
            "title": "Queued video",
            "thumbnail": None,
            "state": "queued",
            "progress": 0,
        },
    ],
}


DONE_DETAIL = {
    **SUMMARY,
    "state": "done",
    "counts": {**SUMMARY["counts"], "done": 2, "running": 0, "queued": 0, "pending": 0},
    "progress": 100.0,
    "items": [
        {
            "id": "d1",
            "position": 1,
            "url": "https://example.test/one",
            "title": "First video",
            "state": "done",
            "progress": 100,
            "relative_path": "one.mp4",
            "media_url": "/media/one.mp4",
        },
        {
            "id": "d2",
            "position": 2,
            "url": "https://example.test/two",
            "title": "Second video",
            "state": "done",
            "progress": 100,
            "relative_path": "two.mp4",
            "media_url": "/media/two.mp4",
        },
    ],
}


PARTIAL_DETAIL = {
    **DONE_DETAIL,
    "state": "partial",
    "counts": {**DONE_DETAIL["counts"], "done": 1, "failed": 1},
    "progress": 50.0,
    "items": [
        DONE_DETAIL["items"][0],
        {
            **DONE_DETAIL["items"][1],
            "state": "failed",
            "progress": 0,
            "error": "HTTP 403",
            "relative_path": "",
            "media_url": None,
        },
    ],
}

APPENDED_DETAIL = {
    **DETAIL,
    "counts": {**DETAIL["counts"], "total": 4, "queued": 2, "pending": 3},
    "items": DETAIL["items"]
    + [
        {
            "id": "i4",
            "position": 4,
            "url": "https://example.test/third",
            "title": "Third video",
            "thumbnail": None,
            "state": "queued",
            "progress": 0,
        }
    ],
}
MUSIC_DETAIL = {**DETAIL, "kind": "music"}
LOCAL_VIDEOS = [
    {
        "filename": "local-one.mp4",
        "relative_path": "local-one.mp4",
        "file_url": "/media/local-one.mp4",
        "size": 2048,
        "modified": 1.0,
    },
    {
        "filename": "local-two.mp4",
        "relative_path": "local-two.mp4",
        "file_url": "/media/local-two.mp4",
        "size": 2048,
        "modified": 1.0,
    },
]


def _render_page() -> str:
    import app as app_module

    app_module.app.config.update(TESTING=True)
    response = app_module.app.test_client().get("/video")
    if response.status_code != 200:
        raise RuntimeError(f"/video returned {response.status_code}")
    return response.get_data(as_text=True)


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - silence the test server
        return


@unittest.skipUnless(sync_playwright is not None, "Playwright is not installed")
class DownloadPlaylistUiTests(unittest.TestCase):
    @staticmethod
    def _require_chromium() -> None:
        """The Python package is not enough: the browser binary must be there.

        A bare runner installs `playwright` from requirements.txt but has no
        browser, and `chromium.launch()` then raised and failed the job.  The
        binary is checked here, in the class setup, so the test still runs
        where a browser exists and skips cleanly where it does not.
        """
        try:
            with sync_playwright() as playwright:
                if Path(playwright.chromium.executable_path).is_file():
                    return
        except Exception as error:  # pragma: no cover - a broken install skips
            raise unittest.SkipTest(f"Playwright is unusable: {error}") from error
        raise unittest.SkipTest("Playwright Chromium is not installed")

    @classmethod
    def setUpClass(cls) -> None:
        cls._require_chromium()
        cls.temporary = tempfile.TemporaryDirectory()
        directory = Path(cls.temporary.name)
        (directory / "index.html").write_text(_render_page(), encoding="utf-8")
        # Serve the real theme too: app.css forces overflow:hidden on the
        # shell, and the layout must keep the queue sticky with it loaded.
        static = directory / "static"
        static.mkdir()
        shutil.copyfile(Path("static/app.css"), static / "app.css")
        handler = partial(_QuietHandler, directory=str(directory))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}/index.html"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls._temporary_cleanup = cls.temporary.cleanup()

    def _route(
        self,
        page,
        detail=None,
        jobs=None,
        appended=None,
        local_videos=None,
        download_fails=False,
        state=None,
    ) -> dict:
        settled = detail or DETAIL
        # The stub owns the server state: local items and the dismissal stay
        # there, so a reload or a new browser context reads the same playlist.
        state = state or {
            "detail": settled,
            "jobs": list(jobs if jobs is not None else []),
            "dismissed": False,
        }

        def refresh_summary() -> None:
            summary = {
                key: value for key, value in state["detail"].items() if key != "items"
            }
            if state["jobs"]:
                state["jobs"][0] = summary
            else:
                state["jobs"] = [summary]

        def add_local_item(path: str) -> dict:
            current = state["detail"]
            items = list(current.get("items") or [])
            counts = dict(current.get("counts") or {})
            items.append(
                {
                    "id": f"local-{len(items) + 1}",
                    "position": len(items) + 1,
                    "url": f"local:{path}",
                    "title": path,
                    "thumbnail": None,
                    "state": "done",
                    "progress": 100,
                    "relative_path": path,
                    "media_url": f"/media/{path}",
                    "local": True,
                }
            )
            counts["total"] = counts.get("total", 0) + 1
            counts["done"] = counts.get("done", 0) + 1
            updated = {**current, "items": items, "counts": counts}
            state["detail"] = updated
            refresh_summary()
            return updated

        def handler(route):
            request = route.request
            url = request.url
            if "/download-async" in url:
                if download_fails:
                    route.fulfill(
                        status=400,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "success": False,
                                "error": "That URL is not supported.",
                            }
                        ),
                    )
                    return
                body = {"success": True, "async": True, "job_id": "single-download"}
            elif "/jobs/single-download" in url:
                body = {
                    "success": True,
                    "job": {
                        "id": "single-download",
                        "url": "https://example.test/single",
                        "status": "success",
                        "progress": 100.0,
                        "message": "single.mp4",
                        "result": {
                            "filename": "single.mp4",
                            "relative_path": "single.mp4",
                        },
                    },
                }
            elif "/dismiss" in url and "/api/download-queue/" in url:
                state["dismissed"] = True
                body = {"success": True, "changed": True}
            elif "/local" in url and "/api/download-queue/" in url:
                payload = request.post_data_json or {}
                paths = payload.get("paths") or []
                if not paths:
                    route.fulfill(
                        status=400,
                        content_type="application/json",
                        body=json.dumps(
                            {"success": False, "error": "Choose a downloaded video."}
                        ),
                    )
                    return
                updated = add_local_item(str(paths[0]))
                body = {"success": True, "added": 1, "skipped": [], "job": updated}
            elif "/append" in url and "/api/download-queue/" in url:
                state["detail"] = appended or state["detail"]
                refresh_summary()
                body = {"success": True, "added": 1, "job": state["detail"]}
            elif "/api/local-thumbnail/" in url:
                route.fulfill(
                    status=200,
                    content_type="image/png",
                    body=base64.b64decode(
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
                    ),
                )
                return
            elif "/api/local-videos" in url:
                body = {"success": True, "items": local_videos or []}
            elif "/api/download-queue" in url and request.method == "POST":
                body = {"success": True, "job": SUMMARY}
            elif "/api/download-queue/" in url:
                body = {"success": True, "job": state["detail"]}
            elif "/api/download-queue" in url:
                jobs = list(state["jobs"])
                if state["dismissed"] and jobs:
                    jobs = [{**jobs[0], "dismissed": True}, *jobs[1:]]
                kind = (parse_qs(urlparse(url).query).get("kind") or [""])[0]
                if kind:
                    jobs = [job for job in jobs if (job.get("kind") or "video") == kind]
                body = {"success": True, "jobs": jobs, "parallel": 2}
            elif "/api/download-folder" in url:
                body = {"path": "C:/downloads"}
            elif "/check-ffmpeg" in url:
                body = {"has_ffmpeg": True}
            else:
                route.fulfill(status=204, body="")
                return
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(body),
            )

        page.route("**/api/**", handler)
        page.route("**/check-ffmpeg*", handler)
        page.route("**/download-async*", handler)
        page.route("**/jobs/**", handler)
        return state

    def test_a_list_renders_as_a_playlist_with_finished_items_first(self):
        errors: list[str] = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                def record(message):
                    # The harness serves the page without its static assets, so
                    # a 404 for app.css is expected; a JavaScript error is not.
                    if message.type == "error" and "Failed to load resource" not in message.text:
                        errors.append(message.text)

                page.on("console", record)
                page.on("pageerror", lambda error: errors.append(str(error)))
                self._route(page)
                page.goto(self.base_url, wait_until="load")

                page.click("#openBatchBtn")
                page.fill(
                    "#batchUrls",
                    "https://example.test/running\n"
                    "https://example.test/finished\n"
                    "https://example.test/queued",
                )
                page.click("#startBatchBtn")

                page.wait_for_selector(".queue-row", timeout=8000)
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 3",
                    timeout=8000,
                )

                rows = page.evaluate(
                    "Array.from(document.querySelectorAll('.queue-row'))"
                    ".map(row => ({cls: row.className, title: row.querySelector('.queue-title').textContent,"
                    " badge: row.querySelector('.queue-state').textContent}))"
                )
                self.assertEqual(len(rows), 3)
                self.assertIn("done", rows[0]["cls"])
                self.assertEqual(rows[0]["title"], "Finished video")
                self.assertEqual(rows[0]["badge"], "DONE")
                self.assertIn("running", rows[1]["cls"])
                self.assertEqual(rows[1]["badge"], "42%")
                # The summary line and the banner both track the job.
                self.assertIn("1/3 downloaded", page.inner_text("#queueSummary"))
                self.assertEqual(page.inner_text("#queueTitle"), "3 URL(s)")
                self.assertFalse(errors, f"console errors: {errors}")
            finally:
                browser.close()

    def test_the_last_finished_list_is_restored_after_a_reload(self):
        """A reload keeps the playlist the user just downloaded.

        Restoring only an active job lost a finished list on refresh, so the
        chain could not be replayed without downloading again.
        """
        summary = {key: value for key, value in DONE_DETAIL.items() if key != "items"}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                self._route(page, detail=DONE_DETAIL, jobs=[summary])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 2", timeout=8000
                )
                # A finished list comes back as its compact bar, not on top of
                # the page, and it does not take the player over.
                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIn("2/3 downloaded", page.inner_text("#queueSummary"))
                self.assertEqual(page.eval_on_selector("#videoPlayer", "el => el.src"), "")

                page.click("#queueBanner")
                self.assertIsNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertEqual(
                    page.eval_on_selector_all(".queue-row.done", "rows => rows.length"), 2
                )
            finally:
                browser.close()

    def test_a_finished_item_starts_the_next_one_when_it_ends(self):
        """The list plays like a YouTube playlist.

        Clicking a downloaded row starts it, and the end of that file loads the
        next downloaded item with playback on.
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                args=["--autoplay-policy=no-user-gesture-required"]
            )
            try:
                page = browser.new_page()
                self._route(page, detail=DONE_DETAIL)
                page.goto(self.base_url, wait_until="load")

                page.click("#openBatchBtn")
                page.fill(
                    "#batchUrls", "https://example.test/one\nhttps://example.test/two"
                )
                page.click("#startBatchBtn")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 2",
                    timeout=8000,
                )
                # The list is on the page now, so the URL window closes.
                self.assertNotIn("visible", page.get_attribute("#batchModal", "class") or "")

                page.click(".queue-row.done")
                page.wait_for_timeout(300)
                first = page.eval_on_selector("#videoPlayer", "el => el.src")
                self.assertIn("one.mp4", first)

                page.eval_on_selector(
                    "#videoPlayer", "el => el.dispatchEvent(new Event('ended'))"
                )
                page.wait_for_timeout(400)
                second = page.eval_on_selector("#videoPlayer", "el => el.src")
                self.assertIn("two.mp4", second)
            finally:
                browser.close()

    def test_a_single_download_clears_the_finished_playlist(self):
        """A new single download starts a fresh playlist.

        The finished list is removed, and the dismissal is saved so a reload
        does not bring it back.
        """
        summary = {key: value for key, value in DONE_DETAIL.items() if key != "items"}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                self._route(page, detail=DONE_DETAIL, jobs=[summary])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 2", timeout=8000
                )
                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))

                page.fill("#videoUrl", "https://example.test/single")
                with page.expect_response(
                    lambda response: "/dismiss" in response.url
                    and "/api/download-queue/" in response.url
                ) as dismissed:
                    page.click("#downloadBtn")
                self.assertEqual(dismissed.value.status, 200)
                page.wait_for_function(
                    "document.querySelector('#statusMessage').textContent.includes('single.mp4')",
                    timeout=8000,
                )

                self.assertIsNotNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                # Nothing is written to this browser: the dismissal is on the
                # server, so a reload on any port keeps the playlist cleared.
                self.assertIsNone(
                    page.evaluate("localStorage.getItem('dowflow.queueDismissedJob')")
                )

                with page.expect_response(
                    lambda response: "/api/download-queue?limit=1" in response.url
                ):
                    page.reload(wait_until="load")
                page.wait_for_timeout(200)
                self.assertIsNotNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertEqual(
                    page.evaluate("document.querySelectorAll('.queue-row').length"), 0
                )
            finally:
                browser.close()

    def test_a_failed_single_download_keeps_the_finished_playlist(self):
        """A rejected URL must not remove the existing playlist."""
        summary = {key: value for key, value in DONE_DETAIL.items() if key != "items"}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                self._route(
                    page,
                    detail=DONE_DETAIL,
                    jobs=[summary],
                    download_fails=True,
                )
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 2", timeout=8000
                )

                page.fill("#videoUrl", "https://example.test/bad")
                page.click("#downloadBtn")
                page.wait_for_function(
                    "document.querySelector('#statusMessage').textContent"
                    ".includes('not supported')",
                    timeout=8000,
                )

                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                # No dismissal was stored: a reload still shows the playlist.
                with page.expect_response(
                    lambda response: "/api/download-queue?limit=1" in response.url
                ):
                    page.reload(wait_until="load")
                page.wait_for_timeout(300)
                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))
                page.click("#queueBanner")
                self.assertEqual(
                    page.eval_on_selector_all(
                        ".queue-row.done", "rows => rows.length"
                    ),
                    2,
                )
            finally:
                browser.close()

    def test_a_music_download_is_not_restored_as_a_video_playlist(self):
        """Music and Video share the queue, but a music track stays in Music."""
        summary = {key: value for key, value in MUSIC_DETAIL.items() if key != "items"}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                self._route(page, detail=MUSIC_DETAIL, jobs=[summary])
                with page.expect_response(
                    lambda response: "/api/download-queue?limit=1&kind=video"
                    in response.url
                ) as listed:
                    page.goto(self.base_url, wait_until="load")
                self.assertIn('"jobs": []', listed.value.text())
                page.wait_for_timeout(300)

                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertEqual(
                    page.evaluate("document.querySelectorAll('.queue-row').length"), 0
                )
            finally:
                browser.close()

    def test_add_videos_appends_urls_to_the_current_playlist(self):
        """The playlist option adds a URL to the same job."""
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                self._route(
                    page,
                    detail=DETAIL,
                    jobs=[SUMMARY],
                    appended=APPENDED_DETAIL,
                )
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('#queuePlaylist .queue-row').length === 3",
                    timeout=8000,
                )

                page.click("#queueAddUrlsBtn")
                page.wait_for_selector("#addVideosDialog[open]")
                page.fill("#addVideosUrls", "https://example.test/third")
                page.click("#addVideosDownloadBtn")

                page.wait_for_function(
                    "document.querySelectorAll('#queuePlaylist .queue-row').length === 4",
                    timeout=8000,
                )
                self.assertEqual(
                    page.inner_text("#queuePlaylist .queue-row:last-child .queue-title"),
                    "Third video",
                )
                self.assertIn("1/4 downloaded", page.inner_text("#queueSummary"))
                self.assertIn(
                    "URL(s) added to the playlist",
                    page.inner_text("#statusMessage"),
                )
                self.assertIsNone(page.get_attribute("#addVideosDialog", "open"))
            finally:
                browser.close()

    def test_add_videos_accepts_already_downloaded_files(self):
        """A downloaded file joins the playlist without a new download."""
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                state = self._route(
                    page,
                    detail=DETAIL,
                    jobs=[SUMMARY],
                    local_videos=LOCAL_VIDEOS,
                )
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('#queuePlaylist .queue-row').length === 3",
                    timeout=8000,
                )

                page.click("#queueAddUrlsBtn")
                page.wait_for_selector("#addVideosLocalList input[type='checkbox']")
                page.locator("#addVideosLocalList input[type='checkbox']").first.check()
                page.click("#addVideosLocalBtn")

                page.wait_for_function(
                    "Array.from(document.querySelectorAll('#queuePlaylist .queue-state'))"
                    ".some(badge => badge.textContent === 'LOCAL')",
                    timeout=8000,
                )
                self.assertEqual(
                    page.eval_on_selector_all(
                        "#queuePlaylist .queue-row", "rows => rows.length"
                    ),
                    4,
                )
                self.assertIn("2/4 downloaded", page.inner_text("#queueSummary"))
                self.assertIn("1 local", page.inner_text("#queueSummary"))
                self.assertEqual(
                    page.inner_text("#queuePlaylist .queue-row:last-child .queue-title"),
                    "local-one.mp4",
                )
                # The addition is not written to this browser at all.
                self.assertIsNone(
                    page.evaluate("localStorage.getItem('dowflow.queueLocalItems')")
                )

                page.click("#queuePlaylist .queue-row:last-child")
                page.wait_for_timeout(300)
                src = page.eval_on_selector("#videoPlayer", "el => el.src")
                self.assertIn("local-one.mp4", src)

                # The local addition lives in the job: a reload gets it from
                # the server, with no browser storage to replay.
                page.reload(wait_until="load")
                page.wait_for_function(
                    "Array.from(document.querySelectorAll('#queuePlaylist .queue-state'))"
                    ".some(badge => badge.textContent === 'LOCAL')",
                    timeout=8000,
                )
                self.assertEqual(
                    page.eval_on_selector_all(
                        "#queuePlaylist .queue-row", "rows => rows.length"
                    ),
                    4,
                )
                self.assertIn("2/4 downloaded", page.inner_text("#queueSummary"))
                self.assertIn("1 local", page.inner_text("#queueSummary"))

                # A new browser context has an empty localStorage, yet the
                # same playlist comes back from the server.
                second_context = browser.new_context()
                try:
                    second_page = second_context.new_page()
                    self._route(second_page, state=state)
                    second_page.goto(self.base_url, wait_until="load")
                    second_page.wait_for_function(
                        "Array.from(document.querySelectorAll('#queuePlaylist .queue-state'))"
                        ".some(badge => badge.textContent === 'LOCAL')",
                        timeout=8000,
                    )
                    self.assertEqual(
                        second_page.eval_on_selector_all(
                            "#queuePlaylist .queue-row", "rows => rows.length"
                        ),
                        4,
                    )
                    self.assertEqual(
                        second_page.evaluate(
                            "localStorage.getItem('dowflow.queueLocalItems')"
                        ),
                        None,
                    )
                finally:
                    second_context.close()
            finally:
                browser.close()

    def test_the_queue_sits_right_of_the_video_and_sticks(self):
        """The queue behaves like YouTube's right-side playlist.

        It must start right of the media stage and stay at the top while the
        page scrolls down to the player.
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1600, "height": 900})
                self._route(page, detail=DETAIL, jobs=[SUMMARY])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('#queuePlaylist .queue-row').length === 3",
                    timeout=8000,
                )

                queue = page.locator("#queuePanel").bounding_box()
                stage = page.locator("#mediaStage").bounding_box()
                self.assertGreater(queue["x"], stage["x"] + stage["width"] - 1)

                page.evaluate("window.scrollTo(0, 600)")
                page.wait_for_timeout(250)
                sticky = page.locator("#queuePanel").bounding_box()
                self.assertAlmostEqual(sticky["y"], 86, delta=2)
            finally:
                browser.close()

    def test_a_local_track_without_art_uses_the_server_thumbnail(self):
        """A picked track without embedded art asks the server for its cover.

        Files picked from the old root keep their sidecar cover even though the
        library now only lists the dowflow-download folder.
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                self._route(page, detail=DETAIL, jobs=[SUMMARY])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('#queuePlaylist .queue-row').length === 3",
                    timeout=8000,
                )
                track = Path(self.temporary.name) / "cover-me.mp3"
                other = Path(self.temporary.name) / "cover-me-too.mp3"
                track.write_bytes(b"\x00" * 2048)
                other.write_bytes(b"\x00" * 2048)
                page.set_input_files("#localVideoFile", [str(track), str(other)])
                page.wait_for_function(
                    "document.querySelectorAll('#localPlaylistList .queue-row').length === 2",
                    timeout=8000,
                )
                page.wait_for_function(
                    "() => { const img = document.querySelector('#localPlaylistList .queue-cover img');"
                    " return Boolean(img && img.complete && img.naturalWidth > 0"
                    " && img.getAttribute('src').includes('/api/local-thumbnail/cover-me.mp3')); }",
                    timeout=15000,
                )
            finally:
                browser.close()

    def test_several_local_videos_play_as_a_playlist(self):
        """Choosing several local files builds a local playlist.

        The download queue keeps running beside it, and the end of one local
        file starts the next one without a server round trip.
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                args=["--autoplay-policy=no-user-gesture-required"]
            )
            try:
                page = browser.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                self._route(page, detail=DETAIL, jobs=[SUMMARY])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('#queuePlaylist .queue-row').length === 3",
                    timeout=8000,
                )

                # "Choose from downloads" is gone; the root folder control
                # lives in the menu Settings page now, not on this page.
                self.assertEqual(page.locator("#chooseDownloadedVideo").count(), 0)
                self.assertEqual(page.locator("#folderMenuToggle").count(), 0)
                self.assertEqual(page.locator("#chooseDownloadFolder").count(), 0)
                self.assertEqual(page.locator("#downloadFolderPath").count(), 0)

                first = Path(self.temporary.name) / "local-one.mp4"
                second = Path(self.temporary.name) / "local-two.mp4"
                first.write_bytes(b"\x00" * 2048)
                second.write_bytes(b"\x00" * 2048)
                page.set_input_files(
                    "#localVideoFile", [str(first), str(second)]
                )
                page.wait_for_function(
                    "document.querySelectorAll('#localPlaylistList .queue-row').length === 2",
                    timeout=8000,
                )

                # The active download stays visible and controllable.
                self.assertIsNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertTrue(page.is_visible("#queuePauseBtn"))
                self.assertIn("1/3 downloaded", page.inner_text("#queueSummary"))
                self.assertEqual(
                    page.inner_text("#localPlaylistTitle"),
                    "Local playlist (2 videos)",
                )
                self.assertEqual(
                    page.eval_on_selector_all(
                        "#localPlaylistList .queue-state",
                        "badges => badges.map(b => b.textContent)",
                    ),
                    ["LOCAL", "LOCAL"],
                )
                first_src = page.eval_on_selector("#videoPlayer", "el => el.src")
                self.assertTrue(first_src.startswith("blob:"), first_src)

                # The small cross folds the playlist away, and its banner
                # opens the same list again.  Playback continues meanwhile.
                self.assertTrue(page.is_visible("#localPlaylistCloseBtn"))
                page.click("#localPlaylistCloseBtn")
                page.wait_for_function(
                    "document.querySelector('#localPlaylistPanel').hidden", timeout=4000
                )
                self.assertTrue(page.is_visible("#localPlaylistBanner"))
                self.assertIn(
                    "Local playlist", page.inner_text("#localPlaylistBanner")
                )
                page.click("#localPlaylistBanner")
                page.wait_for_function(
                    "!document.querySelector('#localPlaylistPanel').hidden", timeout=4000
                )
                self.assertFalse(page.is_visible("#localPlaylistBanner"))

                page.eval_on_selector(
                    "#videoPlayer", "el => el.dispatchEvent(new Event('ended'))"
                )
                page.wait_for_timeout(400)
                second_src = page.eval_on_selector("#videoPlayer", "el => el.src")
                self.assertTrue(second_src.startswith("blob:"), second_src)
                self.assertNotEqual(second_src, first_src)

                # A new single file replaces the local list, never leaves two.
                third = Path(self.temporary.name) / "local-three.mp4"
                third.write_bytes(b"\x00" * 2048)
                page.set_input_files("#localVideoFile", [str(third)])
                page.wait_for_function(
                    "document.querySelector('#localPlaylistPanel').hidden", timeout=8000
                )
                page.wait_for_timeout(300)
                third_src = page.eval_on_selector("#videoPlayer", "el => el.src")
                self.assertTrue(third_src.startswith("blob:"), third_src)
                self.assertNotEqual(third_src, second_src)
                self.assertIsNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertFalse(errors, f"page errors: {errors}")
            finally:
                browser.close()

    def test_the_close_button_clears_a_finished_playlist_for_good(self):
        """The cross on a finished list removes it from the server.

        Closing the list used to be local to the page: a reload, another
        browser or a restart brought the finished playlist back.
        """
        summary = {key: value for key, value in DONE_DETAIL.items() if key != "items"}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                state = self._route(page, detail=DONE_DETAIL, jobs=[summary])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 2", timeout=8000
                )
                # A finished list is restored as its bar: open it first.
                page.click("#queueBanner")
                self.assertIn(
                    "Clear the finished list",
                    page.get_attribute("#queueCollapseBtn", "title") or "",
                )

                with page.expect_response(
                    lambda response: "/dismiss" in response.url
                    and "/api/download-queue/" in response.url
                ) as dismissed:
                    page.click("#queueCollapseBtn")
                self.assertEqual(dismissed.value.status, 200)
                self.assertTrue(state["dismissed"])
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queueBanner", "hidden"))

                with page.expect_response(
                    lambda response: "/api/download-queue?limit=1" in response.url
                ):
                    page.reload(wait_until="load")
                page.wait_for_timeout(300)
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIsNotNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertEqual(
                    page.evaluate("document.querySelectorAll('.queue-row').length"), 0
                )
            finally:
                browser.close()

    def test_the_close_button_only_hides_a_running_playlist(self):
        """Closing a live list must not dismiss it: it keeps downloading."""
        dismiss_requests: list[str] = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.on(
                    "request",
                    lambda request: dismiss_requests.append(request.url)
                    if "/dismiss" in request.url
                    else None,
                )
                self._route(page, detail=DETAIL, jobs=[SUMMARY])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 3", timeout=8000
                )
                self.assertIn(
                    "Hide the list",
                    page.get_attribute("#queueCollapseBtn", "title") or "",
                )

                page.click("#queueCollapseBtn")
                page.wait_for_timeout(200)
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertEqual(dismiss_requests, [])

                with page.expect_response(
                    lambda response: "/api/download-queue?limit=1" in response.url
                ):
                    page.reload(wait_until="load")
                page.wait_for_timeout(300)
                # The running list is still there, behind its bar.
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertIn("1/3 downloaded", page.inner_text("#queueBannerText"))
                self.assertEqual(dismiss_requests, [])
            finally:
                browser.close()

    def test_the_close_button_keeps_a_failed_playlist_retryable(self):
        """The cross must not throw away a list that still has failed items.

        "Retry failed" lives in the list; clearing it would make a failed
        download impossible to retry from the page.
        """
        summary = {
            key: value for key, value in PARTIAL_DETAIL.items() if key != "items"
        }
        dismiss_requests: list[str] = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.on(
                    "request",
                    lambda request: dismiss_requests.append(request.url)
                    if "/dismiss" in request.url
                    else None,
                )
                self._route(page, detail=PARTIAL_DETAIL, jobs=[summary])
                page.goto(self.base_url, wait_until="load")
                page.wait_for_function(
                    "document.querySelectorAll('.queue-row').length === 2", timeout=8000
                )
                page.click("#queueBanner")
                self.assertTrue(page.is_visible("#queueRetryBtn"))
                self.assertIn(
                    "Failed items can still be retried",
                    page.get_attribute("#queueCollapseBtn", "title") or "",
                )

                page.click("#queueCollapseBtn")
                page.wait_for_timeout(200)
                self.assertIsNotNone(page.get_attribute("#queuePanel", "hidden"))
                self.assertIsNone(page.get_attribute("#queueBanner", "hidden"))
                self.assertEqual(dismiss_requests, [])

                page.click("#queueBanner")
                self.assertTrue(page.is_visible("#queueRetryBtn"))
                self.assertEqual(
                    page.eval_on_selector_all(
                        ".queue-row.failed", "rows => rows.length"
                    ),
                    1,
                )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
