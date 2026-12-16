"""Browser check: the Music card opens the DowFlow Music (Liner) app.

The menu used to show an in-window HTML workspace. The card must now start
Liner, keep the menu open and never embed a Music page.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - optional dependency
    sync_playwright = None


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _handler(menu_html: str, state: dict):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A003 - stdlib signature
            return

        def _send(self, status: int, content_type: str, payload: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _html(self, body: str) -> None:
            self._send(200, "text/html; charset=utf-8", body.encode("utf-8"))

        def _json(self, payload: dict) -> None:
            self._send(
                200,
                "application/json",
                json.dumps(payload).encode("utf-8"),
            )

        def do_GET(self):  # noqa: N802 - stdlib signature
            route = urlparse(self.path).path

            if route == "/":
                self._html(menu_html)
                return
            if route == "/api/download-folder":
                self._json(
                    {"configured": True, "path": "C:/Downloads", "required": False}
                )
                return
            if route.startswith("/static/"):
                asset = PROJECT_ROOT / route.lstrip("/")
                if asset.is_file():
                    content_type = (
                        mimetypes.guess_type(asset.name)[0]
                        or "application/octet-stream"
                    )
                    self._send(200, content_type, asset.read_bytes())
                    return
            self._json({"success": False, "error": "Not found."})

        def do_POST(self):  # noqa: N802 - stdlib signature
            route = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if route == "/api/music/open":
                state["open_calls"] += 1
                self._json({"success": True})
                return
            self._json({"success": False, "error": "Not found."})

    return Handler


class MusicLaunchBrowserTests(unittest.TestCase):
    def setUp(self) -> None:
        import app as app_module

        self.state = {"open_calls": 0}
        menu_html = app_module.app.test_client().get("/").get_data(as_text=True)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _handler(menu_html, self.state)
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_the_card_uses_the_native_bridge(self) -> None:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.add_init_script(
                    "window.pywebview = { api: { open_music: () => new Promise((resolve) => {"
                    " window.__musicOpened = (window.__musicOpened || 0) + 1;"
                    " window.__finishMusicLaunch = () => resolve({ success: true });"
                    " }) } };"
                )
                page.goto(self.base + "/")
                page.locator('[data-menu-id="music"]').click()
                page.wait_for_function("window.__musicOpened === 1")
                page.wait_for_function(
                    "() => document.querySelector('#musicLaunchStatus')"
                    ".textContent.includes('is starting')"
                )
                page.evaluate("window.__finishMusicLaunch()")
                page.wait_for_function(
                    "() => document.querySelector('#musicLaunchStatus')"
                    ".textContent.includes('is open')"
                )
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                page.wait_for_function(
                    "() => document.querySelector('#musicLaunchStatus').hidden === true"
                )

                self.assertEqual(len(page.context.pages), 1)
                self.assertEqual(page.url, self.base + "/")
                self.assertEqual(page.locator("#musicFrame").count(), 0)
                self.assertEqual(self.state["open_calls"], 0)
            finally:
                browser.close()

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_the_card_uses_the_server_in_a_browser(self) -> None:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.goto(self.base + "/")
                page.locator('[data-menu-id="music"]').click()
                page.wait_for_function(
                    "() => document.querySelector('#musicLaunchStatus')"
                    ".textContent.includes('is open')"
                )

                self.assertEqual(self.state["open_calls"], 1)
                self.assertEqual(len(page.context.pages), 1)
                self.assertEqual(page.url, self.base + "/")
                self.assertEqual(page.locator("#musicFrame").count(), 0)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
