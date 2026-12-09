"""Browser check for the download playlist.

The queue UI is plain DOM code inside the template, so a Python-only test
cannot catch a row that fails to build.  This test serves the rendered page,
stubs the queue API and asserts that a list really appears: three rows, the
finished one first, with its state badge.

Skipped when Playwright or its Chromium build is unavailable.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

    def _route(self, page) -> None:
        def handler(route):
            request = route.request
            url = request.url
            if "/api/download-queue" in url and request.method == "POST":
                body = {"success": True, "job": SUMMARY}
            elif "/api/download-queue/" in url:
                body = {"success": True, "job": DETAIL}
            elif "/api/download-queue" in url:
                body = {"success": True, "jobs": [], "parallel": 2}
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


if __name__ == "__main__":
    unittest.main()
