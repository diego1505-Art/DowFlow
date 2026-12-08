"""One real download through the queue: HTTP server in, file on disk out.

The other download-core tests replace the runner, so they prove the queue's
bookkeeping.  This one proves the whole path, yt-dlp included, with no network
access: a local HTTP server serves a tiny MP4 and the queue has to store it.
"""

from __future__ import annotations

import functools
import http.server
import shutil
import socketserver
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import database
import download_core

try:
    import yt_dlp  # noqa: F401

    YT_DLP_AVAILABLE = True
except ImportError:  # pragma: no cover - only without the optional dependency
    YT_DLP_AVAILABLE = False

PAYLOAD = b"\x00\x00\x00\x18ftypmp42" + b"dowflow" * 4096


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


class DownloadCoreEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        # A plain folder: the queue and the library keep a SQLite handle open
        # for a moment on Windows, and TemporaryDirectory would then fail to
        # delete the file during teardown.
        self.root = Path(tempfile.mkdtemp(prefix="dowflow-core-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "sample.mp4").write_bytes(PAYLOAD)
        handler = functools.partial(_QuietHandler, directory=str(self.source))
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/sample.mp4"

        patcher = patch.object(database, "DB_PATH", self.root / "core.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        # The real runner records its download in the library table.
        database.init_db()
        download_core.shutdown()
        download_core._DISPATCHER = None
        download_core._READY = False
        download_core._RECOVERED = False
        download_core._RUNNERS.clear()
        self.addCleanup(download_core.shutdown)

    def _file_path(self, item_id: str) -> Path:
        with sqlite3.connect(self.root / "core.db") as connection:
            row = connection.execute(
                "SELECT file_path FROM download_items WHERE id=?", (item_id,)
            ).fetchone()
        self.assertIsNotNone(row, f"no stored row for {item_id}")
        return Path(row[0])

    def _wait(self, job_id: str, timeout: float = 120.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            detail = download_core.job_detail(job_id)
            if detail and detail["state"] not in {"queued", "running"}:
                return detail
            time.sleep(0.1)
        self.fail("the download did not settle in time")

    @unittest.skipUnless(YT_DLP_AVAILABLE, "yt-dlp is not installed")
    def test_a_queued_url_is_downloaded_to_disk(self) -> None:
        output = self.root / "downloads"
        output.mkdir()

        job = download_core.enqueue(
            [self.url],
            options={
                "output_path": str(output),
                "parallel": 1,
                "retries": 0,
                "type": "video",
                "quality": "best",
            },
        )
        detail = self._wait(job["id"])

        self.assertEqual(detail["state"], "done", detail["items"])
        item = detail["items"][0]
        self.assertEqual(item["state"], "done")
        self.assertEqual(item["relative_path"], "sample.mp4")
        stored = self._file_path(item["id"])
        self.assertTrue(stored.is_file(), f"missing file: {stored}")
        self.assertEqual(stored.parent, output)
        self.assertTrue(stored.read_bytes().startswith(PAYLOAD[:16]))

    @unittest.skipUnless(YT_DLP_AVAILABLE, "yt-dlp is not installed")
    def test_two_urls_run_in_parallel_and_both_finish(self) -> None:
        (self.source / "second.mp4").write_bytes(PAYLOAD + b"second")
        output = self.root / "downloads"
        output.mkdir()

        job = download_core.enqueue(
            [self.url, self.url.replace("sample.mp4", "second.mp4")],
            options={
                "output_path": str(output),
                "parallel": 2,
                "retries": 0,
                "type": "video",
                "quality": "best",
            },
        )
        detail = self._wait(job["id"])

        self.assertEqual(detail["state"], "done", detail["items"])
        names = {item["relative_path"] for item in detail["items"]}
        self.assertEqual(names, {"sample.mp4", "second.mp4"})
        for item in detail["items"]:
            stored = self._file_path(item["id"])
            self.assertTrue(stored.is_file(), f"missing file: {stored}")
            self.assertEqual(stored.parent, output)
