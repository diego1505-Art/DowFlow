"""End-to-end checks of the Movies / Series Download button.

The page posts the Streaming Server URL to ``/download-async``, then follows
``/jobs/<id>`` and can stop it.  These tests run the real Flask routes and the
real download engine against a loopback HTTP server that behaves like the
Streaming Server: attachment name, byte ranges and a throttled body.
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app as app_module
import database
import jobs
import playlist


class _FakeStreamingServer:
    """Serve one film on loopback the way the Stremio Streaming Server does."""

    def __init__(
        self,
        *,
        size: int,
        filename: str = "Sample.Movie.mp4",
        content_type: str = "video/mp4",
        chunk: int = 32 * 1024,
        delay: float = 0.0,
    ) -> None:
        self.payload = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * max(0, size - 12)
        self.filename = filename
        self.content_type = content_type
        self.chunk = chunk
        self.delay = delay
        self.bytes_sent = 0
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _headers(self, status, length, start=0, end=None):
                self.send_response(status)
                self.send_header("Content-Type", owner.content_type)
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{owner.filename}"'
                )
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                if status == 206:
                    self.send_header(
                        "Content-Range", f"bytes {start}-{end}/{len(owner.payload)}"
                    )
                self.end_headers()

            def do_HEAD(self):
                self._headers(200, len(owner.payload))

            def do_GET(self):
                range_header = self.headers.get("Range", "")
                start, end, status = 0, len(owner.payload) - 1, 200
                if range_header.startswith("bytes="):
                    first, _, last = range_header[6:].split(",")[0].partition("-")
                    if first:
                        start = int(first)
                    if last:
                        end = int(last)
                    end = min(end, len(owner.payload) - 1)
                    status = 206
                body = owner.payload[start : end + 1]
                self._headers(status, len(body), start, end)
                try:
                    for offset in range(0, len(body), owner.chunk):
                        block = body[offset : offset + owner.chunk]
                        self.wfile.write(block)
                        self.wfile.flush()
                        with owner.lock:
                            owner.bytes_sent += len(block)
                        if owner.delay:
                            time.sleep(owner.delay)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return (
            f"http://127.0.0.1:{self.port}/"
            "0123456789abcdef0123456789abcdef01234567/0?download=1"
        )

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class FilmDownloadEndToEndTests(unittest.TestCase):
    """Run the Film page download flow with the real Flask routes and engine."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "dowflow-download"
        for patcher in (
            patch.object(database, "DB_PATH", self.root / "dowflow.db"),
            patch.object(app_module, "IS_FROZEN", True),
            patch.object(app_module, "APP_SCOPE", "film"),
            patch.object(app_module, "get_download_path", return_value=self.output),
            patch.object(playlist, "pick_proxy", return_value=None),
            patch.object(playlist, "yt_dlp_runtime_options", return_value={}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        database.init_db()
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def _stream(self, **kwargs) -> _FakeStreamingServer:
        server = _FakeStreamingServer(**kwargs)
        self.addCleanup(server.close)
        return server

    def _start(self, server: _FakeStreamingServer) -> str:
        response = self.client.post(
            "/download-async",
            json={"url": server.url, "type": "video", "interruptible": True},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["async"])
        return payload["job_id"]

    def test_the_film_page_wires_progress_cancel_and_saving(self) -> None:
        with patch(
            "film_service.status", return_value={"ready": False, "url": "", "services": {}}
        ):
            page = self.client.get("/film")

        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('id="dowflowDownloads"', html)
        self.assertIn("interruptible: true", html)
        self.assertIn("/cancel", html)
        self.assertIn("fetch(`/jobs/${encodeURIComponent(jobId)}`)", html)

    def test_download_reports_progress_and_saves_the_named_file(self) -> None:
        server = self._stream(size=2 * 1024 * 1024, delay=0.01)
        job_id = self._start(server)

        seen_progress: list[float] = []
        deadline = time.time() + 20
        job = None
        while time.time() < deadline:
            response = self.client.get(f"/jobs/{job_id}")
            self.assertEqual(response.status_code, 200)
            job = response.get_json()["job"]
            if job["status"] == "running" and 0 < float(job["progress"] or 0) < 100:
                seen_progress.append(float(job["progress"]))
            if job["status"] in {"success", "failed", "skipped", "canceled"}:
                break
            time.sleep(0.02)

        self.assertEqual(job["status"], "success", job)
        self.assertTrue(seen_progress, f"no progress was reported: {job}")
        saved = Path(job["result"]["filepath"])
        self.assertEqual(saved.parent.resolve(), self.output.resolve())
        # The attachment name replaces the "0" of the Streaming Server URL.
        self.assertEqual(saved.name, "Sample.Movie.mp4")
        self.assertEqual(saved.stat().st_size, len(server.payload))
        self.assertEqual(job["result"]["filename"], "Sample.Movie.mp4")

    def test_octet_stream_download_keeps_the_attachment_extension(self) -> None:
        server = self._stream(
            size=256 * 1024,
            filename="Sample.Movie.mkv",
            content_type="application/octet-stream",
        )
        job_id = self._start(server)

        job = self._wait(job_id, {"success", "failed", "skipped", "canceled"})
        self.assertEqual(job["status"], "success", job)
        saved = Path(job["result"]["filepath"])
        self.assertEqual(saved.name, "Sample.Movie.mkv")
        self.assertEqual(saved.stat().st_size, len(server.payload))

    def test_cancel_stops_the_transfer_and_keeps_the_job_canceled(self) -> None:
        server = self._stream(size=8 * 1024 * 1024, delay=0.02)
        job_id = self._start(server)

        deadline = time.time() + 15
        job = None
        while time.time() < deadline:
            job = self.client.get(f"/jobs/{job_id}").get_json()["job"]
            if job["status"] == "running" and float(job["progress"] or 0) > 0:
                break
            time.sleep(0.02)
        self.assertGreater(float(job["progress"] or 0), 0, job)

        response = self.client.post(f"/jobs/{job_id}/cancel")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["job"]["status"], "canceled")

        # The transfer thread stops: the server stops receiving bytes and the
        # file never reaches its full size.
        previous = None
        stable_at = None
        deadline = time.time() + 5
        while time.time() < deadline:
            with server.lock:
                current = server.bytes_sent
            if previous == current:
                stable_at = current
                break
            previous = current
            time.sleep(0.25)
        self.assertIsNotNone(stable_at, "the server kept sending after cancel")
        self.assertLess(stable_at, len(server.payload))

        job = self.client.get(f"/jobs/{job_id}").get_json()["job"]
        self.assertEqual(job["status"], "canceled")
        self.assertIsNotNone(job["finished_at"])
        partial = [path for path in self.output.iterdir() if path.is_file()]
        self.assertTrue(
            all(path.stat().st_size < len(server.payload) for path in partial), partial
        )

    def test_cancel_rejects_an_unknown_job(self) -> None:
        response = self.client.post("/jobs/missing/cancel")

        self.assertEqual(response.status_code, 404)

    def test_cancel_a_finished_job_changes_nothing(self) -> None:
        job_id = jobs._new_job("https://example.test/video.mp4")
        jobs.update_job(job_id, status="success", result={"filename": "video.mp4"})

        self.assertFalse(jobs.cancel_job(job_id))
        self.assertEqual(jobs.get_job(job_id)["status"], "success")

    def _wait(self, job_id: str, statuses: set[str], timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        job = None
        while time.time() < deadline:
            job = self.client.get(f"/jobs/{job_id}").get_json()["job"]
            if job["status"] in statuses:
                return job
            time.sleep(0.02)
        raise AssertionError(f"job stayed in {job and job.get('status')}: {job}")


def test_content_disposition_names_are_parsed() -> None:
    parse = playlist._filename_from_content_disposition

    assert parse('attachment; filename="Movie (2024).mkv"') == "Movie (2024).mkv"
    assert (
        parse("attachment; filename*=UTF-8''Film%20%C3%A9t%C3%A9.mp4")
        == "Film été.mp4"
    )
    assert parse("attachment; filename=plain.mp4") == "plain.mp4"
    assert parse('attachment; filename="../../evil.mp4"') == "evil.mp4"
    assert parse("inline") is None
    assert parse("") is None
    assert parse('attachment; filename="bad:name.mp4"') is None


if __name__ == "__main__":
    unittest.main()
