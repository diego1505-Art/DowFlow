import functools
import http.server
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import playlist


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the test server
        pass


@unittest.skipUnless(shutil.which("aria2c"), "aria2c is not installed")
class Aria2IntegrationTests(unittest.TestCase):
    def test_direct_file_is_downloaded_through_aria2c(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "sample.mp4"
            source.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096)
            handler = functools.partial(_QuietHandler, directory=root)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/sample.mp4"
                with tempfile.TemporaryDirectory() as output:
                    with self.assertLogs("playlist", level="INFO") as logs:
                        result = playlist._ydlp_download(
                            url, output_path=output, quality="best"
                        )
                    downloaded = Path(result["filepath"])
                    self.assertTrue(downloaded.is_file())
                    self.assertEqual(downloaded.read_bytes(), source.read_bytes())
                    self.assertTrue(
                        any("[turbo] aria2c active" in line for line in logs.output),
                        logs.output,
                    )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
