"""Browser check: the Music card opens inside the menu window.

The Liner app used to be launched as a separate window, which is exactly what
the user does not want.  This test serves the real menu and Music pages, clicks
the card and asserts that:

* the page URL does not change,
* no second browser page is created,
* the workspace iframe loads /music,
* the close button brings the menu back.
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


def _handler(menu_html: str, music_html: str):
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
            if route == "/music":
                self._html(music_html)
                return
            if route == "/api/music/library":
                self._json({"success": True, "tracks": []})
                return
            if route == "/api/download-folder":
                self._json(
                    {"configured": True, "path": "C:/Downloads", "required": False}
                )
                return
            if route.startswith("/static/"):
                asset = PROJECT_ROOT / route.lstrip("/")
                if asset.is_file():
                    content_type = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                    self._send(200, content_type, asset.read_bytes())
                    return
            self._json({"success": False, "error": "Not found."})

    return Handler


class MusicWorkspaceBrowserTests(unittest.TestCase):
    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_music_stays_in_the_menu_window(self) -> None:
        import app as app_module

        client = app_module.app.test_client()
        menu_html = client.get("/").get_data(as_text=True)
        music_html = client.get("/music").get_data(as_text=True)

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _handler(menu_html, music_html)
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                try:
                    page.goto(base + "/")
                    page.locator('[data-menu-id="music"]').click()
                    page.wait_for_selector("#musicOverlay:not([hidden])")

                    self.assertEqual(page.url, base + "/")
                    self.assertEqual(len(page.context.pages), 1)
                    self.assertTrue(
                        (page.locator("#musicFrame").get_attribute("src") or "").endswith("/music")
                    )

                    frame = page.frame_locator("#musicFrame")
                    frame.locator("h1").wait_for()
                    self.assertIn("Find it", frame.locator("h1").inner_text())

                    page.locator("#closeMusicButton").click()
                    page.wait_for_selector("#musicOverlay", state="hidden")
                    self.assertEqual(page.url, base + "/")
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
